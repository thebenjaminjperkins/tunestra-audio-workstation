"""Application palettes and shared styling for the widgets and plots."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Palette:
    name: str
    background: str
    panel: str
    raised: str
    accent: str
    text: str
    muted: str
    grid: str
    original: str
    heading: str
    action: str
    action_border: str
    action_hover: str
    error: str
    disabled: str
    bands: tuple[str, ...]
    panel_gradient: str | None = None


CLASSIC = Palette(
    "Classic", "#041329", "#081C33", "#102B43", "#35D9EA", "#D4EEF3", "#8AAFC0",
    "#1D3B50", "#9AADB8", "#F2AA4C", "#FFA264", "#A86745", "#35263A", "#FF667D", "#688591",
    ("#F2AA4C", "#82D6A0", "#B8A0F2", "#FA83AE", "#7FAEFF", "#F0D878", "#58DFCC"),
)
NORTHERN_LIGHTS = Palette(
    "Northern Lights", "#080C1C", "#10172B", "#1D2B43", "#6FE5C1", "#ECF3FF", "#A4B4CC",
    "#30425D", "#9DB9EB", "#BCA2FA", "#AEFFE0", "#3F816E", "#183B42", "#FF92AE", "#7F8CA5",
    ("#A7D8FA", "#77E8A9", "#C6A9FF", "#FF96CF", "#83ABFA", "#E3D3A0", "#59E3CE"),
    "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #141A31, stop:.55 #191A32, stop:1 #122832)",
)
RETRO_CRT = Palette(
    "Retro CRT", "#141814", "#1E241E", "#2B3529", "#A9ED89", "#E9EADB", "#B0BDAD",
    "#3D4B3D", "#B0BFA5", "#E8BE76", "#F1C27A", "#806541", "#403526", "#FF9C82", "#829181",
    ("#E8BE76", "#A9ED89", "#BCC9F1", "#E0A7BB", "#95D7C7", "#F1DB9F", "#AED7B0"),
    "qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #242B23, stop:1 #1B221B)",
)
PALETTES = {"classic": CLASSIC, "northern_lights": NORTHERN_LIGHTS, "retro_crt": RETRO_CRT}

SPECTROGRAM_COLORS = (
    "#070D1F", "#122347", "#204795", "#543DB7",
    "#9274EC", "#32B8D9", "#35DAA5", "#D5FFD6",
)


def apply_axis(axis, palette):
    axis.setPen(palette.grid)
    axis.setTextPen(palette.muted)
    visible = axis.label.isVisible()
    axis.setLabel(axis.labelText, axis.labelUnits, axis.labelUnitPrefix, color=palette.muted)
    axis.showLabel(visible)


def apply_plot(graph, palette, *, background=None):
    graph.setBackground(background or palette.panel)
    for side in ("left", "bottom"):
        apply_axis(graph.getAxis(side), palette)
    legend = graph.getPlotItem().legend
    if legend is not None:
        legend.setLabelTextColor(palette.text)


def stylesheet(palette):
    panel_surface = palette.panel_gradient or palette.panel
    band_labels = "\n".join(
        f'QLabel[bandIndex="{index}"] {{ color: {color}; }}'
        for index, color in enumerate(palette.bands)
    )
    return f"""
QWidget {{ background: {palette.background}; color: {palette.text}; font-size: 13px; }}
QFrame[panel="true"], QTabWidget::pane {{ background: {panel_surface}; border: 1px solid {palette.grid}; }}
QFrame[panel="true"] QWidget {{ background: transparent; }}
QLabel[caption="true"] {{ color: {palette.heading}; font-family: monospace; font-weight: bold; }}
QLabel[muted="true"] {{ color: {palette.muted}; }}
QLabel[readout="true"], QDoubleSpinBox, QTableWidget {{ font-family: monospace; }}
QPushButton, QToolButton, QComboBox, QDoubleSpinBox, QSpinBox, QTabBar::tab {{
    background: {palette.panel}; border: 1px solid {palette.grid}; border-radius: 3px; padding: 5px 9px;
}}
QPushButton:hover, QToolButton:hover, QComboBox:hover, QTabBar::tab:hover {{
    background: {palette.raised};
}}
QPushButton:focus, QToolButton:focus, QComboBox:focus, QDoubleSpinBox:focus,
QTabBar::tab:selected, QCheckBox:focus, QSlider:focus, QTableWidget:focus {{
    border: 1px solid {palette.accent};
}}
QPushButton:checked {{ background: {palette.raised}; border-color: {palette.accent}; }}
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled,
QCheckBox:disabled, QTableWidget:disabled {{ color: {palette.disabled}; }}
QCheckBox, QSlider {{ border: 1px solid transparent; padding: 2px; }}
QComboBox {{ combobox-popup: 0; }}
QFrame[panel="true"] QComboBox QComboBoxPrivateContainer,
QFrame[panel="true"] QComboBox QAbstractItemView,
QFrame[panel="true"] QComboBox QAbstractItemView QWidget#qt_scrollarea_viewport {{
    background: {palette.panel};
}}
QFrame[panel="true"] QComboBox QAbstractItemView {{
    border: 1px solid {palette.grid};
    selection-background-color: {palette.raised};
    selection-color: {palette.text};
}}
QFrame[panel="true"] QComboBox QAbstractItemView::item {{
    min-height: 24px;
    padding: 2px 5px;
}}
QMenu {{ background: {palette.panel}; selection-background-color: {palette.raised}; }}
QHeaderView::section {{ background: {palette.raised}; padding: 5px; border: 1px solid {palette.grid}; }}
QTableWidget {{ gridline-color: {palette.grid}; selection-background-color: {palette.raised}; }}
QScrollArea {{ border: 0; }}
QSplitter::handle {{ background: {palette.grid}; }}
QSplitter::handle:hover {{ background: {palette.accent}; }}
QSlider::groove:horizontal {{ height: 4px; background: {palette.grid}; }}
QSlider::groove:vertical {{ width: 4px; background: {palette.grid}; }}
QSlider::handle:horizontal {{ width: 13px; margin: -5px 0; background: {palette.accent}; border-radius: 2px; }}
QSlider::handle:vertical {{ height: 9px; margin: 0 -6px; background: {palette.accent}; border-radius: 2px; }}
QSlider::handle:disabled {{ background: {palette.disabled}; }}
QPushButton[transportAccent="true"]:enabled {{
    color: {palette.action}; border-color: {palette.action_border};
}}
QPushButton[transportAccent="true"]:enabled:hover {{
    background: {palette.action_hover}; border-color: {palette.action};
}}
QPushButton[transportAccent="true"]:enabled:focus {{ border-color: {palette.action}; }}
QSlider[transportAccent="true"]::handle:horizontal:enabled {{ background: {palette.action}; }}
QLabel[masterGain="true"] {{ color: {palette.accent}; }}
QPushButton[clipIndicator="true"] {{ color: {palette.error}; }}
QProgressBar[peakMeter="true"] {{ background: {palette.grid}; border: 0; }}
QProgressBar[peakMeter="true"]::chunk {{ background: {palette.accent}; }}
{band_labels}
"""
