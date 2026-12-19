"""Local artwork and palette shared by the desktop and in-game panels."""
from __future__ import annotations

from functools import lru_cache
from math import sin, cos, pi
import random
import sys

from PySide6.QtCore import Qt, QPointF, QRectF
from PySide6.QtGui import (QColor, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
                           QPolygonF, QRadialGradient)
from PySide6.QtWidgets import QWidget


STYLE = """
* { font-family:'Microsoft YaHei UI'; font-size:13px; color:#ecf2f3;
    selection-background-color:#18536a; selection-color:#ffffff; }
QMainWindow, QDialog, QMessageBox { background:#071522; }
QLabel { background:transparent; border:0; }
QLabel#muted { color:#9bb7c6; }
QLabel#title { font-size:23px; font-weight:700; color:#f4ddaa; }
QLabel#status { font-size:15px; color:#f0e6d1; font-weight:600; }
QLabel#kicker { color:#6ee5ef; font-weight:600; font-size:12px; letter-spacing:2px; }
QLabel#heroName { font-size:19px; font-weight:700; color:#f0ddbc; }
QLabel#bannerTitle { font-size:30px; font-weight:700; color:#ffe9bb; letter-spacing:2px; }
QLabel#note { color:#a6c2cd; font-size:12px; }
QLabel#statValue { color:#fbebc3; font-size:17px; font-weight:700; }
QFrame#panel { background:#0c2233; border:1px solid #244657; border-radius:5px; }
QFrame#inset { background:rgba(10,32,48,220); border:1px solid #244657; border-radius:4px; }
QFrame#rail { background:rgba(5,18,29,222); border-right:1px solid #274450; }
QFrame#bar { background:rgba(5,18,29,158); border-bottom:1px solid #2a4954; }
QFrame#foot { background:#071521; border-top:1px solid #203e4f; }
QPushButton { background:#0e293b; border:1px solid #366073; border-radius:4px;
             color:#d2e8ef; padding:8px 13px; }
QPushButton:hover, QPushButton:focus { background:#153d4e; color:#ffe5ad; border-color:#c9a86c; }
QPushButton:pressed { background:#235268; }
QPushButton:disabled { color:#658693; border-color:#1e3948; background:#0b1e2b; }
QPushButton#primary { background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #f4d89c,stop:1 #cc9d58);
    border:1px solid #f6d393; border-radius:3px; color:#081d28; font-weight:700; }
QPushButton#primary:hover, QPushButton#primary:focus { background:#ffe5aa; border-color:#fff7df; }
QPushButton#primary:pressed { background:#bf955d; }
QPushButton#primary:disabled { background:#183b4e; border:1px solid #34566a; color:#a8c6d3; }
QPushButton#quiet { border:none; background:transparent; color:#a8c1cc; padding:4px 7px; }
QPushButton#quiet:hover, QPushButton#quiet:focus { color:#ffe9b0; background:#143141; }
QPushButton#link { border:none; background:transparent; color:#63d6e4; padding:3px 4px; }
QPushButton#link:hover, QPushButton#link:focus { color:#ffde9d; }
QPushButton#nav { border:none; border-left:3px solid transparent; border-radius:0;
    background:transparent; text-align:left; padding:6px 7px 6px 17px; color:#b2c9d5; font-size:14px; }
QPushButton#nav:hover, QPushButton#nav:focus { background:#102c3b; color:#fae4b0; }
QPushButton#nav:checked { background:qlineargradient(x1:0,y1:0,x2:1,y2:0,stop:0 #1b4659,stop:1 #0c2434);
    border-left:3px solid #e6ba6f; color:#f6d897; font-weight:600; }
QPushButton#updateBadge { background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #f5d998,stop:.52 #d9a95c,stop:1 #a9783f);
    border:1px solid #ffe7ad; border-radius:5px; color:#081d28; padding:5px 8px; font-size:12px; font-weight:700; }
QPushButton#updateBadge:hover, QPushButton#updateBadge:focus { background:#ffe7ad; border-color:#ffffff; color:#071522; }
QPushButton#updateBadge:pressed { background:#bd8c4c; border-color:#f4ca7b; }
QProgressBar { background:#163647; border:none; border-radius:2px; }
QProgressBar::chunk { background:#53dce9; border-radius:2px; }
QLabel#download { color:#9bbac7; font-size:12px; }
QLabel#download[phase="success"] { color:#85debb; }
QLabel#download[phase="error"] { color:#ffae9c; }
QLabel#download[phase="working"] { color:#eed293; }
QComboBox, QLineEdit, QSpinBox { color:#eff5f4; background:#071a28; border:1px solid #32556a;
    border-radius:3px; padding:7px 9px; }
QComboBox:hover, QLineEdit:hover, QSpinBox:hover { border-color:#598797; }
QComboBox:focus, QLineEdit:focus, QSpinBox:focus { border-color:#6cdce8; }
QComboBox:disabled, QLineEdit:disabled { color:#7797a7; border-color:#244253; }
QComboBox QLineEdit { background:transparent; border:0; padding:0; }
QComboBox QAbstractItemView, QListView { background:#0c2333; border:1px solid #3d6576;
    selection-background-color:#195067; selection-color:#ffe6b7; outline:none; }
QListView::item { min-height:29px; }
QTabWidget::pane { border:none; border-top:1px solid #284858; background:transparent; }
QTabWidget#pages::pane { border:0; background:transparent; }
QTabBar::tab { background:transparent; padding:10px 17px; color:#a8c5d3;
    font-size:14px; border-bottom:2px solid transparent; }
QTabBar::tab:hover { color:#7be6f3; }
QTabBar::tab:selected { color:#f6d99f; border-bottom:2px solid #e4b968;
    background:qlineargradient(x1:0,y1:0,x2:0,y2:1,stop:0 #0b2234,stop:1 #183443); }
QTextBrowser { background:#071522; border:0; padding:8px; color:#ecf2f3; }
QTableWidget { background:#0a1d2b; alternate-background-color:#0d2535; border:0;
    outline:none; gridline-color:#1b3b4c; }
QHeaderView::section { background:#102e41; border:0; color:#d1c4a8; padding:8px; }
QTableWidget::item { border-bottom:1px solid #183747; padding:5px; }
QTableWidget::item:hover { background:#15374a; }
QScrollBar:vertical { background:#081a29; width:8px; margin:0; }
QScrollBar::handle:vertical { background:#335669; border-radius:3px; min-height:28px; }
QScrollBar::handle:vertical:hover { background:#538997; }
QScrollBar:horizontal { background:#081a29; height:8px; }
QScrollBar::handle:horizontal { background:#335669; min-width:28px; }
QScrollBar::add-line, QScrollBar::sub-line { width:0; height:0; }
QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }
QCheckBox { background:transparent; spacing:9px; }
QCheckBox::indicator { width:14px; height:14px; border:1px solid #457388; border-radius:3px; background:#071826; }
QCheckBox::indicator:hover { border-color:#efc780; }
QCheckBox::indicator:checked { background:#60e0ec; border:3px solid #205b6a; width:10px; height:10px; }
QSpinBox { padding:4px 7px; }
QSlider:horizontal { min-height:23px; }
QSlider::groove:horizontal { background:#213e51; height:4px; border-radius:2px; }
QSlider::sub-page:horizontal { background:#409faa; border-radius:2px; }
QSlider::handle:horizontal { background:#efcd83; border:2px solid #ffd994; width:10px;
    border-radius:7px; margin:-5px 0; }
QSlider::handle:horizontal:hover, QSlider::handle:horizontal:focus { background:#93f2f7; border-color:#6ae2e9; }
QMenu { background:#0a1d2b; border:1px solid #496977; padding:5px; }
QMenu::item { padding:7px 22px; }
QMenu::item:selected { color:#ffe3aa; background:#154052; }
QMenu::separator { height:1px; margin:4px; background:#305163; }
QToolTip { color:#f8e2b5; background:#0b2232; border:1px solid #8b784e; padding:4px; }
"""


