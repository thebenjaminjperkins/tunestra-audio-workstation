"""Floating host for the dashboard's live visualizer."""
from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget


class VisualizerWindow(QWidget):
    closing = Signal()
    layout_changed = Signal()

    def __init__(self, parent, spectrum):
        super().__init__(parent, Qt.WindowType.Window)
        self.spectrum = spectrum
        self.setWindowTitle("DSP Equalizer · Visualizer")
        self.resize(1060, 640)
        self.setMinimumSize(600, 340)
        QVBoxLayout(self).setContentsMargins(8, 8, 8, 8)

    def showEvent(self, event):
        super().showEvent(event)
        self.windowHandle().installEventFilter(self.spectrum.crt_display)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.layout_changed.emit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() == QEvent.Type.WindowStateChange:
            self.layout_changed.emit()

    def closeEvent(self, event):
        self.closing.emit()
        super().closeEvent(event)
