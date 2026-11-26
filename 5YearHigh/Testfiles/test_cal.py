import sys
from PySide6.QtWidgets import QApplication, QCalendarWidget
from PySide6.QtGui import QColor

app = QApplication(sys.argv)
C = {"bg": "#1e1e1e", "surface": "#2d2d2d", "text": "#ffffff", "green": "#4caf50", "border": "#3d3d3d"}

cal = QCalendarWidget()
cal_style = f"""
QCalendarWidget QWidget#qt_calendar_navigationbar {{
    background-color: {C['surface']};
}}
QCalendarWidget QToolButton {{
    color: {C['text']};
    background-color: transparent;
}}
QCalendarWidget QAbstractItemView:enabled {{
    background-color: {C['bg']};
    color: {C['text']};
    selection-background-color: {C['green']};
    selection-color: white;
}}
"""
cal.setStyleSheet(cal_style)
cal.setMinimumSize(300, 250)
cal.show()
# Render to image
pixmap = cal.grab()
pixmap.save("test_cal.png")