def dark_caption(widget):
    """Keep native snapping, resizing and accessibility, with a matching title bar."""
    if sys.platform != "win32" or widget.screen() is None:
        return
    from PySide6.QtGui import QGuiApplication
    if QGuiApplication.platformName() != "windows":
        return
    import ctypes
    try:
        dwm = ctypes.windll.dwmapi
        hwnd = ctypes.c_void_p(int(widget.winId()))
        for attr, value in ((20, 1), (35, 0x1E1308), (36, 0xC7E2F7)):
            value = ctypes.c_int(value)
            dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(value), ctypes.sizeof(value))
    except (AttributeError, OSError):
        pass


def poly(points):
    return QPolygonF([QPointF(x, y) for x, y in points])


def gem(p, scale=1):
    p.save()
    p.scale(scale, scale)
    # Hand-cut facets with a pale core and cool reflected light.
    facets = [
        ([(-28, -21), (0, -57), (0, -32)], "#80f6fa"),
        ([(0, -57), (28, -21), (0, -32)], "#19b9e3"),
        ([(-28, -21), (0, -32), (-13, -10)], "#34cde8"),
        ([(0, -32), (28, -21), (13, -10)], "#0576b3"),
        ([(-28, -21), (-13, -10), (0, 55)], "#0977b2"),
        ([(28, -21), (13, -10), (0, 55)], "#064882"),
        ([(0, -32), (-13, -10), (0, 55)], "#98f8ff"),
        ([(0, -32), (13, -10), (0, 55)], "#15d5f3"),
        ([(-13, -10), (0, -32), (0, -3)], "#e2ffff"),
        ([(13, -10), (0, -32), (0, -3)], "#65faff"),
        ([(0, 55), (-13, -10), (0, -3)], "#4dbdeb"),
        ([(0, 55), (13, -10), (0, -3)], "#0b89db"),
    ]
    for points, color in facets:
        p.setPen(QPen(QColor(color), .6))
        p.setBrush(QColor(color))
        p.drawPolygon(poly(points))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor("#99f6fa"), 1))
    p.drawPolygon(poly([(0,-57), (28,-21), (0,55), (-28,-21)]))
    p.restore()


