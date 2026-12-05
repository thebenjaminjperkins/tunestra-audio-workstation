"""Edit the ordered band list and inspect the active and selected responses."""
from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDoubleSpinBox, QHBoxLayout, QHeaderView, QPushButton,
    QSpinBox, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)
import pyqtgraph as pg

from contracts import (
    BandSettings, DSPValidationError, EqualizerSettings, FILTER_TYPES, GAIN_FILTERS,
    MAX_BANDS, Q_FILTERS, validate_bands,
)
from ui import theme
from ui.filter_design import FilterDesigner
from ui.widgets import fit_response_y, label, next_band_label, ordered_filters


class BandEditor(QWidget):
    apply_bands = Signal(object)

    def __init__(self, graph):
        super().__init__()
        self.rate = 48_000
        self.analysis = None
        self.graph = graph
        self.selected = graph.plot(pen=pg.mkPen(theme.CLASSIC.heading, width=2), name="Selected band")
        self.combined = graph.plot(pen=pg.mkPen(theme.CLASSIC.accent, width=2), name="Combined EQ")
        self.band_key = None
        self.row_sources = []
        self.filter_designer = None
        self.dirty = False
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ("On", "Filter", "Frequency (Hz)", "Gain (dB)", "Q", "Order / taps", "")
        )
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Fixed)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        for column, width in ((0, 42), (2, 112), (3, 79), (4, 72), (5, 96), (6, 70)):
            self.table.setColumnWidth(column, width)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.currentCellChanged.connect(self._draw_preview)
        self.table.verticalHeader().setDefaultSectionSize(36)
        self.table.verticalHeader().setToolTip("Select a band to preview its applied response.")
        self.table.verticalHeader().sectionClicked.connect(self.table.selectRow)

        self.add = QPushButton("Add band")
        self.add.clicked.connect(self._add_band)
        self.preset = QPushButton("Use three-band preset")
        self.preset.clicked.connect(self._load_preset)
        self.apply = QPushButton("Apply bands")
        self.apply.clicked.connect(self._apply)
        actions = QHBoxLayout()
        for button in (self.add, self.preset, self.apply):
            actions.addWidget(button)
        actions.addStretch()
        self.note = label("", "muted")
        self.note.setWordWrap(True)

        controls = QVBoxLayout()
        controls.addWidget(self.table, 1)
        controls.addLayout(actions)
        controls.addWidget(self.note)
        layout = QHBoxLayout(self)
        layout.addLayout(controls, 3)
        layout.addWidget(graph, 2)
        self.sync(EqualizerSettings(), self.rate)

    def sync(self, settings, rate):
        self.rate = rate
        if self.filter_designer is not None:
            self.filter_designer.fields.set_context(rate, True, False)
        key = (settings.bands is None, settings.named_bands())
        if key != self.band_key:
            self.band_key = key
            self.dirty = False
            self._fill(settings)
            self.note.clear()

    def set_palette(self, palette):
        theme.apply_plot(self.graph, palette)
        self.selected.setPen(pg.mkPen(palette.heading, width=2))
        self.combined.setPen(pg.mkPen(palette.accent, width=2))

    def _fill(self, settings):
        self.table.setRowCount(0)
        self.row_sources.clear()
        bands = ordered_filters(settings)
        for source, name, band in bands:
            self._append(band, source, name)
        if bands:
            self.table.selectRow(0)
        self.add.setEnabled(len(bands) < MAX_BANDS)

    def _append(self, band, source, name):
        row = self.table.rowCount()
        self.row_sources.append(source)
        self.table.insertRow(row)
        self.table.setVerticalHeaderItem(row, QTableWidgetItem(name))
        enabled = QCheckBox()
        enabled.setAccessibleName("Enable band")
        enabled.setChecked(band.enabled)
        kind = QComboBox()
        for value, title in FILTER_TYPES.items():
            kind.addItem(title, value)
        kind.setCurrentIndex(kind.findData(band.kind))
        kind.setAccessibleName("Filter type")
        frequency = self._decimal(0.1, 384_000, band.frequency_hz, 2, "Frequency in Hz")
        gain = self._decimal(-12, 12, band.gain_db, 1, "Band gain in dB")
        q = self._decimal(0.25, 12, band.q if band.q is not None else 1, 2, "Band Q")
        order = QSpinBox()
        order.setRange(1, 8)
        order.setValue(band.order)
        order.setAccessibleName("Butterworth order")
        taps = QSpinBox()
        taps.setRange(15, 129)
        taps.setSingleStep(2)
        taps.setValue(band.taps)
        taps.setAccessibleName("FIR tap count")
        size = QWidget()
        size_layout = QHBoxLayout(size)
        size_layout.setContentsMargins(0, 0, 0, 0)
        size_layout.addWidget(order)
        size_layout.addWidget(taps)
        size.order, size.taps = order, taps
        remove = QPushButton("Remove")
        remove.clicked.connect(lambda: self._remove_band(remove))
        for column, control in enumerate((enabled, kind, frequency, gain, q, size, remove)):
            self.table.setCellWidget(row, column, control)

        def refresh():
            value = kind.currentData()
            gain.setEnabled(value in GAIN_FILTERS)
            q.setEnabled(value in Q_FILTERS)
            order.setVisible(value.startswith("butter_"))
            taps.setVisible(value.startswith("fir_"))

        kind.currentIndexChanged.connect(refresh)
        kind.currentIndexChanged.connect(self._edited)
        enabled.toggled.connect(self._edited)
        for control in (frequency, gain, q, order, taps):
            control.valueChanged.connect(self._edited)
        refresh()

    @staticmethod
    def _decimal(low, high, value, decimals, name):
        control = QDoubleSpinBox()
        control.setDecimals(decimals)
        control.setRange(low, high)
        control.setValue(value)
        control.setKeyboardTracking(False)
        control.setAccessibleName(name)
        return control

    def _add_band(self):
        if self.table.rowCount() >= MAX_BANDS:
            return
        if self.filter_designer is None:
            designer = FilterDesigner(self, self.rate)
            designer.setWindowModality(Qt.WindowModality.WindowModal)
            designer.filter_added.connect(self._add_designed_band)
            designer.finished.connect(self._close_filter_designer)
            self.filter_designer = designer
        self.filter_designer.show()
        self.filter_designer.raise_()

    def _add_designed_band(self, band):
        if self.table.rowCount() < MAX_BANDS:
            labels = {self.table.verticalHeaderItem(row).text() for row in range(self.table.rowCount())}
            self._append(band, max(self.row_sources, default=-1) + 1, next_band_label(labels))
            self.table.selectRow(self.table.rowCount() - 1)
            self._edited()
        self.add.setEnabled(self.table.rowCount() < MAX_BANDS)

    def _close_filter_designer(self, *_):
        self.filter_designer = None

    def _remove_band(self, button):
        row = next(index for index in range(self.table.rowCount())
                   if self.table.cellWidget(index, 6) is button)
        self.row_sources.pop(row)
        self.table.removeRow(row)
        self.add.setEnabled(True)
        self._edited()

    def _edited(self, *_):
        self.dirty = True
        self.note.setText("Apply bands to update the response.")
        self._draw_preview()

    def _load_preset(self):
        self.dirty = False
        self._fill(EqualizerSettings())
        self.note.clear()
        self.apply_bands.emit(None)

    def _apply(self):
        bands = []
        for row in range(self.table.rowCount()):
            enabled, kind, frequency, gain, q, size = [
                self.table.cellWidget(row, column) for column in range(6)
            ]
            value = kind.currentData()
            bands.append(BandSettings(
                gain.value() if value in GAIN_FILTERS else 0, frequency.value(),
                q.value() if value in Q_FILTERS else None, value, enabled.isChecked(),
                size.order.value(), size.taps.value(), self.table.verticalHeaderItem(row).text(),
            ))
        bands = tuple(band for _, band in sorted(zip(self.row_sources, bands)))
        try:
            validate_bands(bands, self.rate)
        except DSPValidationError as exc:
            self.note.setText(str(exc))
            return
        preset, active = self.band_key
        if not preset and bands == tuple(band for _, band in active):
            self.dirty = False
            self.note.clear()
            self._draw_preview()
        self.apply_bands.emit(bands)

    def update_preview(self, analysis):
        self.analysis = analysis
        self._draw_preview()

    def _draw_preview(self, *_):
        self.selected.clear()
        self.combined.clear()
        data = self.analysis
        if data is None:
            self.graph.setTitle("Waiting for active filter response")
            return
        self.graph.setTitle("Applied response")
        positive = data.frequencies_hz > 0
        frequency = data.frequencies_hz[positive]
        traces = [data.eq_magnitude_db[positive]]
        self.combined.setData(frequency, traces[0])
        row = self.table.currentRow()
        if not self.dirty and 0 <= row < len(self.row_sources):
            source = self.row_sources[row]
            if source < len(data.sections):
                traces.append(data.sections[source].magnitude_db[positive])
                self.selected.setData(frequency, traces[-1])
        fit_response_y(self.graph, traces, 12)
