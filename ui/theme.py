"""Application palettes and shared styling for the widgets and plots."""
from dataclasses import dataclass
from functools import lru_cache
from math import log10
from random import Random

from PySide6.QtCore import Qt
from PySide6.QtGui import QBrush, QColor, QLinearGradient, QPainter, QPixmap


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
    "Retro CRT", "#282720", "#36362D", "#45463A", "#B7F58B", "#EEE8D7", "#C5BEAA",
    "#51574A", "#A4B39A", "#E8BE76", "#F1C27A", "#806541", "#403526", "#FF9C82", "#A8A18F",
    ("#E8BE76", "#B7F58B", "#BCC9F1", "#E0A7BB", "#95D7C7", "#F1DB9F", "#AED7B0"),
)
PRISM = Palette(
    "Prism", "#EAF0F8", "#FCFDFF", "#E6ECFC", "#4D45A1", "#202842", "#495572",
    "#BEC9DF", "#626F8E", "#473581", "#45388A", "#9EAFE5", "#E0E6FF", "#A32853", "#707991",
    ("#573794", "#2853AA", "#08708B", "#167451", "#896013", "#AA4B25", "#A53269"),
    "qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #FFFFFF, stop:.63 #F8FAFF, stop:1 #F0F4FF)",
)
SKETCHED = Palette(
    "Sketched", "#ECE5D5", "#F6F0E3", "#E7DFCB", "#39342E", "#302C27", "#5D564D",
    "#A69A86", "#746B60", "#4A4036", "#4F4034", "#9E8C75", "#DFD4BD", "#923F33", "#807568",
    ("#40362E", "#4B4944", "#5D483B", "#454D4C", "#615138", "#654945", "#514851"),
)
PALETTES = {"classic": CLASSIC, "northern_lights": NORTHERN_LIGHTS, "retro_crt": RETRO_CRT,
            "prism": PRISM, "sketched": SKETCHED}
CRT_GLASS = "#101C15"

SPECTROGRAM_COLORS = (
    "#070D1F", "#122347", "#204795", "#543DB7",
    "#9274EC", "#32B8D9", "#35DAA5", "#D5FFD6",
)
CRT_SPECTROGRAM_COLORS = (
    CRT_GLASS, "#173322", "#245037", "#34704A",
    "#4E9254", "#82B862", "#C4E183", "#F1F6BB",
)
PRISM_SPECTROGRAM_COLORS = (
    "#FCFDFF", "#E7DFF9", "#A9A5EB", "#657ED3", "#1D829E", "#217B65", "#AE6C14", "#8B2E54",
)
SKETCHED_SPECTROGRAM_COLORS = (
    "#F6F0E3", "#EBE2D1", "#D1C6B3", "#B3A896", "#94897B", "#766C61", "#55504A", "#302C27",
)


def prism_brush(alpha=255):
    """Color by log frequency in plot coordinates, including when zoomed."""
    gradient = QLinearGradient(log10(20), 0, log10(20_000), 0)
    for index, tone in enumerate(PRISM.bands):
        color = QColor(tone)
        color.setAlpha(alpha)
        gradient.setColorAt(index / (len(PRISM.bands) - 1), color)
    return QBrush(gradient)


@lru_cache(maxsize=2)
def paper_texture(transparent=False):
    tile = QPixmap(128, 128)
    tile.fill(Qt.GlobalColor.transparent if transparent else QColor(SKETCHED.panel))
    random = Random(415)
    with QPainter(tile) as painter:
        for _ in range(900):
            x, y = random.randrange(tile.width()), random.randrange(tile.height())
            painter.setPen(QColor(85, 72, 58, random.randrange(4, 18)))
            painter.drawLine(x, y, x + random.randrange(1, 5), y + random.randrange(2))
    return tile


def apply_axis(axis, palette):
    axis.setPen(palette.grid)
    axis.setTextPen(palette.muted)
    visible = axis.label.isVisible()
    axis.setLabel(axis.labelText, axis.labelUnits, axis.labelUnitPrefix, color=palette.muted)
    axis.showLabel(visible)


