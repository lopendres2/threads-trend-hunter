"""Visual language for the desktop application."""

from __future__ import annotations

APP_QSS = r"""
* {
    font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif;
    font-size: 13px;
    color: #f2eee7;
}
QMainWindow, QWidget#appRoot {
    background: #100f0e;
}
QWidget {
    background: transparent;
}
QFrame#sidebar {
    background: #171513;
    border-right: 1px solid #2a2521;
}
QLabel#logoMark {
    color: #e07a5f;
    font-size: 26px;
    font-weight: 800;
    letter-spacing: 1px;
}
QLabel#logoSub {
    color: #8e857a;
    font-size: 9px;
    font-weight: 700;
    letter-spacing: 2px;
}
QLabel#h1 {
    font-size: 30px;
    font-weight: 750;
    color: #fbf8f2;
}
QLabel#h2 {
    font-size: 18px;
    font-weight: 700;
    color: #f7f2ea;
}
QLabel#h3 {
    font-size: 14px;
    font-weight: 650;
    color: #f4efe7;
}
QLabel#muted {
    color: #a59c90;
}
QLabel#small {
    color: #8f867b;
    font-size: 11px;
}
QLabel#accent {
    color: #e07a5f;
    font-weight: 650;
}
QLabel#success {
    color: #91c7ae;
}
QLabel#warning {
    color: #e9c46a;
}
QLabel#danger {
    color: #ef8a87;
}
QLabel#score {
    font-size: 24px;
    font-weight: 800;
    color: #fbf8f2;
}
QFrame#card {
    background: #191715;
    border: 1px solid #2d2823;
    border-radius: 16px;
}
QFrame#card:hover {
    border: 1px solid #3a332c;
}
QFrame#softCard {
    background: #141211;
    border: 1px solid #27221e;
    border-radius: 13px;
}
QFrame#demoBanner {
    background: #2a2118;
    border: 1px solid #5c472a;
    border-radius: 12px;
}
QFrame#accentCard {
    background: #241814;
    border: 1px solid #5e382d;
    border-radius: 16px;
}
QPushButton {
    background: #211e1b;
    border: 1px solid #3a332c;
    border-radius: 10px;
    padding: 8px 14px;
    color: #e9e2d8;
    font-weight: 550;
}
QPushButton:hover {
    background: #2a2521;
    border-color: #4b4238;
}
QPushButton:pressed {
    background: #181513;
}
QPushButton:disabled {
    color: #6f675e;
    border-color: #2a2521;
    background: #171513;
}
QPushButton#primary {
    background: #e07a5f;
    color: #1a100d;
    border: 1px solid #e07a5f;
    font-weight: 750;
}
QPushButton#primary:hover {
    background: #ef8b6e;
    border-color: #ef8b6e;
}
QPushButton#primary:disabled {
    background: #5b362d;
    border-color: #5b362d;
    color: #9c786d;
}
QPushButton#secondary {
    background: #24302b;
    border: 1px solid #3b5449;
    color: #a7d4bd;
    font-weight: 650;
}
QPushButton#secondary:hover {
    background: #2d3d36;
    border-color: #4e6d5e;
}
QPushButton#danger {
    background: transparent;
    border: 1px solid #6b3431;
    color: #ef8a87;
}
QPushButton#danger:hover {
    background: #2a1817;
}
QPushButton#ghost {
    background: transparent;
    border: 1px solid transparent;
    color: #b7aea3;
    font-weight: 550;
}
QPushButton#ghost:hover {
    background: #211e1b;
    color: #f2eee7;
}
QPushButton#nav {
    background: transparent;
    border: none;
    border-radius: 10px;
    padding: 11px 12px;
    text-align: left;
    color: #a59c90;
    font-weight: 550;
}
QPushButton#nav:hover {
    background: #211e1b;
    color: #f2eee7;
}
QPushButton#nav:checked {
    background: #2a1d18;
    color: #f4b39f;
    border-left: 3px solid #e07a5f;
}
QPushButton#chip {
    background: #141211;
    border: 1px solid #2f2924;
    border-radius: 15px;
    padding: 6px 12px;
    color: #a59c90;
    font-size: 12px;
}
QPushButton#chip:hover {
    border-color: #50453a;
    color: #e9e2d8;
}
QPushButton#chip:checked {
    background: #33231d;
    border-color: #8c4b39;
    color: #f0a48d;
}
QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDateTimeEdit {
    background: #12100f;
    border: 1px solid #332c26;
    border-radius: 9px;
    padding: 8px 10px;
    selection-background-color: #8c4b39;
    color: #f2eee7;
}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QComboBox:focus,
QSpinBox:focus, QDateTimeEdit:focus {
    border: 1px solid #b5644b;
}
QLineEdit:disabled, QTextEdit:disabled {
    color: #756c62;
}
QComboBox::drop-down {
    border: none;
    width: 26px;
}
QComboBox QAbstractItemView {
    background: #1a1715;
    border: 1px solid #3a332c;
    selection-background-color: #33231d;
    padding: 4px;
    outline: 0;
}
QScrollArea {
    border: none;
    background: transparent;
}
QScrollBar:vertical {
    background: transparent;
    width: 9px;
    margin: 2px;
}
QScrollBar::handle:vertical {
    background: #3a332c;
    border-radius: 4px;
    min-height: 30px;
}
QScrollBar::handle:vertical:hover {
    background: #51463c;
}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    height: 0;
    background: transparent;
}
QScrollBar:horizontal {
    background: transparent;
    height: 9px;
}
QScrollBar::handle:horizontal {
    background: #3a332c;
    border-radius: 4px;
    min-width: 30px;
}
QTableWidget, QTableView {
    background: transparent;
    border: none;
    gridline-color: transparent;
    selection-background-color: #2a1d18;
    alternate-background-color: transparent;
}
QHeaderView::section {
    background: transparent;
    color: #8f867b;
    border: none;
    border-bottom: 1px solid #2d2823;
    padding: 8px;
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
}
QTableWidget::item {
    border-bottom: 1px solid #241f1b;
    padding: 8px;
}
QTableWidget::item:selected {
    background: #2a1d18;
    color: #f7f2ea;
}
QTabWidget::pane {
    border: none;
    background: transparent;
}
QTabBar::tab {
    background: transparent;
    color: #8f867b;
    min-width: 110px;
    padding: 9px 12px;
    border-bottom: 2px solid transparent;
    font-weight: 600;
}
QTabBar::tab:hover {
    color: #d8d0c6;
}
QTabBar::tab:selected {
    color: #f0a48d;
    border-bottom: 2px solid #e07a5f;
}
QGroupBox {
    border: 1px solid #2d2823;
    border-radius: 14px;
    margin-top: 12px;
    padding: 18px 14px 12px 14px;
    font-weight: 700;
    color: #d8d0c6;
}
QGroupBox::title {
    subcontrol-origin: margin;
    left: 14px;
    padding: 0 6px;
    background: #191715;
}
QCheckBox {
    spacing: 8px;
    color: #d8d0c6;
}
QCheckBox::indicator {
    width: 17px;
    height: 17px;
    border-radius: 5px;
    border: 1px solid #4a4037;
    background: #12100f;
}
QCheckBox::indicator:checked {
    background: #e07a5f;
    border-color: #e07a5f;
}
QProgressBar {
    background: #241f1b;
    border: none;
    border-radius: 3px;
    height: 6px;
    text-align: center;
}
QProgressBar::chunk {
    background: #e07a5f;
    border-radius: 3px;
}
QCalendarWidget QWidget {
    alternate-background-color: #191715;
}
QCalendarWidget QAbstractItemView:enabled {
    background: #141211;
    color: #d8d0c6;
    selection-background-color: #7a4334;
    selection-color: #fff7f2;
    outline: 0;
}
QCalendarWidget QWidget#qt_calendar_navigationbar {
    background: #191715;
    border-bottom: 1px solid #2d2823;
}
QCalendarWidget QToolButton {
    background: transparent;
    color: #e9e2d8;
    border: none;
    padding: 5px;
}
QCalendarWidget QSpinBox {
    background: #191715;
    border: none;
}
QStatusBar {
    background: #141211;
    border-top: 1px solid #2a2521;
    color: #8f867b;
}
QStatusBar::item {
    border: none;
}
QToolTip {
    background: #201c19;
    color: #f2eee7;
    border: 1px solid #3a332c;
    padding: 5px;
}
QDialog {
    background: #141211;
}
QMessageBox {
    background: #141211;
}
QSplitter::handle {
    background: #241f1b;
    width: 1px;
}
"""