def ring(p, r, color, width=1, start=0, span=360):
    p.setPen(QPen(QColor(color), width))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(-r, -r, 2*r, 2*r), round(start*16), round(span*16))


def star(p, x, y, size, color):
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(color))
    p.drawPolygon(poly([(x+cos(i*pi/4)*size*f, y+sin(i*pi/4)*size*f)
                        for i,f in enumerate((.65,.19,1,.19,.65,.19,1,.19))]))


def halo(p, x, y, r, color):
    light = QRadialGradient(x, y, r)
    ink = QColor(color)
    light.setColorAt(0, ink)
    ink.setAlpha(0)
    light.setColorAt(1, ink)
    p.fillRect(QRectF(x-r,y-r,2*r,2*r),light)


def compass(p, x, y, scale):
    p.save()
    p.translate(x, y)
    p.scale(scale, scale)
    halo(p, 0, 0, 145, "#aa0089b7")
    for r, color, width in [(130,"#384e54",1), (113,"#6f6955",.8), (94,"#275568",1),
                            (77,"#ac8751",1.2), (69,"#388497",1), (57,"#6cc4cc",.6)]:
        ring(p, r, color, width)
    for n in range(60):
        p.save()
        p.rotate(n*6)
        p.setPen(QPen(QColor("#ac975f" if n%5==0 else "#426a73"), 1.5 if n%5==0 else 1))
        p.drawLine(0, 96, 0, 105 if n%5==0 else 100)
        p.restore()
    for n in range(6):
        ring(p, 86, "#a38451", 3, 60*n+6, 48)
        ring(p, 83, "#e7c988", 1, 60*n+6, 48)
        p.save()
        p.rotate(n*60)
        p.setPen(QPen(QColor("#a58a55"), .9))
        p.setBrush(QColor("#071c2e"))
        p.drawPolygon(poly([(-7,84), (0,73), (7,84), (0,107)]))
        p.setBrush(QColor("#83eef5"))
        p.drawPolygon(poly([(-3,84),(0,79),(3,84),(0,94)]))
        p.restore()
    for r, col in ((74,"#78ccd4"), (64,"#ac8e53")):
        p.setPen(QPen(QColor(col), .9))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPolygon(poly([(r*sin(i*pi/3), r*cos(i*pi/3)) for i in range(6)]))
    for sign in (-1, 1):
        p.save()
        p.scale(sign, 1)
        for points in [[(31,-7),(58,-23),(108,-29),(66,-14),(51,-2),(30,10)],
                       [(27,16),(55,2),(91,-3),(63,10),(36,19),(18,38)],
                       [(16,45),(35,25),(61,20),(47,32),(21,45),(0,70)]]:
            p.setPen(QPen(QColor("#e4be7a"), 1))
            p.setBrush(QColor("#644d32"))
            p.drawPolygon(poly(points))
            p.setBrush(QColor("#eac07b"))
            p.drawPolygon(poly(points[:4]))
        p.restore()
    halo(p, 0, -9, 61, "#dd03c7f9")
    gem(p)
    star(p, -20, -25, 9, "#ffffff")
    star(p, 0, -58, 6, "#ddfff9")
    p.restore()