def apply_plot(graph, palette, *, background=None):
    if background is None and palette is SKETCHED:
        background = QBrush(paper_texture())
    graph.setBackground(background if background is not None else palette.panel)
    for side in ("left", "bottom"):
        apply_axis(graph.getAxis(side), palette)
    legend = graph.getPlotItem().legend
    if legend is not None:
        legend.setLabelTextColor(palette.text)
        for _, label in legend.items:
            label.setText(label.text)
        surface = QColor(palette.panel) if palette in (PRISM, SKETCHED) else None
        if surface is not None:
            surface.setAlpha(230)
        legend.setBrush(surface)


def stylesheet(palette):
    panel_surface = palette.panel_gradient or palette.panel
    band_labels = "\n".join(
        f'QLabel[bandIndex="{index}"] {{ color: {color}; }}'
        for index, color in enumerate(palette.bands)
    )
    base = f"""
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
    return base + {RETRO_CRT: RETRO_CONTROLS, PRISM: PRISM_CONTROLS, SKETCHED: SKETCHED_CONTROLS}.get(palette, "")


PRISM_CONTROLS = """
QFrame[panel="true"], QTabWidget::pane { border-radius: 9px; }
QFrame#visualizerBezel {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #573794, stop:.18 #2853AA,
                                stop:.37 #08708B, stop:.55 #167451, stop:.72 #B48121, stop:1 #A53269);
}
QPushButton, QToolButton, QComboBox, QDoubleSpinBox, QSpinBox, QTabBar::tab { border-radius: 7px; }
QCheckBox::indicator { width: 12px; height: 12px; border: 1px solid #7586AD; border-radius: 4px; background: #FAFBFF; }
QCheckBox::indicator:checked { background: #5449A7; border-color: #5449A7; }
QCheckBox::indicator:checked:disabled { background: #989BB4; }
"""

SKETCHED_CONTROLS = """
QFrame[panel="true"], QTabWidget::pane { border-color: #A99D89; border-radius: 2px; }
QLabel[caption="true"] { font-family: serif; font-style: italic; }
QPushButton, QToolButton, QComboBox, QDoubleSpinBox, QSpinBox, QTabBar::tab {
    border-style: solid; border-right-color: #847864; border-bottom-color: #847864; border-radius: 1px;
}
QPushButton:pressed, QToolButton:pressed { background: #E3D9C4; }
QCheckBox::indicator { width: 12px; height: 12px; border: 1px solid #786C5C; background: #FAF5EA; }
QCheckBox::indicator:checked { background: #4E4840; }
QCheckBox::indicator:checked:disabled { background: #928677; }
QSlider::groove:horizontal, QSlider::groove:vertical { background: #BAB09F; }
QSlider::handle:vertical { border-radius: 1px; border-top: 1px solid #716557; }
QSlider::handle:horizontal { border-radius: 1px; }
"""


RETRO_CONTROLS = """
QFrame[panel="true"], QTabWidget::pane {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #46463A, stop:.05 #3D3D32,
                                stop:.94 #323329, stop:1 #303026);
    border: 2px solid #202118;
    border-top-color: #6C6957; border-left-color: #585848;
    border-radius: 2px;
}
QFrame#statusPanel {
    background: #22271F; border-color: #13170F; border-bottom-color: #646551;
    border-right-color: #575B4C;
}
QFrame#visualizerBezel {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #44463A, stop:.12 #22271E,
                                stop:.86 #1B2019, stop:1 #363B2D);
    border: 2px solid #181C15; border-top-color: #777762; border-left-color: #5E6252;
    border-radius: 11px;
}
QWidget#visualizerGlass { background: #101C15; }
QPushButton, QToolButton, QComboBox, QTabBar::tab,
QFrame[panel="true"] QPushButton, QFrame[panel="true"] QToolButton, QFrame[panel="true"] QComboBox {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #D9CFB4, stop:.57 #B9AC91,
                                stop:1 #AA9C81);
    color: #25241C; font-weight: 600;
    border: 2px solid #3A3529; border-top-color: #E9DFC4; border-left-color: #CFC3A8;
    border-radius: 2px; padding: 4px 8px;
}
QPushButton:hover:enabled, QToolButton:hover:enabled, QComboBox:hover:enabled, QTabBar::tab:hover,
QFrame[panel="true"] QPushButton:hover:enabled, QFrame[panel="true"] QToolButton:hover:enabled,
QFrame[panel="true"] QComboBox:hover:enabled {
    background: #DFD0AE;
}
QPushButton:pressed:enabled, QToolButton:pressed:enabled, QPushButton:checked:enabled, QTabBar::tab:selected,
QFrame[panel="true"] QPushButton:pressed:enabled, QFrame[panel="true"] QToolButton:pressed:enabled,
QFrame[panel="true"] QPushButton:checked:enabled {
    background: #989773; border-color: #615F47; border-top-color: #3F412E; border-left-color: #4D4D36;
    border-bottom-color: #C9C49C;
}
QPushButton:focus:enabled, QToolButton:focus:enabled, QComboBox:focus:enabled,
QDoubleSpinBox:focus:enabled, QSpinBox:focus:enabled, QCheckBox:focus:enabled, QSlider:focus:enabled,
QFrame[panel="true"] QPushButton:focus:enabled, QFrame[panel="true"] QToolButton:focus:enabled,
QFrame[panel="true"] QComboBox:focus:enabled, QFrame[panel="true"] QDoubleSpinBox:focus:enabled,
QFrame[panel="true"] QSpinBox:focus:enabled {
    border-color: #F2C574;
}
QPushButton[transportAccent="true"]:enabled, QFrame[panel="true"] QPushButton[transportAccent="true"]:enabled {
    background: #D9A859; color: #2C2519; border-top-color: #F8D793; border-left-color: #E6BA73;
    border-bottom-color: #6A4426; border-right-color: #8C5D32;
}
QPushButton[transportAccent="true"]:hover:enabled,
QFrame[panel="true"] QPushButton[transportAccent="true"]:hover:enabled {
    background: #EFC379; border-color: #F4CB88;
}
QPushButton[transportAccent="true"]:pressed:enabled,
QFrame[panel="true"] QPushButton[transportAccent="true"]:pressed:enabled { background: #A28049; }
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled,
QFrame[panel="true"] QPushButton:disabled, QFrame[panel="true"] QToolButton:disabled,
QFrame[panel="true"] QComboBox:disabled {
    background: #585648; color: #BEB5A0; border-color: #434235; border-top-color: #827C69;
}
QDoubleSpinBox, QSpinBox, QFrame[panel="true"] QDoubleSpinBox, QFrame[panel="true"] QSpinBox {
    background: #222820; color: #CFF3A7; font-family: monospace; border: 2px solid #181C16;
    border-bottom-color: #6A6B56; border-right-color: #5D6250; border-radius: 2px;
}
QCheckBox::indicator {
    width: 12px; height: 12px; border: 2px solid #1E2119; border-right-color: #7C7A65;
    border-bottom-color: #7C7A65; border-radius: 2px; background: #242920;
}
QCheckBox::indicator:checked { background: #C1EE95; }
QCheckBox::indicator:checked:disabled { background: #7A8D65; }
QSlider::groove:vertical, QSlider::groove:horizontal {
    background: #1D2017; border: 1px solid #171911; border-right-color: #70705B;
    border-bottom-color: #70705B;
}
QSlider::groove:vertical { width: 6px; }
QSlider::groove:horizontal { height: 6px; }
QSlider::handle:vertical, QSlider::handle:horizontal {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #E1D6B9, stop:.44 #B9AD90,
                                stop:.45 #76735D, stop:.57 #76735D, stop:.58 #C8BC9B, stop:1 #A19579);
    border: 1px solid #282819; border-top-color: #ECE2C8; border-radius: 1px;
}
QSlider::handle:vertical { height: 13px; margin: 0 -9px; }
QSlider::handle:horizontal { width: 18px; margin: -5px 0; }
QSlider[transportAccent="true"]::handle:horizontal:enabled { background: #D9A859; }
QSlider::handle:disabled { background: #73715E; border-color: #514F42; }
QLabel[readout="true"] { color: #D5E8AA; }
QPushButton[clipIndicator="true"] { color: #651D11; }
QFrame[panel="true"] QPushButton[clipIndicator="true"] { color: #651D11; }
QProgressBar[peakMeter="true"] { background: #171F17; border-bottom: 1px solid #626451; }
QProgressBar[peakMeter="true"]::chunk {
    width: 4px; margin-right: 1px; background: #B7F58B;
}
"""
