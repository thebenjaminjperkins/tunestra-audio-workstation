"""Navy instrument-panel palette and Qt Widgets styling."""
BG = "#041329"
PANEL = "#081C33"
RAISED = "#102B43"
CYAN = "#35D9EA"
TEXT = "#D4EEF3"
MUTED = "#8AAFC0"
GRID = "#1D3B50"
ORIGINAL = "#9AADB8"
AMBER = "#F2AA4C"
ORANGE = "#FFA264"
ORANGE_BORDER = "#A86745"
ORANGE_HOVER = "#35263A"
ERROR = "#FF667D"
BANDS = {"bass": AMBER, "mid": "#82D6A0", "treble": "#B8A0F2"}
BAND_COLORS = (*BANDS.values(), "#FA83AE", "#7FAEFF", "#F0D878", "#58DFCC")
AURORA_COLORS = (
    "#070D1F", "#122347", "#204795", "#543DB7",
    "#9274EC", "#32B8D9", "#35DAA5", "#D5FFD6",
)

STYLESHEET = f"""
QWidget {{ background: {BG}; color: {TEXT}; font-size: 13px; }}
QFrame[panel="true"], QTabWidget::pane {{ background: {PANEL}; border: 1px solid {GRID}; }}
QFrame[panel="true"] QWidget {{ background: transparent; }}
QLabel[caption="true"] {{ color: {AMBER}; font-family: monospace; font-weight: bold; }}
QLabel[muted="true"] {{ color: {MUTED}; }}
QLabel[readout="true"], QDoubleSpinBox, QTableWidget {{ font-family: monospace; }}
QPushButton, QToolButton, QComboBox, QDoubleSpinBox, QSpinBox, QTabBar::tab {{
    background: {PANEL}; border: 1px solid {GRID}; border-radius: 3px; padding: 5px 9px;
}}
QPushButton:hover, QToolButton:hover, QComboBox:hover, QTabBar::tab:hover {{
    background: {RAISED};
}}
QPushButton:focus, QToolButton:focus, QComboBox:focus, QDoubleSpinBox:focus,
QTabBar::tab:selected, QCheckBox:focus, QSlider:focus, QTableWidget:focus {{
    border: 1px solid {CYAN};
}}
QPushButton:checked {{ background: {RAISED}; border-color: {CYAN}; }}
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled, QDoubleSpinBox:disabled, QSpinBox:disabled,
QCheckBox:disabled, QTableWidget:disabled {{ color: #688591; }}
QCheckBox, QSlider {{ border: 1px solid transparent; padding: 2px; }}
QComboBox {{ combobox-popup: 0; }}
QFrame[panel="true"] QComboBox QComboBoxPrivateContainer,
QFrame[panel="true"] QComboBox QAbstractItemView,
QFrame[panel="true"] QComboBox QAbstractItemView QWidget#qt_scrollarea_viewport {{
    background: {PANEL};
}}
QFrame[panel="true"] QComboBox QAbstractItemView {{
    border: 1px solid {GRID};
    selection-background-color: {RAISED};
    selection-color: {TEXT};
}}
QFrame[panel="true"] QComboBox QAbstractItemView::item {{
    min-height: 24px;
    padding: 2px 5px;
}}
QMenu {{ background: {PANEL}; selection-background-color: {RAISED}; }}
QHeaderView::section {{ background: {RAISED}; padding: 5px; border: 1px solid {GRID}; }}
QTableWidget {{ gridline-color: {GRID}; selection-background-color: {RAISED}; }}
QScrollArea {{ border: 0; }}
QSplitter::handle {{ background: {GRID}; }}
QSplitter::handle:hover {{ background: {CYAN}; }}
QSlider::groove:horizontal {{ height: 4px; background: {GRID}; }}
QSlider::groove:vertical {{ width: 4px; background: {GRID}; }}
QSlider::handle:horizontal {{ width: 13px; margin: -5px 0; background: {CYAN}; border-radius: 2px; }}
QSlider::handle:vertical {{ height: 9px; margin: 0 -6px; background: {CYAN}; border-radius: 2px; }}
QSlider::handle:disabled {{ background: #688591; }}
QPushButton[transportAccent="true"]:enabled {{
    color: {ORANGE}; border-color: {ORANGE_BORDER};
}}
QPushButton[transportAccent="true"]:enabled:hover {{
    background: {ORANGE_HOVER}; border-color: {ORANGE};
}}
QPushButton[transportAccent="true"]:enabled:focus {{ border-color: {ORANGE}; }}
QSlider[transportAccent="true"]::handle:horizontal:enabled {{ background: {ORANGE}; }}
"""