class HexBackdrop(QWidget):
    def paintEvent(self, event):
        w, h = self.width(), self.height()
        with QPainter(self) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            grad = QLinearGradient(0,0,w*.4,h)
            grad.setColorAt(0, QColor("#0d2a3b"))
            grad.setColorAt(.48, QColor("#071724"))
            grad.setColorAt(1, QColor("#05101d"))
            p.fillRect(self.rect(), grad)
            halo(p, w*.86, -h*.1, w*.55, "#54135c74")
            p.setPen(QPen(QColor("#132e5162"),1))
            for i in range(9):
                for j in range(7):
                    x,y = w-i*39, j*45+(i%2)*22.5
                    p.drawPolygon(poly([(x+26*cos(n*pi/3),y+26*sin(n*pi/3)) for n in range(6)]))
            p.setPen(QPen(QColor("#a78757"),1))
            p.drawLine(0, 0, w, 0)


class CrystalBanner(QWidget):
    """Artwork is cached per window size, including at fractional display scales."""
    def __init__(self):
        super().__init__()
        self._art = None

    def paintEvent(self, event):
        w, h, d = self.width(), self.height(), self.devicePixelRatioF()
        if not self._art or self._art[0] != (w, h, d):
            image = QPixmap(round(w*d), round(h*d))
            image.setDevicePixelRatio(d)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as p:
                p.setRenderHint(QPainter.RenderHint.Antialiasing)
                outline = QPainterPath()
                outline.addPolygon(poly([(0,0),(w-14,0),(w,14),(w,h),(14,h),(0,h-14)]))
                outline.closeSubpath()
                p.setClipPath(outline)
                grad = QLinearGradient(0,0,w,h)
                for t, col in ((0,"#103047"),(.4,"#081c30"),(.78,"#10354d"),(1,"#091827")):
                    grad.setColorAt(t,QColor(col))
                p.fillRect(self.rect(),grad)
                x,y = w*.77,h*.50
                s = min(w/865,h/210)
                p.setPen(QPen(QColor("#39596168"), 1))
                for r in range(-5,6):
                    p.drawLine(QPointF(x,y),QPointF(w,y+r*49))
                    p.drawLine(QPointF(x,y),QPointF(w*.26,y+r*52))
                halo(p,x,y,260*s,"#93157a93")
                p.save()
                p.translate(x,y)
                for r in (166,171,222,266):
                    ring(p, r*s, "#48648a92",.8)
                p.restore()
                rng = random.Random(8)
                for _ in range(115):
                    cx, cy = rng.uniform(.40*w,w), rng.uniform(0,h)
                    star(p, cx,cy,rng.uniform(.5,3.8),rng.choice(("#9389ebf9","#99ffd597","#cfffffff")))
                compass(p,x,y,s)
                p.setClipping(False)
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor("#587179"),1.5))
                p.drawPath(outline)
                p.setPen(QPen(QColor("#dcbe80"),2))
                p.drawPolyline(poly([(0,h-45),(0,h-14),(14,h),(57,h)]))
                p.drawPolyline(poly([(w-57,0),(w-14,0),(w,14),(w,45)]))
            self._art = ((w,h,d), image)
        with QPainter(self) as p:
            p.drawPixmap(0,0,self._art[1])


