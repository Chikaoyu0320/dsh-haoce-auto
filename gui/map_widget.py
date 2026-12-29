# -*- coding: utf-8 -*-
"""地图选点控件（tkinter Canvas + 高德栅格瓦片，GCJ-02 坐标系）。

为什么自己写：
  - 高德 staticmap 接口对该 key 报 USERKEY_PLAT_NOMATCH，改用公开的
    webrd0x.is.autonavi.com 栅格瓦片，按需请求、内存缓存；
  - 只依赖 Pillow（已内置在 DSH Python 运行时），不需要额外安装。

坐标系：瓦片为 GCJ-02，与 App 最终上报的坐标口径一致，因此界面显示/输入
的都是 GCJ-02；WGS-84 由调用方用 geo.gcj02_to_wgs84 换算。
"""

import io
import math
import queue
import threading
import tkinter as tk

try:
    import requests
    _HAS_REQ = True
except Exception:
    _HAS_REQ = False

import urllib.request

from PIL import Image, ImageTk

TILE = 256
TILE_URL = ('https://{srv}.is.autonavi.com/appmaptile?lang=zh_cn&size=1'
            '&scale=1&style=8&x={x}&y={y}&z={z}')
SRVS = ('webrd01', 'webrd02', 'webrd03', 'webrd04')


def lnglat_to_pixel(lng, lat, zoom):
    world = TILE * (2 ** zoom)
    x = (lng + 180.0) / 360.0 * world
    lat_r = math.radians(max(-85.05112878, min(85.05112878, lat)))
    y = (1.0 - math.asinh(math.tan(lat_r)) / math.pi) / 2.0 * world
    return x, y


def pixel_to_lnglat(x, y, zoom):
    world = TILE * (2 ** zoom)
    lng = x / world * 360.0 - 180.0
    n = math.pi - 2.0 * math.pi * y / world
    lat = math.degrees(math.atan(math.sinh(n)))
    return lng, lat


