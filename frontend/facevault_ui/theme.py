"""Dark purple FaceVault stylesheet tailored for Qt6 / KDE Plasma on Linux."""

APP_STYLESHEET = """
QMainWindow, QDialog, QWidget {
    background-color: #0F0F14;
    color: #E2E8F0;
    font-family: "Inter", "Noto Sans", "DejaVu Sans", sans-serif;
    font-size: 13px;
}

QFrame#NavRail {
    background-color: #12121C;
    border-right: 1px solid #2D2D44;
}

QLabel#AppBrand {
    color: #C4B5FD;
    font-size: 17px;
    font-weight: 700;
    padding: 8px 12px;
}

QListWidget#NavList {
    background-color: #12121C;
    border: none;
    outline: none;
    padding: 4px;
}

QListWidget#NavList::item {
    color: #94A3B8;
    padding: 10px 14px;
    margin: 2px 4px;
    border-radius: 6px;
    font-weight: 500;
}

QListWidget#NavList::item:hover {
    background-color: #1E1E30;
    color: #C4B5FD;
}

QListWidget#NavList::item:selected {
    background-color: #1E1B4B;
    color: #A78BFA;
    font-weight: 600;
}

QFrame#GpuFooter {
    background-color: #1E1E30;
    border-top: 1px solid #2D2D44;
}

QFrame.Card, QFrame#Card {
    background-color: #1A1A2E;
    border: 1px solid #2D2D44;
    border-radius: 8px;
}

QFrame.Panel, QFrame#Panel {
    background-color: #12121C;
    border: 1px solid #2D2D44;
    border-radius: 8px;
}

QLabel.PageTitle {
    color: #C4B5FD;
    font-size: 22px;
    font-weight: 700;
}

QLabel.SectionTitle {
    color: #C4B5FD;
    font-size: 15px;
    font-weight: 600;
}

QLabel.StatValue {
    color: #A78BFA;
    font-size: 28px;
    font-weight: 700;
}

QLabel.Muted {
    color: #94A3B8;
}

QLabel.Caption {
    color: #64748B;
    font-size: 11px;
}

QLabel.AccentText {
    color: #A78BFA;
}

QLabel.SuccessText {
    color: #10B981;
    font-weight: 600;
}

QLabel.WarningText {
    color: #F59E0B;
    font-weight: 600;
}

QLabel.ErrorText {
    color: #EF4444;
    font-weight: 600;
}

QPushButton {
    background-color: #1E1B4B;
    color: #C4B5FD;
    border: 1px solid #2D2D44;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}

QPushButton:hover {
    background-color: #2D2A6E;
    border-color: #7C3AED;
}

QPushButton:pressed {
    background-color: #18163B;
}

QPushButton:disabled {
    background-color: #181824;
    color: #475569;
    border-color: #232336;
}

QPushButton.Primary {
    background-color: #7C3AED;
    color: #FFFFFF;
    border: none;
}

QPushButton.Primary:hover {
    background-color: #6D28D9;
}

QPushButton.Primary:disabled {
    background-color: #3B2763;
    color: #94A3B8;
}

QPushButton.Danger {
    background-color: #EF4444;
    color: #FFFFFF;
    border: none;
}

QPushButton.Danger:hover {
    background-color: #DC2626;
}

QPushButton.Danger:disabled {
    background-color: #4C1D1D;
    color: #94A3B8;
}

QPushButton.DangerOutline {
    background-color: #7F1D1D;
    color: #FFFFFF;
    border: 1px solid #EF4444;
}

QPushButton.DangerOutline:hover {
    background-color: #991B1B;
}

QLineEdit, QComboBox, QTextEdit, QPlainTextEdit, QSpinBox, QDoubleSpinBox {
    background-color: #1A1A2E;
    color: #E2E8F0;
    border: 1px solid #2D2D44;
    border-radius: 6px;
    padding: 6px 10px;
}

QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {
    border-color: #7C3AED;
}

QComboBox::drop-down {
    border: none;
    width: 24px;
}

QComboBox QAbstractItemView {
    background-color: #1A1A2E;
    color: #E2E8F0;
    border: 1px solid #2D2D44;
    selection-background-color: #2D1B6B;
    selection-color: #E9D5FF;
}

QPlainTextEdit#ConsoleLog {
    background-color: #0C0C12;
    color: #34D399;
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 12px;
    border: 1px solid #2D2D44;
    border-radius: 6px;
}

QPlainTextEdit#BenchmarkLog {
    background-color: #0C0C12;
    color: #94A3B8;
    font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace;
    font-size: 12px;
    border: 1px solid #2D2D44;
    border-radius: 6px;
}

QListWidget, QTableWidget {
    background-color: #0C0C12;
    color: #E2E8F0;
    border: 1px solid #2D2D44;
    border-radius: 6px;
    gridline-color: #232336;
}

QListWidget::item:selected, QTableWidget::item:selected {
    background-color: #2D1B6B;
    color: #E9D5FF;
}

QHeaderView::section {
    background-color: #181824;
    color: #C4B5FD;
    font-weight: 700;
    padding: 6px 10px;
    border: none;
    border-bottom: 1px solid #2D2D44;
}

QProgressBar {
    background-color: #1A1A2E;
    border: 1px solid #2D2D44;
    border-radius: 4px;
    text-align: center;
    color: #E2E8F0;
}

QProgressBar::chunk {
    background-color: #7C3AED;
    border-radius: 3px;
}

QScrollArea {
    background-color: transparent;
    border: none;
}

QScrollBar:vertical {
    background: #12121C;
    width: 10px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background: #2D2D44;
    border-radius: 5px;
    min-height: 28px;
}

QScrollBar::handle:vertical:hover {
    background: #4C4C70;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar:horizontal {
    background: #12121C;
    height: 10px;
    margin: 0;
}

QScrollBar::handle:horizontal {
    background: #2D2D44;
    border-radius: 5px;
    min-width: 28px;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal {
    width: 0;
}

QCheckBox {
    spacing: 8px;
    color: #E2E8F0;
}

QCheckBox::indicator {
    width: 16px;
    height: 16px;
    border-radius: 4px;
    border: 1px solid #4C4C70;
    background-color: #12121C;
}

QCheckBox::indicator:checked {
    background-color: #7C3AED;
    border-color: #A78BFA;
}

QCheckBox::indicator:indeterminate {
    background-color: #4C1D95;
    border-color: #A78BFA;
}

QToolTip {
    background-color: #1A1A2E;
    color: #E2E8F0;
    border: 1px solid #7C3AED;
    padding: 4px 8px;
}
"""
