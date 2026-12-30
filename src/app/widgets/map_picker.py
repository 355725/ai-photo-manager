"""地图选点控件：用 QtNetwork 拉 OSM 瓦片、自绘 slippy 地图（不依赖 QtWebEngine）。

为什么不用 QWebEngineView + Leaflet：冻结包里没有 PySide6.QtWebEngineWidgets（仅 .pyi 桩，
编译模块缺失），引入需额外安装并显著增大包体。本控件只用 PySide6.QtCore/Widgets/Network
（已在包内），免 API Key、首次联网后瓦片本地缓存可离线复用，符合 app 轻量哲学。

能力：
- 拖拽平移、滚轮/按钮缩放、点击或拖拽放置标记；
- 地名搜索（Nominatim 正向地理编码）跳转并落标记；
- 标记移动后 best-effort 反向地理编码回填地名；
- 网络不可用 / 瓦片缺失 → 灰底占位，绝不崩溃。

纯函数 `deg2num` / `num2deg` 可单测，与 UI 解耦。
"""
import math
import os
from typing import Optional, Tuple

from PySide6.QtCore import QByteArray, QObject, QPoint, QRect, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QFont, QMouseEvent, QPaintEvent, QPainter, QPixmap, QWheelEvent
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout, QWidget,
)

TILE = 256
_MIN_Z, _MAX_Z = 2, 18
_OSM = "https://tile.openstreetmap.org/{z}/{x}/{y}.png"


# --------------------------- 瓦片坐标数学（可单测） ---------------------------
def deg2num(lat: float, lon: float, z: int) -> Tuple[float, float]:
    """经纬度 → 浮点瓦片坐标 (x, y)。z 取整数，结果可为小数（介于相邻瓦片间）。"""
    lat = max(-85.05112878, min(85.05112878, lat))
    n = 2.0 ** z
    x = (lon + 180.0) / 360.0 * n
    lat_rad = math.radians(lat)
    y = (1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi) / 2.0 * n
    return x, y


def num2deg(x: float, y: float, z: int) -> Tuple[float, float]:
    """浮点瓦片坐标 → 经纬度 (lat, lon)。"""
    n = 2.0 ** z
    lon = x / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1.0 - 2.0 * y / n)))
    lat = math.degrees(lat_rad)
    return lat, lon


def _tile_cache_dir() -> str:
    d = os.path.expanduser("~/.cache/aiphoto/maptiles")
    os.makedirs(d, exist_ok=True)
    return d


def _tile_path(z: int, x: int, y: int) -> str:
    return os.path.join(_tile_cache_dir(), str(z), str(x), f"{y}.png")


class _TileLoader(QObject):
    """统一的瓦片获取：先查磁盘缓存，缺失再走网络。结果经信号回传。"""

    ready = Signal(int, int, int, object)   # z, x, y, QPixmap|None

    def __init__(self, parent=None):
        super().__init__(parent)
        self._net = QNetworkAccessManager(self)
        self._net.finished.connect(self._on_finished)
        self._pending = {}   # id(reply) -> (z,x,y)

    def fetch(self, z: int, x: int, y: int):
        cached = _tile_path(z, x, y)
        if os.path.isfile(cached):
            pm = QPixmap(cached)
            if not pm.isNull():
                self.ready.emit(z, x, y, pm)
                return
        url = QUrl(_OSM.format(z=z, x=x, y=y))
        req = QNetworkRequest(url)
        req.setHeader(QNetworkRequest.UserAgentHeader, "AI显影/1.22 (local-use)")
        req.setAttribute(QNetworkRequest.CacheLoadControlAttribute,
                         QNetworkRequest.PreferCache)
        reply = self._net.get(req)
        self._pending[id(reply)] = (z, x, y)

    def _on_finished(self, reply):
        key = self._pending.pop(id(reply), None)
        if key is None:
            reply.deleteLater()
            return
        z, x, y = key
        pm = None
        if reply.error() == QNetworkReply.NetworkError.NoError:
            data = reply.readAll().data()
            if data:
                pm = QPixmap()
                if pm.loadFromData(QByteArray(data)):
                    try:
                        os.makedirs(os.path.dirname(_tile_path(z, x, y)), exist_ok=True)
                        with open(_tile_path(z, x, y), "wb") as f:
                            f.write(data)
                    except OSError:
                        pass
        self.ready.emit(z, x, y, pm)
        reply.deleteLater()