class MapView(tk.Canvas):
    """可拖动、可缩放的地图，支持点击选点、考场矩形、预设标记。"""

    def __init__(self, parent, center=(116.397477, 39.908692), zoom=16, height=420,
                 on_pick=None, **kw):
        super().__init__(parent, height=height, bg='#EAEEF3', highlightthickness=0,
                         cursor='crosshair', **kw)
        self.center = (float(center[0]), float(center[1]))
        self.zoom = int(zoom)
        self.on_pick = on_pick
        self._tiles = {}          # (z,x,y) -> PhotoImage
        self._pending = set()     # 正在下载的 key
        self._queue = queue.Queue()
        self._cache_order = []
        self._drag = None
        self._moved = False
        self._anim = None
        self._result_queue = queue.Queue()
        self.marker = None        # (lng, lat) 当前选点
        self.rects = []           # [{'min_lng','max_lng','min_lat','max_lat','color','dash'}]
        self.markers = []         # [{'lng','lat','label','color'}]
        self._suppress_tile_redraw = False

        self.bind('<Configure>', lambda e: self.redraw())
        self.bind('<ButtonPress-1>', self._on_press)
        self.bind('<B1-Motion>', self._on_drag)
        self.bind('<ButtonRelease-1>', self._on_release)
        self.bind('<MouseWheel>', self._on_wheel)
        self.bind('<Button-4>', lambda e: self._zoom_at(e.x, e.y, +1))
        self.bind('<Button-5>', lambda e: self._zoom_at(e.x, e.y, -1))

        self._session = None
        if _HAS_REQ:
            self._session = requests.Session()
            self._session.trust_env = False
        threading.Thread(target=self._tile_worker, daemon=True).start()
        self.after(80, self._drain)

    # ------------------------------------------------ 坐标
    def to_screen(self, lng, lat):
        cx, cy = lnglat_to_pixel(self.center[0], self.center[1], self.zoom)
        x, y = lnglat_to_pixel(lng, lat, self.zoom)
        w, h = self.winfo_width(), self.winfo_height()
        return (x - cx + w / 2.0, y - cy + h / 2.0)

    def from_screen(self, sx, sy):
        w, h = self.winfo_width(), self.winfo_height()
        cx, cy = lnglat_to_pixel(self.center[0], self.center[1], self.zoom)
        x = sx - w / 2.0 + cx
        y = sy - h / 2.0 + cy
        return pixel_to_lnglat(x, y, self.zoom)

    # ------------------------------------------------ 外部接口
    def set_center(self, lng, lat, zoom=None, animate=False):
        if zoom is not None:
            self.zoom = max(3, min(18, int(zoom)))
        target = (float(lng), float(lat))
        if animate and (abs(target[0] - self.center[0]) > 1e-7
                        or abs(target[1] - self.center[1]) > 1e-7):
            self._animate_center(target)
        else:
            self.center = target
            self.redraw()

    def _animate_center(self, target):
        if self._anim:
            try:
                self.after_cancel(self._anim)
            except Exception:
                pass
        start = self.center
        steps = 8
        def step(i):
            t = i / steps
            t = 1 - (1 - t) ** 3
            self.center = (start[0] + (target[0] - start[0]) * t,
                           start[1] + (target[1] - start[1]) * t)
            self.redraw()
            if i < steps:
                self._anim = self.after(25, lambda: step(i + 1))
            else:
                self._anim = None
        step(1)

    def set_marker(self, lng, lat):
        self.marker = (float(lng), float(lat)) if lng is not None else None
        self.redraw()

    def set_rects(self, rects):
        self.rects = [r for r in (rects or []) if r]
        self.redraw()

    def set_markers(self, markers):
        self.markers = list(markers or [])
        self.redraw()

    # ------------------------------------------------ 交互
    def _on_press(self, e):
        self._drag = (e.x, e.y)
        self._moved = False
        self.configure(cursor='fleur')

    def _on_drag(self, e):
        if not self._drag:
            return
        dx = e.x - self._drag[0]
        dy = e.y - self._drag[1]
        if abs(dx) + abs(dy) > 2:
            self._moved = True
        self._drag = (e.x, e.y)
        cx, cy = lnglat_to_pixel(self.center[0], self.center[1], self.zoom)
        lng, lat = pixel_to_lnglat(cx - dx, cy - dy, self.zoom)
        self.center = (lng, max(-85.0, min(85.0, lat)))
        self.redraw(fast=True)

    def _on_release(self, e):
        self.configure(cursor='crosshair')
        was_drag = self._moved
        self._drag = None
        if not was_drag and self.on_pick:
            lng, lat = self.from_screen(e.x, e.y)
            self.on_pick(lng, lat)

    def _on_wheel(self, e):
        self._zoom_at(e.x, e.y, +1 if e.delta > 0 else -1)

    def _zoom_at(self, sx, sy, delta):
        old_lng, old_lat = self.from_screen(sx, sy)
        z = max(3, min(18, self.zoom + delta))
        if z == self.zoom:
            return
        self.zoom = z
        # 保持鼠标下的位置不变
        px, py = lnglat_to_pixel(old_lng, old_lat, z)
        w, h = self.winfo_width(), self.winfo_height()
        cx = px - sx + w / 2.0
        cy = py - sy + h / 2.0
        lng, lat = pixel_to_lnglat(cx, cy, z)
        self.center = (lng, lat)
        self.redraw()

    # ------------------------------------------------ 瓦片
    def _tile_key(self, z, x, y):
        return (z, x, y)

    def _ensure_tile(self, z, x, y):
        key = (z, x, y)
        if key in self._tiles or key in self._pending:
            return
        self._pending.add(key)
        self._queue.put(key)

    def _tile_worker(self):
        while True:
            key = self._queue.get()
            z, x, y = key
            data = None
            for attempt in range(2):
                srv = SRVS[abs(hash((z, x, y, attempt))) % len(SRVS)]
                url = TILE_URL.format(srv=srv, x=x, y=y, z=z)
                try:
                    if self._session is not None:
                        r = self._session.get(url, timeout=8,
                                              headers={'User-Agent': 'Mozilla/5.0'})
                        if r.status_code == 200:
                            data = r.content
                    else:
                        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
                        data = urllib.request.urlopen(req, timeout=8).read()
                    if data:
                        break
                except Exception:
                    data = None
            if data:
                try:
                    self._result_queue.put((key, data))
                except Exception:
                    pass

    def _drain(self):
        try:
            while True:
                key, data = self._result_queue.get_nowait()
                self._pending.discard(key)
                try:
                    img = Image.open(io.BytesIO(data)).convert('RGBA')
                    photo = ImageTk.PhotoImage(img)
                except Exception:
                    continue
                self._tiles[key] = photo
                self._cache_order.append(key)
                if len(self._cache_order) > 500:
                    old = self._cache_order.pop(0)
                    self._tiles.pop(old, None)
                if key[0] == self.zoom:
                    self._suppress_tile_redraw = True
                    self._draw_tiles_only()
                    self._suppress_tile_redraw = False
        except queue.Empty:
            pass
        try:
            self.after(60, self._drain)
        except Exception:
            pass

    def _visible_tile_range(self):
        w, h = max(1, self.winfo_width()), max(1, self.winfo_height())
        n = 2 ** self.zoom
        cx, cy = lnglat_to_pixel(self.center[0], self.center[1], self.zoom)
        x0 = int(math.floor((cx - w / 2.0) / TILE))
        x1 = int(math.floor((cx + w / 2.0) / TILE))
        y0 = int(math.floor((cy - h / 2.0) / TILE))
        y1 = int(math.floor((cy + h / 2.0) / TILE))
        return max(0, x0), min(n - 1, x1), max(0, y0), min(n - 1, y1)

    def _tile_xy_screen(self, tx, ty):
        cx, cy = lnglat_to_pixel(self.center[0], self.center[1], self.zoom)
        w, h = self.winfo_width(), self.winfo_height()
        return tx * TILE - cx + w / 2.0, ty * TILE - cy + h / 2.0

    def _draw_tiles_only(self):
        for item in self.find_withtag('tile'):
            self.delete(item)
        x0, x1, y0, y1 = self._visible_tile_range()
        for tx in range(x0, x1 + 1):
            for ty in range(y0, y1 + 1):
                key = (self.zoom, tx, ty)
                photo = self._tiles.get(key)
                if photo is None:
                    self._ensure_tile(self.zoom, tx, ty)
                    continue
                sx, sy = self._tile_xy_screen(tx, ty)
                self.create_image(sx, sy, image=photo, anchor='nw', tags='tile')
        self.tag_lower('tile')

    # ------------------------------------------------ 绘制
    def redraw(self, fast=False):
        if self.winfo_width() < 10:
            return
        # 重画：瓦片在底层，覆盖物在上层
        # 先删覆盖物，再重画瓦片，避免全部清空闪烁
        self.delete('overlay')
        self._draw_tiles_only()
        # 绘制考场矩形
        for r in self.rects:
            x1, y1 = self.to_screen(r['min_lng'], r['max_lat'])
            x2, y2 = self.to_screen(r['max_lng'], r['min_lat'])
            color = r.get('color', '#005FB8')
            self.create_rectangle(x1, y1, x2, y2, outline=color, width=2,
                                  fill='', dash=() if not r.get('dash') else (5, 3),
                                  tags='overlay')
            if r.get('label'):
                # 标签放在矩形上边中间
                lx, ly = (x1 + x2) / 2.0, y1 - 10
                tid = self.create_text(lx, ly, text=r['label'], fill='#FFFFFF',
                                       font=('Microsoft YaHei UI', 9, 'bold'),
                                       tags='overlay')
                bb = self.bbox(tid)
                if bb:
                    self.create_rectangle(bb[0] - 6, bb[1] - 3, bb[2] + 6, bb[3] + 3,
                                          fill=color, outline='', tags='overlay')
                    self.tag_raise(tid)
        # 预设标记
        for m in self.markers:
            sx, sy = self.to_screen(m['lng'], m['lat'])
            color = m.get('color', '#5C5C5C')
            self.create_oval(sx - 5, sy - 5, sx + 5, sy + 5, fill=color, outline='#FFFFFF',
                             width=1.5, tags='overlay')
            if m.get('label'):
                tid = self.create_text(sx + 8, sy + 1, text=m['label'], anchor='w',
                                       fill='#1A1A1A', font=('Microsoft YaHei UI', 9),
                                       tags='overlay')
                bb = self.bbox(tid)
                if bb:
                    bg = self.create_rectangle(bb[0] - 3, bb[1] - 1, bb[2] + 3, bb[3] + 1,
                                               fill='#FFFFFF', outline='', tags='overlay')
                    self.tag_raise(tid)
        # 当前选点
        if self.marker:
            sx, sy = self.to_screen(self.marker[0], self.marker[1])
            # 水滴 pin
            self.create_oval(sx - 11, sy - 26, sx + 11, sy - 4, fill='#005FB8',
                             outline='#FFFFFF', width=2, tags='overlay')
            self.create_oval(sx - 4, sy - 19, sx + 4, sy - 11, fill='#FFFFFF',
                             outline='', tags='overlay')
            self.create_polygon(sx - 8, sy - 10, sx + 8, sy - 10, sx, sy + 4,
                                fill='#005FB8', outline='', tags='overlay')
            self.create_oval(sx - 3, sy - 3, sx + 3, sy + 3, fill='#005FB8',
                             outline='#FFFFFF', width=1, tags='overlay')

    def info_text(self):
        x0, x1, y0, y1 = self._visible_tile_range()
        return f'z{self.zoom}  tiles {x1 - x0 + 1}x{y1 - y0 + 1}'