@lru_cache(maxsize=64)
def sigil(kind, size):
    """Small, independently drawn emblems for each action and page."""
    image = QPixmap(size*2, size*2)
    image.fill(Qt.GlobalColor.transparent)
    image.setDevicePixelRatio(2)
    with QPainter(image) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size/64, size/64)
        color = {"hero":"#6fdef6", "card":"#c5a0ff", "shop":"#ffd383", "battle":"#7ee3c1",
                 "rank":"#f4cc82", "gear":"#badbeb", "book":"#83bfff"}.get(kind, "#6cebf8")
        gold, dark = "#f2cf88", "#062031"
        def shape(points, fill, edge=gold, width=1.7):
            p.setPen(QPen(QColor(edge),width))
            p.setBrush(QColor(fill))
            p.drawPolygon(poly(points))
        def stroke(points, ink, width=2.4):
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(ink),width))
            p.drawPolyline(poly(points))
        if size >= 31 or kind == "logo":
            shape([(32,1),(59,16),(59,48),(32,63),(5,48),(5,16)],dark,"#d5af70",1.5)
            shape([(32,6),(54,19),(54,45),(32,58),(10,45),(10,19)],"#103a4b",color,1)
            halo(p,32,31,23,"#80208eb4")
        else:
            p.translate(32,32)
            p.scale(1.39,1.39)
            p.translate(-32,-32)
        if kind == "hero":
            shape([(16,24),(32,14),(48,24),(44,38),(36,48),(39,32),(32,35),(25,32),(28,48),(20,38)],dark,gold,2.8)
            shape([(32,20),(37,24),(32,32),(27,24)],color,color,1)
            shape([(26,39),(32,43),(38,39),(32,51)],color,color,1)
        elif kind == "card":
            shape([(14,23),(34,15),(44,41),(24,49)],dark,color,2.4)
            shape([(29,15),(50,22),(40,50),(19,43)],dark,gold,2.4)
            shape([(37,23),(40,34),(31,41),(28,30)],color,color)
        elif kind == "shop":
            shape([(15,26),(32,17),(49,26),(49,40),(32,49),(15,40)],dark,gold,2.5)
            shape([(15,26),(32,17),(49,26),(32,35)],color)
            stroke([(32,35),(32,49)],gold)
        elif kind in ("book","help"):
            for sign in (1,-1):
                x = 32 + 16*sign
                shape([(32,24),(x,19),(x,40),(32,45)],dark,gold,2.6)
                for y in (30,36):
                    stroke([(32+4*sign,y),(x-3*sign,y-3)],color)
        elif kind == "draft":
            for x in (20,44):
                shape([(x,20),(x+6,24),(x+4,32),(x-4,32),(x-6,24)],dark,color,2)
                stroke([(x-7,42),(x-5,36),(x+4,36),(x+7,42)],color,2)
            shape([(32,14),(40,18),(38,29),(32,33),(26,29),(24,18)],dark,gold,2.4)
            shape([(21,47),(23,38),(32,35),(41,38),(43,47)],dark,gold,2.4)
        elif kind == "battle":
            shape([(16,19),(32,14),(48,19),(45,38),(32,50),(19,38)],dark,gold,2.7)
            shape([(32,20),(39,30),(32,43),(25,30)],color,color,1)
        elif kind == "info":
            p.translate(32,32)
            ring(p,17,gold,2.6)
            stroke([(0,-2),(0,10)],color,3.7)
            star(p,0,-8,4,color)
        elif kind == "rank":
            shape([(14,24),(26,31),(32,17),(38,31),(50,24),(44,41),(20,41)],dark,gold,2.8)
            stroke([(21,47),(43,47)],color,2.8)
            star(p,32,34,6,color)
        elif kind == "gear":
            p.save()
            p.translate(32,32)
            ring(p,12,gold,3)
            ring(p,5,color,2)
            for _ in range(8):
                p.rotate(45)
                stroke([(0,12),(0,18)],gold,4.5)
            p.restore()
        elif kind == "update":
            p.translate(32,32)
            for _ in range(2):
                p.rotate(180)
                ring(p,15,color,3,18,128)
                stroke([(-16,-15),(-13,-7),(-5,-10)],gold,3)
        else:
            p.translate(32,32)
            for sign in (-1,1):
                shape([(sign*11,-3),(sign*23,-10),(sign*17,2),(sign*7,9)],"#cc9a4e",gold)
            gem(p,.33)
    return image