class MapPicker(QWidget):
    """自绘 slippy 地图。set_location / location 读写标记；location_changed 信号。"""

    location_changed = Signal(float, float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._z = 12
        self._clat, self._clon = 30.6586, 104.0648   # 默认：成都（任意合理中心）
        self._marker: Optional[Tuple[float, float]] = None
        self._tiles: dict = {}
        self._dragging = False
        self._moved = False
        self._drag_px = QPoint()
        self._drag_clat = 0.0
        self._drag_clon = 0.0
        self._on_marker = False
        self._loader = _TileLoader(self)
        self._loader.ready.connect(self._on_tile)
        self.setMinimumSize(420, 320)
        self.setMouseTracking(True)

    # --------------------------- 坐标换算 ---------------------------
    def _center_xy(self) -> Tuple[float, float]:
        return deg2num(self._clat, self._clon, self._z)

    def _geo_at(self, px: int, py: int) -> Tuple[float, float]:
        cx, cy = self._center_xy()
        w, h = self.width(), self.height()
        tx = cx + (px - w / 2) / TILE
        ty = cy + (py - h / 2) / TILE
        return num2deg(tx, ty, self._z)

    def set_center(self, lat: float, lon: float):
        self._clat, self._clon = lat, lon
        self.update()

    # --------------------------- 标记读写 ---------------------------
    def set_location(self, lat: float, lon: float):
        if -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
            self._marker = (lat, lon)
            self._clat, self._clon = lat, lon
            self.update()

    def location(self) -> Optional[Tuple[float, float]]:
        return self._marker

    def clear_location(self):
        self._marker = None
        self.update()

    # --------------------------- 缩放 ---------------------------
    def zoom_by(self, delta: int, px: Optional[int] = None, py: Optional[int] = None):
        if px is None:
            px, py = self.width() // 2, self.height() // 2
        glat, glon = self._geo_at(px, py)
        nz = max(_MIN_Z, min(_MAX_Z, self._z + delta))
        if nz == self._z:
            return
        self._z = nz
        cx, cy = deg2num(glat, glon, nz)
        w, h = self.width(), self.height()
        self._clat, self._clon = num2deg(cx - (px - w / 2) / TILE,
                                          cy - (py - h / 2) / TILE, nz)
        self.update()

    def zoom_in(self):
        self.zoom_by(1)

    def zoom_out(self):
        self.zoom_by(-1)

    # --------------------------- 绘制 ---------------------------
    def paintEvent(self, _ev: QPaintEvent):
        w, h = self.width(), self.height()
        p = QPainter(self)
        p.fillRect(0, 0, w, h, QColor("#2A2C30"))
        cx, cy = self._center_xy()
        x0 = int(math.floor(cx - (w / 2) / TILE))
        x1 = int(math.ceil(cx + (w / 2) / TILE))
        y0 = int(math.floor(cy - (h / 2) / TILE))
        y1 = int(math.ceil(cy + (h / 2) / TILE))

        requested = set()
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                sx = int((tx - cx) * TILE + w / 2)
                sy = int((ty - cy) * TILE + h / 2)
                key = (self._z, tx, ty)
                pm = self._tiles.get(key)
                if pm is not None and not pm.isNull():
                    p.drawPixmap(sx, sy, pm)
                else:
                    p.fillRect(sx, sy, TILE, TILE, QColor("#3A3D42"))
                    if key not in requested:
                        requested.add(key)
                        self._loader.fetch(self._z, tx, ty)
        # 网格淡线（无瓦片时也有空间感）
        p.setPen(QColor(255, 255, 255, 18))
        for tx in range(x0, x1 + 1):
            sx = int((tx - cx) * TILE + w / 2)
            p.drawLine(sx, 0, sx, h)
        for ty in range(y0, y1 + 1):
            sy = int((ty - cy) * TILE + h / 2)
            p.drawLine(0, sy, w, sy)

        # 标记
        if self._marker is not None:
            mx, my = deg2num(self._marker[0], self._marker[1], self._z)
            sx = int((mx - cx) * TILE + w / 2)
            sy = int((my - cy) * TILE + h / 2)
            self._draw_pin(p, sx, sy)

        # 中心十字 + 坐标读数
        p.setPen(QColor(255, 255, 255, 40))
        p.drawLine(w / 2 - 8, h / 2, w / 2 + 8, h / 2)
        p.drawLine(w / 2, h / 2 - 8, w / 2, h / 2 + 8)
        geo = self._geo_at(w / 2, h / 2)
        p.setPen(QColor("#FFFFFF"))
        f = QFont()
        f.setPixelSize(11)
        p.setFont(f)
        p.drawText(QRect(8, h - 22, w - 16, 16),
                   Qt.AlignLeft | Qt.AlignVCenter,
                   f"{abs(geo[0]):.4f}°{'N' if geo[0] >= 0 else 'S'} "
                   f"{abs(geo[1]):.4f}°{'E' if geo[1] >= 0 else 'W'}")
        p.drawText(QRect(8, 6, w - 16, 16), Qt.AlignLeft | Qt.AlignTop,
                   "© OpenStreetMap")

    def _draw_pin(self, p: QPainter, x: int, y: int):
        p.setRenderHint(QPainter.Antialiasing)
        p.setPen(Qt.NoPen)
        p.setBrush(QColor("#E0533B"))
        p.drawEllipse(x - 9, y - 9, 18, 18)
        p.setBrush(QColor("#FFFFFF"))
        p.drawEllipse(x - 4, y - 4, 8, 8)

    def _on_tile(self, z, x, y, pm):
        if z == self._z:
            self._tiles[(z, x, y)] = pm
            self.update()

    # --------------------------- 鼠标 ---------------------------
    def mousePressEvent(self, ev: QMouseEvent):
        self._dragging = True
        self._moved = False
        self._drag_px = ev.pos()
        self._drag_clat, self._drag_clon = self._clat, self._clon
        # 点中已有标记 → 拖标记
        if self._marker is not None:
            mx, my = deg2num(self._marker[0], self._marker[1], self._z)
            sx = int((mx - self._center_xy()[0]) * TILE + self.width() / 2)
            sy = int((my - self._center_xy()[1]) * TILE + self.height() / 2)
            if (ev.pos().x() - sx) ** 2 + (ev.pos().y() - sy) ** 2 <= 12 ** 2:
                self._on_marker = True

    def mouseMoveEvent(self, ev: QMouseEvent):
        if not self._dragging:
            return
        dx = ev.pos().x() - self._drag_px.x()
        dy = ev.pos().y() - self._drag_px.y()
        if abs(dx) + abs(dy) > 3:
            self._moved = True
        if self._on_marker and self._marker is not None:
            self._marker = self._geo_at(ev.pos().x(), ev.pos().y())
            self.location_changed.emit(*self._marker)
            self.update()
            return
        # 平移：保持起点光标下的地理点不动
        cx0, cy0 = deg2num(self._drag_clat, self._drag_clon, self._z)
        ncx = cx0 - dx / TILE
        ncy = cy0 - dy / TILE
        self._clat, self._clon = num2deg(ncx, ncy, self._z)
        self.update()

    def mouseReleaseEvent(self, ev: QMouseEvent):
        if self._dragging and not self._moved and not self._on_marker:
            # 纯点击空白 → 放置/移动标记
            self._marker = self._geo_at(ev.pos().x(), ev.pos().y())
            self.location_changed.emit(*self._marker)
            self.update()
        self._dragging = False
        self._on_marker = False

    def wheelEvent(self, ev: QWheelEvent):
        delta = 1 if ev.angleDelta().y() > 0 else -1
        self.zoom_by(delta, ev.position().x(), ev.position().y())


class MapPickDialog(QDialog):
    """地图选点对话框：返回 (lat, lon)。place 由调用方按需反向地理编码。"""

    def __init__(self, parent=None, lat: Optional[float] = None, lon: Optional[float] = None):
        super().__init__(parent)
        self.setWindowTitle("地图选点")
        self.setMinimumSize(640, 520)
        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(10)

        # 必须先建 _map：下面放大/缩小按钮直接连它的槽（之前先连后建，
        # 打开「地图选点」必抛 AttributeError: 'MapPickDialog' has no attribute '_map'）
        self._map = MapPicker(self)
        if lat is not None and lon is not None:
            self._map.set_location(lat, lon)

        search = QHBoxLayout()
        search.setSpacing(8)
        self._search = QLineEdit()
        self._search.setPlaceholderText("搜索地点，如「稻城亚丁」「上海外滩」后回车")
        self._search.returnPressed.connect(self._do_search)
        search.addWidget(self._search, 1)
        btn_search = QPushButton("搜索")
        btn_search.clicked.connect(self._do_search)
        search.addWidget(btn_search)
        btn_zin = QPushButton("＋")
        btn_zin.setFixedWidth(34)
        btn_zin.clicked.connect(self._map.zoom_in)
        btn_zout = QPushButton("－")
        btn_zout.setFixedWidth(34)
        btn_zout.clicked.connect(self._map.zoom_out)
        search.addWidget(btn_zin)
        search.addWidget(btn_zout)
        root.addLayout(search)

        root.addWidget(self._map, 1)

        self._coord = QLabel()
        self._coord.setStyleSheet("color:rgba(235,235,245,160);")
        root.addWidget(self._coord)

        btns = QHBoxLayout()
        btns.addStretch(1)
        clear = QPushButton("清除标记")
        clear.clicked.connect(self._map.clear_location)
        btns.addWidget(clear)
        ok = QPushButton("确定")
        ok.setObjectName("primaryBtn")
        ok.clicked.connect(self.accept)
        btns.addWidget(ok)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        btns.addWidget(cancel)
        root.addLayout(btns)

        self._map.location_changed.connect(self._update_coord)
        self._update_coord(*(self._map.location() or (0.0, 0.0)))

    def _update_coord(self, lat, lon):
        if self._map.location() is None:
            self._coord.setText("尚未选点（点击地图放置标记）")
        else:
            self._coord.setText(
                f"已选：{abs(lat):.5f}°{'N' if lat >= 0 else 'S'} "
                f"{abs(lon):.5f}°{'E' if lon >= 0 else 'W'}")

    def _do_search(self):
        from src.core.geocode import forward
        q = self._search.text().strip()
        if not q:
            return
        results = forward(q, limit=1)
        if results:
            lat, lon, name = results[0]
            self._map.set_location(lat, lon)
            self._coord.setText(f"已定位：{name}")
        else:
            self._coord.setText("未找到该地点，换关键词试试")

    def chosen(self) -> Optional[Tuple[float, float]]:
        return self._map.location()
