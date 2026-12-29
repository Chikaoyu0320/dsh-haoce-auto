# -*- coding: utf-8 -*-
"""好策考试控制台 · 原生桌面版 v2.0（tkinter + Sun Valley Fluent 主题）。

主题来源：rdbende/Sun-Valley-ttk-theme（MIT），随软件放在 gui/vendor/sv_ttk，
免安装。纯 ttk 主题，零第三方运行时依赖。

视觉方向（学自 frontend-design / taste-skill）：
  - 浅色 Fluent 主题：纸白底 #FAFAFA + 单一强调色 #005FB8（Windows 11 蓝）
  - 留给内容呼吸的空间，卡片用 sv_ttk 自带 Card.TFrame（柔和圆角阴影感）
  - 步骤选择器（StepRail）保留但改成 Fluent 风格：选中=实心圆 + 对勾，
    未选=空心圆，不依赖系统 checkbox 的 ×/✓ 字形
  - 字体：Segoe UI Variable Text（清晰原生），日志用 Cascadia Mono

功能不变。考试逻辑走 ../python/exam_runner.py。
更新：改本文件后重开软件生效。
"""

import ctypes
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox, scrolledtext
import tkinter.font as tkfont

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
PY_DIR = os.path.join(PLUGIN, 'python')
RUNNER = os.path.join(PY_DIR, 'exam_runner.py')
ACCOUNTS_FILE = os.path.join(HERE, 'accounts.json')
PREFS_FILE = os.path.join(HERE, 'room_prefs.json')   # 每个账号选的考场（重启保留）
ACCT_LOC_FILE = os.path.join(HERE, 'acct_loc.json')   # 每个账号自己的定位选点（优先于 room_loc）
AUTO_GUARD_FILE = os.path.join(HERE, 'autostart_guard.json')   # 启动后自动开启守护的账号列表
GUARD_DONE_FILE = os.path.join(HERE, 'guard_done.json')   # 本次守护完成记录（phone→完成时间/题数）


def load_prefs():
    """读 room_prefs.json：{'acct_room': {phone: roomId}, 'room_loc': {roomId: {...}},
    'face_verify': {phone: bool}, 'face_image': {phone: path}}"""
    if not os.path.exists(PREFS_FILE):
        return {}
    try:
        with open(PREFS_FILE, encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def save_prefs(prefs):
    try:
        with open(PREFS_FILE, 'w', encoding='utf-8') as f:
            json.dump(prefs, f, ensure_ascii=False, indent=1)
    except Exception:
        pass

# 让 vendor/sv_ttk 可导入
sys.path.insert(0, os.path.join(HERE, 'vendor'))
try:
    import sv_ttk
    HAS_SV = True
except Exception:
    HAS_SV = False

# ---------------------------------------------------------------- 主题常量（sv_ttk light 配色）
BG       = '#FAFAFA'
PANEL    = '#FFFFFF'
PANEL2   = '#F3F3F3'
BORDER   = '#E5E5E5'
LINE     = '#D9D9D9'
TEXT     = '#1A1A1A'
TEXT2    = '#5C5C5C'
TEXT3    = '#8A8A8A'
ACCENT   = '#005FB8'    # Windows 11 强调蓝
ACC_HOVER= '#1D7AD4'
ACC_SOFT = '#E6F0FA'    # 强调色浅底
ACC_TEX  = '#004C94'
GREEN    = '#0F7B0F'
RED      = '#C42B1C'
AMBER    = '#9D5D00'
PURPLE   = '#5B2DA3'

sys.path.insert(0, PY_DIR)
try:
    import geo as geo_mod
except Exception:
    geo_mod = None
try:
    from map_widget import MapView
except Exception:
    MapView = None

F_UI     = 'Microsoft YaHei UI'
F_UI_H   = 'Microsoft YaHei UI'
F_MONO   = 'Consolas'


def find_python():
    cand = os.path.join(os.path.expanduser('~'), '.dsh', 'dsh-runtimes',
                        'dsh-next-primary-runtime', 'dependencies', 'python', 'python.exe')
    return cand if os.path.exists(cand) else sys.executable


def load_accounts():
    if not os.path.exists(ACCOUNTS_FILE):
        return []
    try:
        with open(ACCOUNTS_FILE, encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return []


def save_accounts(acc):
    with open(ACCOUNTS_FILE, 'w', encoding='utf-8') as f:
        json.dump(acc, f, ensure_ascii=False, indent=1)


# 正在跑的 runner 子进程：软件关闭时要把它们一并杀掉，不能留着孤儿进程继续跑
_CHILD_LOCK = threading.Lock()
_CHILDREN = set()


def kill_all_children():
    """关闭软件时调用：杀掉所有还在跑的 runner 子进程。"""
    with _CHILD_LOCK:
        procs = list(_CHILDREN)
        _CHILDREN.clear()
    for p in procs:
        try:
            if p.poll() is None:
                p.kill()
        except Exception:
            pass


def run_runner(payload, timeout=300):
    env = dict(os.environ)
    env.update(PYTHONUTF8='1', PYTHONIOENCODING='utf-8')
    for k in ('http_proxy', 'https_proxy', 'HTTP_PROXY', 'HTTPS_PROXY', 'ALL_PROXY', 'all_proxy'):
        env.pop(k, None)
    # 后台调用不弹控制台窗口：pythonw 启动时子进程默认会闪一下黑框
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    si = subprocess.STARTUPINFO()
    si.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    si.wShowWindow = 0  # SW_HIDE
    p = subprocess.Popen(
        [find_python(), RUNNER, '--stdin-json'],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        cwd=PY_DIR, env=env,
        creationflags=flags, startupinfo=si,
    )
    with _CHILD_LOCK:
        _CHILDREN.add(p)
    try:
        try:
            out_b, err_b = p.communicate(
                input=json.dumps(payload, ensure_ascii=False).encode('utf-8'), timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            try:
                out_b, err_b = p.communicate(timeout=5)
            except Exception:
                out_b, err_b = b'', b''
            return {'ok': False, 'error': f'runner 超时（{timeout} 秒）'}
    finally:
        with _CHILD_LOCK:
            _CHILDREN.discard(p)
    out = (out_b or b'').decode('utf-8', 'replace')
    marker = out.rfind('@@EXAM_RESULT@@')
    body = out[marker + len('@@EXAM_RESULT@@'):] if marker >= 0 else out
    for line in reversed([x for x in body.splitlines() if x.strip()]):
        line = line.strip()
        if line.startswith('{'):
            try:
                return json.loads(line)
            except Exception:
                continue
    return {'ok': False, 'error': 'runner 无有效输出',
            'stderr': (err_b or b'').decode('utf-8', 'replace')[-400:]}


STEP_DEF = [
    ('list',     '列考场',         True),
    ('check',    '考前自检',       True),
    ('promise',  '签诚信承诺',     True),
    ('location', '上报定位',       True),
    ('face',     '人脸上报',       True),
    ('start',    '开考',           True),
    ('answer',   '按题库答题',     True),
    ('status',   '查询进度',       False),
    ('submit',   '交卷',           False),
]


# ================================================================ 步骤选择器（Fluent 风格）
class StepToggle(tk.Canvas):
    """单个可选步骤：圆角胶囊，选中 = 强调蓝实心 + 白色圆形对勾，未选 = 白底描边圆点。"""

    def __init__(self, parent, text, var, on_change=None):
        super().__init__(parent, bg=PANEL, highlightthickness=0, height=34,
                         cursor='hand2')
        self.var, self.on_change, self.hover = var, on_change, False
        self.text = text
        self.bind('<Button-1>', self.toggle)
        self.bind('<Enter>', lambda e: self._hover(True))
        self.bind('<Leave>', lambda e: self._hover(False))
        self.bind('<Configure>', lambda e: self.draw())
        self._last_w = 0

    def _hover(self, v):
        self.hover = v
        self.draw()

    def toggle(self, e):
        self.var.set(not self.var.get())
        self.draw()
        if self.on_change:
            self.on_change()

    def _rr(self, x1, y1, x2, y2, r, **kw):
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
               x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
               x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return self.create_polygon(pts, smooth=True, **kw)

    def draw(self):
        w = self.winfo_width()
        if w < 20:
            return
        self.delete('all')
        h = 34
        on = self.var.get()
        if on:
            fill = ACC_HOVER if self.hover else ACCENT
            outline = ''
            fg = '#FFFFFF'
        else:
            fill = ACC_SOFT if self.hover else '#FFFFFF'
            outline = ACCENT if self.hover else LINE
            fg = TEXT
        self._rr(0, 0, w, h, 8, fill=fill, outline=outline, width=1 if outline else 0)
        cy = h / 2
        cx = 19
        if on:
            self.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, fill='#FFFFFF', outline='')
            self.create_line(cx - 3.6, cy + 0.2, cx - 1.0, cy + 3.0, cx + 3.8, cy - 2.8,
                             fill=ACCENT, width=2, capstyle='round', joinstyle='round')
        else:
            self.create_oval(cx - 8, cy - 8, cx + 8, cy + 8, fill='#FFFFFF',
                             outline=outline or LINE, width=1.5)
        self.create_text(36, cy, text=self.text, anchor='w', fill=fg,
                         font=(F_UI, 10))



# ================================================================ 定位选点对话框
class LocationDialog(tk.Toplevel):
    """地图选点：拖拽/滚轮缩放，点击落点；显示考场定位矩形、预设点；可手填 GCJ-02 经纬度。"""

    def __init__(self, app, room_id, on_confirm, phone=None):
        super().__init__(app.root)
        self.app = app
        self.room_id = room_id
        self.on_confirm = on_confirm
        self.phone = phone
        self.title('选择定位点 · 地图选点' + (f'（{phone}）' if phone else ''))
        self.geometry('980x720')
        self.minsize(860, 640)
        self.transient(app.root)
        self.configure(bg=BG)
        self.grab_set()

        self.room = {}
        self.rect = None
        self.lat = tk.StringVar()
        self.lng = tk.StringVar()
        self.status_var = tk.StringVar(value='')

        # ── 顶栏 ──
        top = ttk.Frame(self, padding=(14, 12, 14, 6)); top.pack(fill='x')
        ttk.Label(top, text='预设点', style='Sub.TLabel').pack(side='left')
        self.preset_var = tk.StringVar()
        names = list(geo_mod.PRESETS.keys()) if geo_mod else []
        self.preset_combo = ttk.Combobox(top, textvariable=self.preset_var,
                                         values=names, state='readonly', width=20,
                                         font=(F_UI, 10))
        self.preset_combo.pack(side='left', padx=(6, 10))
        self.preset_combo.bind('<<ComboboxSelected>>', self._on_preset)
        self.zoom_label = ttk.Label(top, text='', style='Sub.TLabel')
        self.zoom_label.pack(side='left', padx=(4, 0))
        ttk.Button(top, text='+', width=3, command=lambda: self._zoom(1)).pack(side='right')
        ttk.Button(top, text='−', width=3, command=lambda: self._zoom(-1)).pack(side='right', padx=4)
        ttk.Button(top, text='回到考场', command=self._center_exam).pack(side='right', padx=10)

        # ── 地图 ──
        holder = tk.Frame(self, bg=BORDER, highlightbackground=BORDER, highlightthickness=1)
        holder.pack(fill='both', expand=True, padx=14, pady=(4, 8))
        if MapView is None:
            ttk.Label(holder, text='地图组件加载失败（map_widget.py）', style='Sub.TLabel').pack(pady=40)
            self.map = None
        else:
            init_center = (116.397477, 39.908692)  # 示例中心；拉取到考场后会自动跳到矩形中心
            self.map = MapView(holder, center=init_center, zoom=16, height=420,
                               on_pick=self._on_map_pick)
            self.map.pack(fill='both', expand=True)

        # ── 底部：经纬度 + 状态 + 按钮 ──
        bottom = ttk.Frame(self, padding=(14, 4, 14, 14)); bottom.pack(fill='x')
        row = ttk.Frame(bottom); row.pack(fill='x')
        ttk.Label(row, text='纬度 lat（GCJ-02）', style='Sub.TLabel').grid(row=0, column=0, sticky='w')
        ttk.Label(row, text='经度 lng（GCJ-02）', style='Sub.TLabel').grid(row=0, column=1, sticky='w', padx=(10, 0))
        self.lat_entry = ttk.Entry(row, textvariable=self.lat, width=18, font=(F_MONO, 10))
        self.lat_entry.grid(row=1, column=0, sticky='w', pady=(2, 0))
        self.lng_entry = ttk.Entry(row, textvariable=self.lng, width=18, font=(F_MONO, 10))
        self.lng_entry.grid(row=1, column=1, sticky='w', padx=(10, 0), pady=(2, 0))
        self.lat_entry.bind('<Return>', lambda e: self._apply_entries())
        self.lng_entry.bind('<Return>', lambda e: self._apply_entries())
        self.lat_entry.bind('<FocusOut>', lambda e: self._apply_entries())
        self.lng_entry.bind('<FocusOut>', lambda e: self._apply_entries())
        ttk.Button(row, text='应用坐标', command=self._apply_entries).grid(row=1, column=2, padx=(10, 0), sticky='w')

        ttk.Label(row, text='WGS-84 等效', style='Sub.TLabel').grid(row=1, column=3, padx=(16, 0), sticky='w')
        self.wgs_label = ttk.Label(row, text='—', font=(F_MONO, 10))
        self.wgs_label.grid(row=1, column=4, sticky='w', padx=(6, 0))

        self.status_label = tk.Label(bottom, textvariable=self.status_var, anchor='w',
                                     font=(F_UI, 10), bg=BG, fg=TEXT2)
        self.status_label.pack(fill='x', pady=(8, 0))

        btn_row = ttk.Frame(bottom); btn_row.pack(fill='x', pady=(10, 0))
        ttk.Button(btn_row, text='使用这个位置', style='Accent.TButton',
                   command=self._confirm).pack(side='right')
        ttk.Button(btn_row, text='取消', command=self.destroy).pack(side='right', padx=(0, 8))
        ttk.Label(btn_row, text='地图点击落点 · 拖动平移 · 滚轮缩放（瓦片坐标为 GCJ-02，与 App 上报口径一致）',
                  style='Sub.TLabel').pack(side='left')

        # 异步拉考场范围
        self.after(100, self._load_room)

    # ---------------- 数据
    def _load_room(self):
        # 每次打开地图都拉一次该考场的最新配置（范围可能变）
        # 用本弹窗自己的 phone/roomId（可能不是「查看账号」）
        p = None
        if self.phone:
            for a in getattr(self.app, 'accounts', []) or []:
                if a.get('phone') == self.phone:
                    p = {'phone': a['phone'], 'password': a.get('password', '')}
                    break
        if not p:
            p = self.app.base_payload()
        if not p:
            return
        rid = str(self.room_id or '')
        if rid:
            p['roomId'] = rid
        # tkinter 不是线程安全的：worker 里不直接 after()（跨线程 after 往往不触发），
        # 结果丢进 self._room_queue，由主线程 _pump_room 取。
        dlg_self = self
        self._room_queue = getattr(self, '_room_queue', None) or queue.Queue()
        q = self._room_queue
        if not getattr(self, '_room_pump_on', False):
            self._room_pump_on = True
            def pump():
                try:
                    while True:
                        r = q.get_nowait()
                        if r is None:
                            self._room_pump_on = False
                            return
                        self._room_loaded(r)
                except queue.Empty:
                    pass
                except Exception:
                    pass
                if getattr(self, '_room_pump_on', False):
                    try:
                        self.after(120, pump)
                    except Exception:
                        pass
            self.after(120, pump)
        def worker():
            try:
                r = run_runner({**p, 'action': 'select'}, timeout=90)
            except Exception as e:
                r = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            q.put(r)
        threading.Thread(target=worker, daemon=True).start()

    def _room_loaded(self, r):
        try:
            if not self.winfo_exists():
                return
        except Exception:
            return
        if not r or not r.get('ok'):
            err = (r or {}).get('error') or '未知错误'
            self.status_var.set('拉取考场定位范围失败：' + str(err))
            self.status_label.config(fg=RED)
            return
        self.room = r
        room_name = r.get('roomName') or ''
        ls = r.get('locationStr') or ''
        self.rect = geo_mod.parse_location_str(ls) if (geo_mod and ls) else None
        self.enabled = str(r.get('location')) == '1'
        # 同步回主界面缓存，保证主界面显示的范围与此处一致
        rid = str(r.get('roomId') or self.room_id or '')
        if rid and hasattr(self.app, 'room_location'):
            self.app.room_location[rid] = {
                'roomId': rid, 'roomName': room_name, 'location': self.enabled,
                'locationStr': ls, 'locationDistance': r.get('locationDistance'),
                'rect': self.rect}
            try:
                self.app._show_room_range(self.app.room_location[rid])
            except Exception:
                pass
        self.title('选择定位点 · ' + (room_name or '考场')
                   + ('（本场启用定位校验）' if self.enabled else '（本场未启用定位校验）'))
        if self.map is not None:
            self.map.set_rects([{**self.rect, 'color': ACCENT,
                                 'label': '本场定位范围'} ] if self.rect else [])
            ms = []
            if geo_mod:
                for name, pr in geo_mod.PRESETS.items():
                    ms.append({'lng': pr['gcj'][0], 'lat': pr['gcj'][1],
                               'label': name, 'color': AMBER})
            self.map.set_markers(ms)
        # 初始中心：矩形中心
        if self.rect and self.map is not None:
            cx = (self.rect['min_lng'] + self.rect['max_lng']) / 2
            cy = (self.rect['min_lat'] + self.rect['max_lat']) / 2
            self.map.set_center(cx, cy, zoom=16)
        # 初始选点：若已选过且在当前范围内 → 用它；否则用预设
        cur = None
        if self.phone and hasattr(self.app, 'acct_loc'):
            cur = (self.app.acct_loc or {}).get(str(self.phone))
        if not cur and hasattr(self.app, 'room_loc'):
            cur = self.app.room_loc.get(str(self.room_id or rid or ''))
        if cur:
            self._set_point(cur['lng'], cur['lat'], from_entry=False)
            if cur.get('preset'):
                self.preset_var.set(cur['preset'])
        elif geo_mod:
            pr = next(iter(geo_mod.PRESETS.values()))
            self.preset_var.set(next(iter(geo_mod.PRESETS.keys())))
            self._set_point(pr['gcj'][0], pr['gcj'][1], from_entry=False)
        if self.map is not None:
            self.map.after(80, self.map.redraw)
        self._refresh_status()

    # ---------------- 交互
    def _zoom(self, d):
        if self.map is not None:
            self.map._zoom_at(self.map.winfo_width() // 2, self.map.winfo_height() // 2, d)
            self._refresh_status()

    def _center_exam(self):
        if self.map is None or not self.rect:
            return
        cx = (self.rect['min_lng'] + self.rect['max_lng']) / 2
        cy = (self.rect['min_lat'] + self.rect['max_lat']) / 2
        self.map.set_center(cx, cy, zoom=16)
        self._refresh_status()

    def _on_preset(self, e=None):
        name = self.preset_var.get()
        if geo_mod and name in geo_mod.PRESETS:
            pr = geo_mod.PRESETS[name]
            self._set_point(pr['gcj'][0], pr['gcj'][1], from_entry=False)
            if self.map is not None:
                self.map.set_center(pr['gcj'][0], pr['gcj'][1], animate=True)

    def _on_map_pick(self, lng, lat):
        self.preset_var.set('')
        self._set_point(lng, lat, from_entry=False)

    def _set_point(self, lng, lat, from_entry=False):
        self.lat.set(f'{lat:.6f}')
        self.lng.set(f'{lng:.6f}')
        if self.map is not None:
            if not from_entry:
                self.map.set_marker(lng, lat)
            else:
                self.map.set_marker(lng, lat)
        self._refresh_status()

    def _apply_entries(self):
        try:
            lat = float(self.lat.get())
            lng = float(self.lng.get())
        except Exception:
            self.status_var.set('经纬度格式不正确，请输入小数（例如 39.908692）')
            self.status_label.config(fg=RED)
            return
        if not (-90 <= lat <= 90 and -180 <= lng <= 180):
            self.status_var.set('经纬度超出范围')
            self.status_label.config(fg=RED)
            return
        self._set_point(lng, lat, from_entry=True)
        if self.map is not None:
            self.map.set_center(lng, lat, animate=True)

    def _refresh_status(self):
        if self.map is not None:
            self.zoom_label.config(text=f'缩放 z{self.map.zoom}')
        try:
            lat = float(self.lat.get()); lng = float(self.lng.get())
        except Exception:
            return
        if geo_mod:
            wlng, wlat = geo_mod.gcj02_to_wgs84(lng, lat)
            self.wgs_label.config(text=f'{wlat:.6f}, {wlng:.6f}')
            enabled = getattr(self, 'enabled', True)
            if self.rect:
                chk = geo_mod.check_rect(self.rect, lng, lat)
                r = self.rect
                w_m = geo_mod.haversine(r['min_lng'], r['min_lat'], r['max_lng'], r['min_lat'])
                h_m = geo_mod.haversine(r['min_lng'], r['min_lat'], r['min_lng'], r['max_lat'])
                size = f'（矩形 {w_m:.0f}×{h_m:.0f} m）'
                if chk.get('inside'):
                    self.status_var.set('✓ 在考场定位范围内' + size + ('　· 本场未启用定位校验' if not enabled else ''))
                    self.status_label.config(fg=GREEN)
                else:
                    self.status_var.set('✗ 不在考场定位范围内' + size + '：' + chk.get('reason', ''))
                    self.status_label.config(fg=RED)
            else:
                self.status_var.set('该考场未配置定位范围（locationStr 为空）')
                self.status_label.config(fg=TEXT2)

    def _confirm(self):
        try:
            lat = float(self.lat.get()); lng = float(self.lng.get())
        except Exception:
            messagebox.showwarning('格式错误', '经纬度格式不正确', parent=self)
            return
        force = False
        if geo_mod and self.rect:
            chk = geo_mod.check_rect(self.rect, lng, lat)
            if not chk.get('inside'):
                if not messagebox.askyesno(
                        '落点在范围外',
                        f'{chk.get("reason")}\n\n上报时服务端可能返回 20016 定位异常。仍要使用这个位置吗？',
                        parent=self):
                    return
                force = True
        self.on_confirm({'lat': lat, 'lng': lng, 'inputCoord': 'gcj',
                         'preset': self.preset_var.get() or '', 'force': force,
                         'phone': self.phone})
        self.destroy()

# ================================================================ 给每个账号选考场
class AccountExamPicker(tk.Toplevel):
    """对话框：每个账号一行，下拉选择它自己的考场（从该账号的考场列表里选）。

    点「保存」后写入 app.acct_room[phone]，并刷新主界面映射表与当前显示的考场。
    """

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title('选择各账号的考场')
        self.geometry('760x420')
        self.minsize(680, 360)
        self.transient(app.root)
        self.configure(bg=BG)
        self.vars = {}   # phone -> StringVar（显示的考场字符串）
        self.combos = {}

        top = ttk.Frame(self, padding=(16, 14, 16, 6)); top.pack(fill='x')
        ttk.Label(top, text='每个账号各自选一场考试（多账号批量时各用各的考场）',
                  style='CardTitle.TLabel').pack(anchor='w')
        ttk.Label(top, text='只列出该账号已加载的考场；没加载的账号请先回主界面点「刷新考场」',
                  style='Sub.TLabel').pack(anchor='w', pady=(4, 0))

        body = ttk.Frame(self, padding=(16, 8, 16, 8)); body.pack(fill='both', expand=True)
        self.rows_frame = ttk.Frame(body); self.rows_frame.pack(fill='both', expand=True)
        self._build_rows()

        bottom = ttk.Frame(self, padding=(16, 6, 16, 14)); bottom.pack(fill='x')
        ttk.Button(bottom, text='确定', style='Accent.TButton',
                   command=self._save).pack(side='right')
        ttk.Button(bottom, text='取消', command=self.destroy).pack(side='right', padx=(0, 8))

    def _build_rows(self):
        for w in self.rows_frame.winfo_children():
            w.destroy()
        self.vars = {}; self.combos = {}
        for a in self.app.accounts:
            ph = a['phone']
            row = ttk.Frame(self.rows_frame, style='Card.TFrame'); row.pack(fill='x', pady=4)
            ttk.Label(row, text=f"{a.get('name') or ph}", style='Sub.TLabel', width=14).pack(side='left')
            ttk.Label(row, text=ph, style='Sub.TLabel', width=14).pack(side='left')
            exams = self.app.acct_exams.get(ph) or []
            if not exams:
                ttk.Label(row, text='（未加载考场，先回主界面刷新考场）', style='Sub.TLabel').pack(side='left')
                continue
            # 显示：考场名 [状态]（roomId）
            labels = []
            id_by_label = {}
            for e in exams:
                lab = f"{e.get('name') or '?'}  [{e.get('statusStr') or ''}]"
                if lab in id_by_label:
                    lab = f"{lab}  #{e.get('roomId')}"
                labels.append(lab); id_by_label[lab] = str(e.get('roomId'))
            v = tk.StringVar()
            # 当前该账号记录/默认选中的考场
            cur_rid = self.app._auto_room_for(ph)
            cur_lab = ''
            for lab, rid in id_by_label.items():
                if rid == str(cur_rid):
                    cur_lab = lab; break
            v.set(cur_lab or labels[0])
            cb = ttk.Combobox(row, textvariable=v, values=labels, state='readonly', width=52)
            cb.pack(side='left', padx=(8, 0), fill='x', expand=True)
            self.vars[ph] = v
            self.combos[ph] = id_by_label

    def _save(self):
        changed = 0
        for ph, v in self.vars.items():
            lab = v.get()
            rid = (self.combos.get(ph) or {}).get(lab)
            if rid:
                if self.app.acct_room.get(ph) != rid:
                    changed += 1
                self.app.acct_room[ph] = str(rid)
        self.app.save_prefs_state()
        if changed:
            self.app.log(f'已为 {changed} 个账号更新考场选择', 'ok')
        self.app._update_exam_map_label()
        # 刷新主界面显示当前查看账号的考场（选中行跟着 acct_room 走）
        self.app.on_view_acct()
        self.destroy()


# ================================================================ 应用
class AcctLocPicker(tk.Toplevel):
    """对话框：每个账号一行——预设下拉 + 「地图选点…」按钮（各自用地图取点，互不影响）。"""

    def __init__(self, app):
        super().__init__(app.root)
        self.app = app
        self.title('按账号选定位')
        self.transient(app.root)
        self.configure(bg=PANEL)
        self.resizable(False, False)
        names = list(geo_mod.PRESETS.keys()) if geo_mod else []
        self.vars = {}
        self.coord_labels = {}

        ttk.Label(self, text='每个账号各自的上报定位点（写入 acct_loc.json，优先于考场默认；' +
                            '下拉选预设，或点「地图选点…」给该账号单独取点）：',
                  style='Sub.TLabel').pack(anchor='w', padx=18, pady=(14, 8))
        wrap = ttk.Frame(self, padding=(18, 0, 18, 0)); wrap.pack(fill='x')
        for i, a in enumerate(app.accounts):
            ph = a['phone']
            ttk.Label(wrap, text=f"{a.get('name') or ph}", width=8, anchor='w',
                      font=(F_UI, 10, 'bold')).grid(row=i, column=0, sticky='w', pady=3)
            ttk.Label(wrap, text=ph, width=13, anchor='w', style='Sub.TLabel').grid(
                row=i, column=1, sticky='w', pady=3, padx=(0, 6))
            cur = (getattr(app, 'acct_loc', {}) or {}).get(ph) or {}
            v = tk.StringVar(value=cur.get('preset') or (next(iter(geo_mod.PRESETS.keys())) if geo_mod and geo_mod.PRESETS else ''))
            cb = ttk.Combobox(wrap, textvariable=v, values=names, state='readonly', width=18)
            cb.grid(row=i, column=2, sticky='w', pady=3)
            v.trace_add('write', lambda *_a, ph=ph: self._preset_changed(ph))
            self.vars[ph] = v
            ttk.Button(wrap, text='地图选点…', command=lambda ph=ph: self._map_pick(ph)).grid(
                row=i, column=3, sticky='w', padx=(6, 6), pady=2)
            loc = tk.Label(wrap, text=self._coord_text(ph), font=(F_MONO, 9), fg=TEXT2, bg=PANEL,
                           width=24, anchor='w')
            loc.grid(row=i, column=4, sticky='w', pady=3)
            self.coord_labels[ph] = loc

        btns = ttk.Frame(self, padding=(18, 14, 18, 16)); btns.pack(fill='x')
        ttk.Button(btns, text='保存', style='Accent.TButton', command=self._save).pack(side='right')
        ttk.Button(btns, text='取消', command=self.destroy).pack(side='right', padx=(0, 8))
        self.update_idletasks()

    def _coord_text(self, ph):
        cur = (getattr(self.app, 'acct_loc', {}) or {}).get(ph) or {}
        if cur.get('lat') is None:
            return '（未设置）'
        return f"{cur.get('lat'):.6f}, {cur.get('lng'):.6f}" + (' 强制' if cur.get('force') else '')

    def _preset_changed(self, ph):
        # 选预设：立刻写 acct_loc（与地图结果一致），刷新坐标显示
        if ph in getattr(self, '_suppress_preset', set()):
            return
        name = self.vars[ph].get()
        pr = geo_mod.PRESETS.get(name) if geo_mod else None
        if not pr:
            return
        acct_loc = getattr(self.app, 'acct_loc', {}) or {}
        old = acct_loc.get(ph) or {}
        acct_loc[ph] = {'lat': pr['gcj'][1], 'lng': pr['gcj'][0], 'inputCoord': 'gcj',
                        'preset': name, 'force': bool(old.get('force', False))}
        self.app.acct_loc = acct_loc
        self._write_acct_loc()
        if ph in self.coord_labels:
            self.coord_labels[ph].config(text=self._coord_text(ph))

    def _write_acct_loc(self):
        try:
            json.dump(self.app.acct_loc, open(ACCT_LOC_FILE, 'w', encoding='utf-8'),
                      ensure_ascii=False, indent=1)
        except Exception as e:
            self.app.log(f'写入 acct_loc.json 失败：{e}', 'warn')

    def _map_pick(self, ph):
        """给单个账号打开地图取点：LocationDialog(phone=ph)，确认后写入该账号的 acct_loc。"""
        if geo_mod is None or MapView is None:
            messagebox.showerror('缺少组件', '地图组件未加载', parent=self)
            return
        p = {'phone': ph, 'password': '', 'roomId': ''}
        for a in self.app.accounts:
            if a['phone'] == ph:
                p['password'] = a.get('password', '')
                break
        rid = self.app.acct_room.get(ph) or (self.app.acct_room.get(self.app.view_acct_phone()) if self.app.view_acct_phone() else '') or self.app.selected_room_id() or ''
        if not rid:
            messagebox.showwarning('没有考场', f'{ph} 还没有选考场：先在主界面刷新考场后给该账号选一个。', parent=self)
            return

        def got(loc):
            acct_loc = getattr(self.app, 'acct_loc', {}) or {}
            acct_loc[ph] = {'lat': loc['lat'], 'lng': loc['lng'], 'inputCoord': 'gcj',
                            'preset': loc.get('preset') or '', 'force': bool(loc.get('force'))}
            self.app.acct_loc = acct_loc
            self._write_acct_loc()
            try:
                # set var without triggering _preset_changed (which would write preset coords back)
                self._suppress_preset = getattr(self, '_suppress_preset', set())
                self._suppress_preset.add(ph)
                self.vars[ph].set(loc.get('preset') or '')
            except Exception:
                pass
            finally:
                try: self._suppress_preset.discard(ph)
                except Exception: pass
            if ph in self.coord_labels:
                self.coord_labels[ph].config(text=self._coord_text(ph))
            self.app.log(f"地图选点：{self.app._acct_display(ph)} → {loc['lat']:.6f}, {loc['lng']:.6f}"
                         + ('（强制，范围外）' if loc.get('force') else ''), 'ok')
            self.lift(); self.focus_force()

        LocationDialog(self.app, rid, got, phone=ph)

    def _save(self):
        # 选择/地图取点都已实时写入 acct_loc.json；这里只确保落盘并刷新主界面，不重算坐标
        self._write_acct_loc()
        self.app.on_view_acct()
        self.app.log('按账号定位已保存（acct_loc.json）', 'ok')
        self.destroy()


class App:
    def __init__(self, root):
        self.root = root
        if HAS_SV:
            sv_ttk.set_theme('light')
        self.root.title('好策考试控制台')
        self.root.minsize(1120, 720)
        sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
        # 右栏内容较宽（流程开关 + 定位 + 人脸三行），窗口默认开宽一点；不超过屏幕
        w, h = min(1800, max(1200, sw - 100)), min(920, max(760, sh - 80))
        x, y = max(0, (sw - w) // 2), max(0, (sh - h) // 2 - 24)
        self.root.geometry(f'{w}x{h}+{x}+{y}')
        self.root.configure(bg=BG)
        self.q = queue.Queue()
        self.accounts = load_accounts()
        self.exams = []
        self.running = False
        self.room_location = {}   # 每个考场的定位配置 {roomId: {...}}，随选考场实时更新
        self.loc = None            # 当前显示里的选点（仅用于刷新 label）
        self.room_loc = {}         # 每个考场各自的选点 {roomId: {lat,lng,inputCoord,preset,force}}
        self.cur_loc = None        # 当前选中考场的选点（room_loc[roomId] 的引用）
        self.guard_on = False
        self.auto_start_var = tk.BooleanVar(value=True)   # 守护检测到到点自动开考
        self.auto_answer_var = tk.BooleanVar(value=True)  # 自动开考后自动答题（默认开）
        self._guard_done = {}      # phone -> True 已全部答完，停止对该账号的请求
        self._guard_stall = {}     # phone -> 连续无进展的轮数（答不动了就收手）
        self.guard_thread = None
        self.guard_stop_evt = threading.Event()
        self.recover_on = False          # 断线补跑：流程失败的账号放后台继续重试
        self.recover_thread = None
        self.recover_stop_evt = threading.Event()
        self._pending_recover = {}       # phone -> {'p': payload, 'steps': [...]}
        self.running_desc = ''
        self._range_seq = 0
        self.parallel_accts_var = tk.BooleanVar(value=True)   # 多账号是否同时跑（默认开）
        self.face_image = ''
        self.face_image_by_acct = {}     # phone -> 照片路径（该账号自己的）
        self.face_verify_by_acct = {}    # phone -> bool 是否服务器检测
        self._last_guard_cd = ''
        self.acct_exams = {}      # phone -> [exam dicts]
        prefs = load_prefs()
        self.acct_room = {str(k): str(v) for k, v in (prefs.get('acct_room') or {}).items()}
        self.room_loc = {}
        for rid, loc in (prefs.get('room_loc') or {}).items():
            if isinstance(loc, dict):
                self.room_loc[str(rid)] = loc
        self.face_verify_by_acct = {str(k): bool(v) for k, v in (prefs.get('face_verify') or {}).items()}
        self.face_image_by_acct = {str(k): str(v) for k, v in (prefs.get('face_image') or {}).items()
                                   if isinstance(v, str) and v}
        # 每个账号自己的定位选点（acct_loc.json）：有就用它，没有回退到 room_loc[roomId]
        self.acct_loc = {}
        try:
            if os.path.exists(ACCT_LOC_FILE):
                d = json.load(open(ACCT_LOC_FILE, encoding='utf-8'))
                if isinstance(d, dict):
                    self.acct_loc = {str(k): v for k, v in d.items() if isinstance(v, dict)}
        except Exception:
            self.acct_loc = {}
        self.style_extra()
        self.build()
        # 关窗必须走 on_close：先杀还在跑的 runner 子进程，别让它们在后台变孤儿继续答题
        self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.poll()
        # 如果 autostart_guard.json 存在且未禁用 → 启动后自动进入守护
        self.root.after(1200, self._auto_guard_on_start)
        # 启动时若今天已有「答完」记录 → 恢复横幅（重启软件也能看到）
        try:
            if os.path.exists(GUARD_DONE_FILE):
                rec = json.load(open(GUARD_DONE_FILE, encoding='utf-8'))
                if rec.get('at', '')[:10] == time.strftime('%Y-%m-%d'):
                    names = '、'.join(f"{rec.get('names', {}).get(ph, '') or ph}({ph})" for ph in rec.get('wan', []))
                    self._ensure_status_rows(rec.get('wan', []))
                    for ph in rec.get('wan', []):
                        self._set_acct_status(ph, '✅ 已答完 52/52', 100, GREEN)
                    self.show_done_banner('✅ 全部答完（' + rec.get('at', '')[11:16] + ' 的记录）可以通知客户上号 —— ' + names)
        except Exception:
            pass

    def on_close(self):
        """关窗退出：停守护/停补跑，再杀掉所有 runner 子进程，最后销毁窗口。"""
        try:
            self.guard_on = False
            self.guard_stop_evt.set()
        except Exception:
            pass
        try:
            self.recover_stop_evt.set()
        except Exception:
            pass
        try:
            kill_all_children()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ------------------------------------------------ 样式微调
    def style_extra(self):
        # 统一 Tk 默认字体（tk.Label / 弹窗控件），避免系统默认字体与 ttk 字体混用导致字号不一致
        for n in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont'):
            try:
                tkfont.nametofont(n).configure(family=F_UI, size=10)
            except Exception:
                pass
        s = ttk.Style()
        s.configure('TLabel', font=(F_UI, 10))
        s.configure('Title.TLabel', font=(F_UI_H, 18, 'bold'), foreground=TEXT)
        s.configure('Sub.TLabel', font=(F_UI, 10), foreground=TEXT2)
        s.configure('CardTitle.TLabel', font=(F_UI, 11, 'bold'), foreground=TEXT)
        s.configure('TButton', font=(F_UI, 10), padding=(14, 7))
        s.configure('Accent.TButton', font=(F_UI, 10, 'bold'), padding=(16, 8))
        s.configure('Quiet.TButton', font=(F_UI, 10), padding=(10, 6))
        s.configure('Treeview', font=(F_UI, 10), rowheight=36)
        s.configure('Treeview.Heading', font=(F_UI, 10, 'bold'))
        s.configure('TCombobox', font=(F_UI, 10))
        s.configure('TEntry', font=(F_UI, 10))
        # 下拉列表字体
        self.root.option_add('*TCombobox*Listbox.font', (F_UI, 10))

    # ------------------------------------------------ 布局
    def build(self):
        root = self.root

        # 顶部
        top = ttk.Frame(root, padding=(28, 22, 28, 8))
        top.pack(fill='x')
        logo = tk.Canvas(top, width=36, height=36, bg=BG, highlightthickness=0)
        logo.pack(side='left', padx=(0, 12))
        logo.create_oval(2, 2, 34, 34, fill=ACCENT, outline='')
        logo.create_line(11, 19, 16, 24, 25, 13, fill='#FFFFFF', width=2.6,
                         capstyle='round', joinstyle='round')
        tb = ttk.Frame(top); tb.pack(side='left')
        ttk.Label(tb, text='好策考试控制台', style='Title.TLabel').pack(anchor='w')
        ttk.Label(tb, text='自动考试助手 · 2.0', style='Sub.TLabel').pack(anchor='w')

        self.status_box = ttk.Frame(top); self.status_box.pack(side='right', padx=(12, 0))
        self.dot = tk.Label(self.status_box, text='●', font=(F_UI, 10), fg=GREEN, bg=BG)
        self.dot.pack(side='left', padx=(0, 6))
        self.status_txt = tk.Label(self.status_box, text='就绪', font=(F_UI, 10), fg=TEXT2, bg=BG)
        self.status_txt.pack(side='left')
        self.clock = tk.Label(top, text='', font=(F_MONO, 10), fg=TEXT3, bg=BG)
        self.clock.pack(side='right', padx=(0, 16))
        ttk.Button(top, text='使用说明', style='Quiet.TButton',
                   command=self.update_hint).pack(side='right')

        # 答完提示横幅（默认隐藏；所有守护账号答完后醒目显示）
        self.done_banner = tk.Frame(root, bg='#E6F4EA', highlightbackground=GREEN, highlightthickness=1)
        self.banner_txt = tk.Label(self.done_banner, text='', font=(F_UI, 12, 'bold'),
                                    bg='#E6F4EA', fg=GREEN, anchor='w', justify='left', wraplength=1100)
        self.banner_txt.pack(side='left', padx=14, pady=8)
        tk.Button(self.done_banner, text='知道了', font=(F_UI, 9), bg='#E6F4EA',
                  fg=GREEN, relief='flat', command=self.hide_done_banner).pack(side='right', padx=10)

        # 内容
        body = ttk.Frame(root, padding=(28, 8, 28, 0))
        body.pack(fill='both', expand=True)
        left = ttk.Frame(body); left.pack(side='left', fill='both', expand=True, padx=(0, 10))
        right = ttk.Frame(body); right.pack(side='right', fill='both', expand=True, padx=(10, 0))

        self.build_account(left)
        self.build_exams(left)
        self.build_flow(right)
        self.build_status(right)
        self.build_result(right)

        ttk.Label(root, text='更新方式：编辑 gui/app.py 后重开软件。',
                  font=(F_UI, 10), foreground=TEXT3).pack(anchor='w', padx=30, pady=(4, 12))
        self.tick_clock()

    def card(self, parent, title, expand=False, pady=(0, 12)):
        wrap = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        wrap.pack(fill='both' if expand else 'x', expand=expand, pady=pady)
        head = ttk.Frame(wrap); head.pack(fill='x', padx=18, pady=(14, 8))
        ttk.Label(head, text=title, style='CardTitle.TLabel').pack(side='left')
        sep = tk.Frame(wrap, bg=BORDER, height=1); sep.pack(fill='x', padx=18)
        inner = ttk.Frame(wrap); inner.pack(fill='both', expand=True, padx=18, pady=(10, 16))
        return inner

    def build_account(self, parent):
        inner = self.card(parent, '账号')
        row = ttk.Frame(inner); row.pack(fill='x')
        ttk.Button(row, text='添加账号', command=self.add_acct).pack(side='left', padx=(0, 6))
        ttk.Button(row, text='删除选中', command=self.del_acct).pack(side='left', padx=(0, 6))
        ttk.Button(row, text='编辑密码', command=self.edit_pwd).pack(side='left', padx=(0, 6))
        ttk.Button(row, text='刷新姓名', command=self.refresh_names).pack(side='left', padx=(0, 6))
        self.acct_info = ttk.Label(row, text='', style='Sub.TLabel')
        self.acct_info.pack(side='left', padx=(6, 0))
        view_row = ttk.Frame(inner); view_row.pack(fill='x', pady=(8, 0))
        ttk.Label(view_row, text='查看账号的考场：', style='Sub.TLabel').pack(side='left')
        self.view_acct_var = tk.StringVar()
        self.view_acct_combo = ttk.Combobox(view_row, textvariable=self.view_acct_var,
                                            state='readonly', width=26)
        self.view_acct_combo.pack(side='left', padx=(6, 0))
        self.view_acct_combo.bind('<<ComboboxSelected>>', lambda e: self.on_view_acct())
        # 账号列表：复选框多选，每个账号一行
        self.acct_list_frame = ttk.Frame(inner)
        self.acct_list_frame.pack(fill='x', pady=(6, 0))
        self.acct_vars = {}     # phone -> BooleanVar（是否参与批量/当前账号）
        self.acct_rows = []
        self.refresh_acct_list()

    def build_exams(self, parent):
        inner = self.card(parent, '考场', expand=True)
        row = ttk.Frame(inner); row.pack(fill='x')
        ttk.Button(row, text='刷新考场', style='Accent.TButton', command=self.load_exams).pack(side='left')
        ttk.Button(row, text='考前自检', command=self.check_exam).pack(side='left', padx=8)
        ttk.Button(row, text='选择各账号考场', command=self.open_account_exam_picker).pack(side='left')
        self.exam_info = ttk.Label(row, text='尚未加载', style='Sub.TLabel')
        self.exam_info.pack(side='left', padx=6)
        # 账号 → 考场 映射表（多账号不同考试时一眼看清每个账号考哪场）
        map_row = ttk.Frame(inner); map_row.pack(fill='x', pady=(8, 0))
        ttk.Label(map_row, text='各账号考场：', style='Sub.TLabel').pack(side='left')
        self.map_label = ttk.Label(map_row, text='（刷新考场后显示）', style='Sub.TLabel', wraplength=760)
        self.map_label.pack(side='left', padx=(4, 0))
        self.range_info = ttk.Label(inner, text='', style='Sub.TLabel')
        self.range_info.pack(anchor='w', pady=(6, 0))
        tree_frame = ttk.Frame(inner); tree_frame.pack(fill='both', expand=True, pady=(10, 0))
        self.tree = ttk.Treeview(tree_frame, columns=('name', 'status', 'score'),
                                 show='headings', height=9)
        self.tree.heading('name', text='考场名称', anchor='w')
        self.tree.heading('status', text='状态', anchor='w')
        self.tree.heading('score', text='得分', anchor='e')
        self.tree.column('name', width=380, anchor='w')
        self.tree.column('status', width=76, anchor='w')
        self.tree.column('score', width=64, anchor='e')
        self.tree.tag_configure('ongoing', foreground=ACCENT)
        self.tree.tag_configure('done', foreground=TEXT2)
        self.tree.tag_configure('idle', foreground=TEXT3)
        self.tree.pack(side='left', fill='both', expand=True)
        sb = ttk.Scrollbar(tree_frame, orient='vertical', command=self.tree.yview)
        sb.pack(side='right', fill='y')
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind('<<TreeviewSelect>>', lambda e: self.on_exam_selected())

    def build_flow(self, parent):
        inner = self.card(parent, '考试流程', pady=(0, 12))
        self.step_vars = {}
        grid = ttk.Frame(inner); grid.pack(fill='x')
        self.step_toggles = []
        for i, (action, desc, default) in enumerate(STEP_DEF):
            v = tk.BooleanVar(value=default)
            self.step_vars[action] = v
            t = StepToggle(grid, desc, v)
            t.grid(row=i // 3, column=i % 3, sticky='ew', padx=3, pady=3)
            self.step_toggles.append(t)
        for c in range(3):
            grid.columnconfigure(c, weight=1)
        row = ttk.Frame(inner); row.pack(fill='x', pady=(14, 0))
        ttk.Button(row, text='▶ 执行选中步骤', style='Accent.TButton',
                   command=self.run_steps).pack(side='left', padx=(0, 6))
        ttk.Button(row, text='⚡ 一键开考', command=self.quick_run).pack(side='left', padx=(0, 6))
        ttk.Button(row, text='清空结果', style='Quiet.TButton',
                   command=lambda: self.out.delete('1.0', 'end')).pack(side='right')
        # 第二行：守护 + 自动开考开关
        auto_row = ttk.Frame(inner); auto_row.pack(fill='x', pady=(8, 0))
        self.guard_btn = ttk.Button(auto_row, text='● 开启守护', command=self.toggle_guard)
        self.guard_btn.pack(side='left', padx=(0, 8))
        ttk.Checkbutton(auto_row, text='到点自动开考', variable=self.auto_start_var).pack(side='left', padx=(0, 6))
        ttk.Checkbutton(auto_row, text='开考后自动答题', variable=self.auto_answer_var).pack(side='left', padx=(0, 6))
        ttk.Checkbutton(auto_row, text='多账号同时答题', variable=self.parallel_accts_var).pack(side='left')
        loc_row = ttk.Frame(inner); loc_row.pack(fill='x', pady=(10, 0))
        ttk.Button(loc_row, text='📍 地图选点', command=self.choose_location).pack(side='left')
        ttk.Button(loc_row, text='🎯 按账号选定位', command=self.open_acct_loc_picker).pack(side='left', padx=(6, 0))
        self.loc_label = ttk.Label(loc_row, text='定位点：默认「示例点」', style='Sub.TLabel')
        self.loc_label.pack(side='left', padx=(10, 0))
        face_row = ttk.Frame(inner); face_row.pack(fill='x', pady=(8, 0))
        self.face_verify_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(face_row, text='服务器人脸检测', variable=self.face_verify_var,
                        command=self.on_face_verify_toggle).pack(side='left')
        ttk.Button(face_row, text='🖼 选择人脸照片', command=self.choose_face_image).pack(side='left', padx=(8, 0))
        self.face_label = ttk.Label(face_row, text='当前：无照片绕过', style='Sub.TLabel')
        self.face_label.pack(side='left', padx=(10, 0))
        self.progress = ttk.Progressbar(inner, mode='determinate')
        self.progress.pack(fill='x', pady=(14, 0))

    def build_status(self, parent):
        """每个账号一行的实时状态面板（守护/开考/答题进度）。"""
        inner = self.card(parent, '账号实时状态', pady=(0, 12))
        self.status_rows = {}      # phone -> dict(labels, bar)
        self.status_frame = ttk.Frame(inner)
        self.status_frame.pack(fill='x')
        ttk.Label(self.status_frame, text='（开启守护后，每个账号的实时进度显示在这里）', style='Sub.TLabel').pack(anchor='w')

    def _ensure_status_rows(self, phones):
        """按 phones 顺序重建状态行。"""
        want = [str(p) for p in phones]
        if getattr(self, '_status_phones', None) == want:
            return
        prev = dict(getattr(self, 'status_rows', {}) or {})
        self._status_phones = want
        for w in self.status_frame.winfo_children():
            w.destroy()
        self.status_rows = {}
        if not want:
            ttk.Label(self.status_frame, text='（开启守护后，每个账号的实时进度显示在这里）', style='Sub.TLabel').pack(anchor='w')
            return
        for ph in want:
            row = ttk.Frame(self.status_frame); row.pack(fill='x', pady=2)
            name = self._acct_display(ph) if hasattr(self, '_acct_display') else ph
            ttk.Label(row, text=f'{name}', width=8, anchor='w', font=(F_UI, 10, 'bold')).pack(side='left')
            ttk.Label(row, text=ph, width=13, anchor='w', style='Sub.TLabel').pack(side='left')
            txt = ttk.Label(row, text='待命', width=26, anchor='w', style='Sub.TLabel')
            txt.pack(side='left', padx=(4, 6))
            bar = ttk.Progressbar(row, length=170, mode='determinate', maximum=100)
            bar.pack(side='left')
            self.status_rows[ph] = {'txt': txt, 'bar': bar}
            # 重建时保留已有状态（重启恢复场景）
            if ph in prev:
                pv = getattr(self, '_status_state', {}).get(ph) or {}
                if pv.get('text'):
                    self._set_acct_status(ph, pv['text'], pv.get('pct', 0), pv.get('color'))

    def _set_acct_status(self, phone, text, pct=0, color=None):
        """更新单个账号状态行（主线程调用），并记住状态以备重建时恢复。"""
        phone = str(phone)
        self._status_state = getattr(self, '_status_state', {}) or {}
        self._status_state[phone] = {'text': text, 'pct': pct, 'color': color}
        row = (getattr(self, 'status_rows', {}) or {}).get(phone)
        if not row:
            return
        try:
            row['txt'].config(text=text)
            if color:
                row['txt'].config(foreground=color)
            row['bar']['value'] = max(0, min(100, float(pct or 0)))
        except Exception:
            pass

    def build_result(self, parent):
        inner = self.card(parent, '执行结果', expand=True, pady=(0, 0))
        out_frame = tk.Frame(inner, bg='#FFFFFF', highlightbackground=BORDER, highlightthickness=1)
        out_frame.pack(fill='both', expand=True)
        self.out = scrolledtext.ScrolledText(
            out_frame, wrap='word', font=(F_UI, 10), bg='#FFFFFF', fg=TEXT,
            insertbackground=TEXT, relief='flat', borderwidth=0, padx=14, pady=12,
            spacing1=3, spacing3=3)
        self.out.pack(fill='both', expand=True)
        for tag, color in (('ok', GREEN), ('fail', RED), ('warn', AMBER),
                           ('head', ACCENT), ('info', TEXT2), ('dim', TEXT3)):
            self.out.tag_config(tag, foreground=color)
        self.out.tag_config('head', foreground=ACCENT, font=(F_UI, 10, 'bold'))
        self.log('准备就绪。选择账号后点「刷新考场」开始。', 'dim')

    # ------------------------------------------------ 工具
    def log(self, text, tag=None):
        self.out.insert('end', text + '\n', tag or ())
        self.out.see('end')

    def hide_done_banner(self):
        try:
            self.done_banner.pack_forget()
        except Exception:
            pass

    def show_done_banner(self, text, warn=False):
        """醒目横幅：所有账号答完（或有人无进展被停）时显示。"""
        try:
            bg = '#FDF3E1' if warn else '#E6F4EA'
            fg = AMBER if warn else GREEN
            self.done_banner.config(bg=bg, highlightbackground=fg, highlightcolor=fg)
            self.banner_txt.config(text=text, bg=bg, fg=fg)
            for ch in self.done_banner.winfo_children():
                if isinstance(ch, tk.Button):
                    ch.config(bg=bg, fg=fg)
            self.done_banner.pack(fill='x', padx=28, pady=(0, 6), before=self.done_banner.master.winfo_children()[0])
        except Exception:
            pass

    def tick_clock(self):
        self.clock.config(text=time.strftime('%Y-%m-%d  %H:%M:%S'))
        self.root.after(1000, self.tick_clock)

    def update_hint(self):
        messagebox.showinfo(
            '使用说明',
            '双击桌面「好策考试控制台」启动，关闭窗口即退出。\n\n'
            '流程：选择账号 → 刷新考场 → 选中一场考试 → 勾选步骤 → 执行。\n'
            '「交卷」会真正提交试卷，执行前会再次确认。\n\n'
            '更新方法：\n'
            '界面和逻辑都在 gui/app.py。用文本编辑器改完保存，关闭软件再双击快捷方式即可生效。\n'
            '考试业务逻辑在 ../python/exam_runner.py，改后同样重开生效。',
            parent=self.root)

    def set_status(self, text, color):
        self.dot.config(fg=color)
        self.status_txt.config(text=text, fg=color)

    # ------------------------------------------------ 账号
    def _apply_names(self, results, force=False):
        """把 whoami 拿到的 realName 写回 accounts.json 并刷新列表。
        force=True（手动「刷新姓名」）：已有姓名也覆盖刷新。
        """
        changed = []
        for ph, r in (results or {}).items():
            if not (r and r.get('ok')):
                continue
            name = (r.get('realName') or '').strip()
            if not name:
                continue
            for a in self.accounts:
                if a['phone'] == ph and (force or (a.get('name') or '') in ('', ph)):
                    if a.get('name') != name:
                        a['name'] = name
                        changed.append(ph)
                    elif force:
                        changed.append(ph)
        # 失败提示（手动刷时要有反馈）
        if force:
            for ph, r in (results or {}).items():
                if not (r and r.get('ok')):
                    self.log(f"  {ph} 姓名读取失败：{(r or {}).get('error') or '未知错误'}", 'fail')
        if changed:
            save_accounts(self.accounts)
            self.refresh_acct_list()
            self.log('已更新账号姓名：' + '、'.join(f"{self._acct_display(ph)}({ph})" for ph in changed), 'ok')
        elif force:
            self.log('姓名无变化', 'dim')

    def _whoami_job(self, accts):
        out = {}
        for a in accts:
            try:
                out[a['phone']] = run_runner({'phone': a['phone'], 'password': a['password'], 'action': 'whoami'}, timeout=60)
            except Exception as e:
                out[a['phone']] = {'ok': False, 'error': str(e)[:100]}
        return out

    def refresh_names(self):
        """手动「刷新姓名」：对所有账号（或勾选的账号）重读服务器真名，覆盖本地姓名。"""
        if self.running:
            self.busy_notice('刷新姓名')
            return
        accts = list(self.accounts)
        if not accts:
            self.log('没有账号可刷新', 'warn')
            return
        self._name_fetching = True
        self.log('正在刷新姓名：' + '、'.join(a['phone'] for a in accts), 'info')
        self._name_force = True
        self._async_job(lambda: self._whoami_job(accts), '账号姓名')

    def refresh_acct_list(self):
        prev_vars = getattr(self, 'acct_vars', {}) or {}
        prev_values = {ph: bool(v.get()) for ph, v in prev_vars.items()}
        for w in self.acct_rows:
            w.destroy()
        self.acct_rows = []
        self.acct_vars = {}
        if not self.accounts:
            lbl = ttk.Label(self.acct_list_frame, text='还没有账号，点「添加账号」新建。', style='Sub.TLabel')
            lbl.pack(anchor='w')
            self.acct_rows.append(lbl)
            self.acct_info.config(text='')
            return
        had_prev = bool(prev_values)
        for i, a in enumerate(self.accounts):
            ph = a['phone']
            if ph in prev_values:
                checked = prev_values[ph]      # 老账号保留原勾选状态
            elif had_prev:
                checked = True                 # 新添加的账号默认勾上
            else:
                checked = (i == 0)             # 首次启动只勾第一个，免得误批量
            v = tk.BooleanVar(value=checked)
            self.acct_vars[ph] = v
            row = ttk.Frame(self.acct_list_frame, style='Card.TFrame')
            row.pack(fill='x', pady=2)
            cb = ttk.Checkbutton(row, text=f"{a.get('name') or a['phone']}  ·  {a['phone']}  ·  点击查看",
                                 variable=v, command=self.on_acct_check)
            cb.pack(side='left')
            self.acct_rows.append(row)
        names = [f"{a.get('name') or a['phone']} ({a['phone']})" for a in self.accounts]
        self.view_acct_combo['values'] = names
        if names:
            # 保留原来选中的查看账号（若还在），否则选第一个
            old_view = self.view_acct_var.get()
            if old_view in names:
                self.view_acct_combo.current(names.index(old_view))
            else:
                self.view_acct_combo.current(0)
                self.view_acct_var.set(names[0])
        self.on_acct_check()
        # 账号还没有名字（name 为空/等于手机号）→ 后台从服务器补一次
        need = [a for a in self.accounts if not (a.get('name') or '').strip() or (a.get('name') or '') == a['phone']]
        if need and not getattr(self, '_name_fetching', False):
            self._name_fetching = True
            self._name_force = False
            self._async_job(lambda: self._whoami_job(need), '账号姓名')

    def on_acct_check(self):
        sel = [p for p, v in self.acct_vars.items() if v.get()]
        if not sel:
            self.acct_info.config(text='勾选一个或多个账号（多选=批量操作）')
        elif len(sel) == 1:
            self.acct_info.config(text=f'已选 1 个账号：{sel[0]}（单选模式）')
            self.view_acct_var.set(f"{self._acct_display(sel[0])} ({sel[0]})")
            if sel[0] in self.acct_exams:
                self._render_exams_for(sel[0])
        else:
            self.acct_info.config(text=f'已选 {len(sel)} 个账号（批量模式，各自用自己的考场）')
            phone = self.view_acct_phone()
            if phone in self.acct_exams:
                self._render_exams_for(phone)

    def _acct_display(self, phone):
        for a in self.accounts:
            if a['phone'] == phone:
                return a.get('name') or phone
        return phone

    def view_acct_phone(self):
        """'查看账号' 下拉对应的手机号；无法解析时退到第一个勾选账号。"""
        txt = self.view_acct_var.get()
        for a in self.accounts:
            disp = f"{a.get('name') or a['phone']} ({a['phone']})"
            if txt == disp:
                return a['phone']
        sel = self.selected_accts()
        return sel[0]['phone'] if sel else None

    def on_view_acct(self):
        phone = self.view_acct_phone()
        if phone and phone in self.acct_exams:
            self._render_exams_for(phone)
        elif phone:
            # 该账号还没加载考场：清空列表，不能留着上一个账号的行
            self.exams = []
            self.tree.delete(*self.tree.get_children())
            self.exam_info.config(text=f'{phone}：尚未加载（点「刷新考场」）')
        # 范围提示跟着切（选中的考场可能不同）
        rid = self.acct_room.get(phone) if phone else None
        if rid and rid in self.room_location:
            self._show_room_range(self.room_location[rid])
        else:
            self.range_info.config(text='')
        # 定位点回显（该账号自己的 acct_loc 优先）
        if phone:
            loc = (getattr(self, 'acct_loc', {}) or {}).get(phone) or (self.room_loc.get(str(rid)) if rid else None)
            if loc:
                self.loc_label.config(text=f"定位点（{self._acct_display(phone)}）：{loc['lat']:.6f}, {loc['lng']:.6f}（GCJ-02，{loc.get('preset') or '自定义'}）")
            else:
                self.loc_label.config(text='定位点：未选择（默认「示例点」）')
        # 人脸设置回显（该账号自己的）
        if phone:
            self.face_verify_var.set(bool(self.face_verify_by_acct.get(phone, False)))
            img = self.face_image_by_acct.get(phone, '')
            if img:
                self.face_label.config(text='已选照片：' + os.path.basename(img))
            else:
                self.face_label.config(text='当前：无照片绕过')

    def selected_accts(self):
        """按 accounts 顺序返回勾选的账号。"""
        return [a for a in self.accounts if self.acct_vars.get(a['phone']) and self.acct_vars[a['phone']].get()]

    def cur_acct(self):
        """单选场景用：返回第一个勾选的账号（兼容旧逻辑）。"""
        sel = self.selected_accts()
        return sel[0] if sel else None

    def add_acct(self):
        d = tk.Toplevel(self.root)
        d.title('添加账号'); d.geometry('420x230'); d.transient(self.root)
        d.configure(bg=PANEL); d.resizable(False, False)
        ttk.Label(d, text='手机号', font=(F_UI, 10), style='Sub.TLabel').place(x=26, y=32)
        ttk.Label(d, text='密码', font=(F_UI, 10), style='Sub.TLabel').place(x=26, y=84)
        p = ttk.Entry(d, width=30, font=(F_UI, 10)); p.place(x=100, y=28, height=30)
        w = ttk.Entry(d, width=30, show='●', font=(F_UI, 10)); w.place(x=100, y=80, height=30)
        p.focus()
        def ok():
            phone, pwd = p.get().strip(), w.get().strip()
            if not phone or not pwd:
                messagebox.showwarning('输入不完整', '请填写手机号和密码', parent=d)
                return
            self.accounts = [a for a in self.accounts if a['phone'] != phone]
            self.accounts.append({'phone': phone, 'password': pwd, 'name': phone})
            save_accounts(self.accounts)
            self.refresh_acct_list()
            self.log(f'已添加账号 {phone}', 'ok')
            d.destroy()
        ttk.Button(d, text='保存', style='Accent.TButton', command=ok).place(x=110, y=150)
        ttk.Button(d, text='取消', command=d.destroy).place(x=230, y=150)

    def del_acct(self):
        sel = self.selected_accts()
        if not sel:
            messagebox.showwarning('没有选中账号', '先勾选要删除的账号。', parent=self.root)
            return
        if not messagebox.askyesno('删除账号', '确定删除 ' + '、'.join(a['phone'] for a in sel) + '？', parent=self.root):
            return
        phones = {a['phone'] for a in sel}
        self.accounts = [x for x in self.accounts if x['phone'] not in phones]
        save_accounts(self.accounts)
        for ph in phones:
            self.acct_exams.pop(ph, None)
            self.acct_room.pop(ph, None)
            self.face_image_by_acct.pop(ph, None)
            self.face_verify_by_acct.pop(ph, None)
        self.save_prefs_state()
        self.refresh_acct_list()
        self._update_exam_map_label()
        self.log('已删除账号 ' + '、'.join(phones), 'warn')

    def _drop_token_cache(self, phones):
        """改密码后顺手清掉这些账号的旧 token 缓存（exam_session.json）。"""
        try:
            sess = os.path.join(PY_DIR, 'exam_session.json')
            if not os.path.exists(sess):
                return
            with open(sess, encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                return
            drop = [k for k, v in data.items() if isinstance(v, dict) and str(v.get('phone')) in set(phones)]
            if drop:
                for k in drop:
                    data.pop(k, None)
                with open(sess, 'w', encoding='utf-8') as f:
                    json.dump(data, f, ensure_ascii=False, indent=1)
        except Exception:
            pass

    def edit_pwd(self):
        """给选中的账号改密码（支持多选批量改；也支持没勾选时按「查看账号」）。"""
        sel = self.selected_accts()
        if not sel:
            ph = self.view_acct_phone()
            a = self._acct_by_phone(ph) if ph else None
            if a:
                sel = [a]
        if not sel:
            messagebox.showwarning('没有选中账号', '先勾选要改密码的账号（可多选），或先在「查看账号的考场」里选一个。', parent=self.root)
            return
        if self.running:
            self.busy_notice('编辑密码')
            return
        d = tk.Toplevel(self.root)
        d.title('编辑密码'); d.geometry('430x300'); d.transient(self.root)
        d.configure(bg=PANEL); d.resizable(False, False)
        tk.Label(d, text='给以下账号设置新密码（只改本地保存的密码，不校验）', font=(F_UI, 10),
                 fg=TEXT2, bg=PANEL).place(x=26, y=20)
        row_i = 0
        entries = {}
        for a in sel:
            tk.Label(d, text=f"{a.get('name') or a['phone']}  ·  {a['phone']}", font=(F_UI, 10, 'bold'),
                     fg=TEXT, bg=PANEL).place(x=26, y=62 + row_i * 52)
            e = ttk.Entry(d, width=28, show='●', font=(F_UI, 10))
            e.place(x=26, y=84 + row_i * 52, height=30)
            if len(sel) == 1:
                e.insert(0, a.get('password', ''))
            entries[a['phone']] = e
            row_i += 1
        d.geometry(f'430x{140 + row_i * 52}')
        def ok():
            changed = []
            for ph, e in entries.items():
                pwd = e.get().strip()
                if not pwd:
                    continue
                for a in self.accounts:
                    if a['phone'] == ph:
                        a['password'] = pwd
                        changed.append(ph)
            if not changed:
                messagebox.showwarning('没填密码', '请至少填一个账号的新密码。', parent=d)
                return
            save_accounts(self.accounts)
            self._drop_token_cache(changed)
            self.log('已更新密码：' + '、'.join(changed), 'ok')
            d.destroy()
        ttk.Button(d, text='保存', style='Accent.TButton', command=ok).place(x=26, y=110 + row_i * 52)
        ttk.Button(d, text='取消', command=d.destroy).place(x=140, y=110 + row_i * 52)

    # ------------------------------------------------ 异步
    def busy_notice(self, what=''):
        """忙碌提示：只写状态栏和日志，不弹窗（弹窗会烦人）。"""
        cur = getattr(self, 'running_desc', '') or ''
        if what and cur and what == cur:
            msg = f'「{what}」还在执行，稍等片刻'
        elif what:
            msg = '有任务正在执行' + (f'（{cur}）' if cur else '') + f'，{what} 已忽略'
        else:
            msg = '有任务正在执行' + (f'（{cur}）' if cur else '')
        self.log(msg, 'warn')
        self.set_status(msg, AMBER)

    def _async_job(self, job, desc):
        """后台跑 job()，完成后投递 ('jobdone', desc, value)。用于多账号循环。"""
        self.running = True
        self.running_desc = desc
        self.set_status('执行中：' + desc, ACCENT)
        def worker():
            try:
                self.q.put(('jobdone', desc, job()))
            except Exception as e:
                self.q.put(('error', desc, f'{type(e).__name__}: {e}'))
        threading.Thread(target=worker, daemon=True).start()

    def async_call(self, fn, desc, silent=False):
        if self.running:
            if not silent:
                self.busy_notice(desc)
            return False
        self.running = True
        self.running_desc = desc
        self.set_status('执行中：' + desc, ACCENT)
        def worker():
            try:
                self.q.put(('result', desc, fn()))
            except Exception as e:
                self.q.put(('error', desc, f'{type(e).__name__}: {e}'))
        threading.Thread(target=worker, daemon=True).start()
        return True

    def poll(self):
        try:
            while True:
                item = self.q.get_nowait()
                kind, desc, val = item[0], item[1], item[2]
                if kind == 'tick':
                    self.set_status('执行中：' + desc, ACCENT)
                    self.progress['value'] = val * 100
                    continue
                if kind == 'flowdone':
                    self.running = False
                    any_blocked = any((x.get('result') or {}).get('blocked') for x in (val or []))
                    all_ok = all((x.get('result') or {}).get('ok') for x in (val or [])) and not any_blocked
                    if any_blocked:
                        self.set_status('已拦截（未到开考时间）', AMBER)
                    elif all_ok:
                        self.set_status('完成', GREEN)
                    else:
                        self.set_status('完成（有失败项）', RED)
                    self.progress['value'] = 100
                    self.show_flow(val)
                    continue
                if kind == 'guard':
                    self.log(val, 'info')
                    continue
                if kind == 'acct':
                    # val = (text, pct, color)
                    try:
                        t, pct, col = val
                    except Exception:
                        t, pct, col = str(val), 0, None
                    self._set_acct_status(desc, t, pct, col)
                    continue
                if kind == 'acct_reset':
                    self._ensure_status_rows(val)
                    for ph in val:
                        self._set_acct_status(ph, '待命', 0, TEXT2)
                    continue
                if kind == 'guard_done':
                    # 一个账号收工：若所有守护账号都已完成 → 自动停掉守护
                    done_map = getattr(self, '_guard_done', {}) or {}
                    guard_phones = set(getattr(self, '_guard_phones', set()) or set())
                    if guard_phones and guard_phones.issubset({k for k, v in done_map.items() if v}):
                        self.guard_on = False
                        self.guard_stop_evt.set()
                        self.guard_btn.config(text='● 开启守护')
                        self.set_status('就绪', GREEN)
                        # 有账号因无进展（答不动）被停的，说清楚
                        stalled = [ph for ph in guard_phones if (getattr(self, '_guard_stall_cnt', {}) or {}).get(ph, 0) >= 3]
                        names = '、'.join(f"{self._acct_display(ph)}({ph})" for ph in sorted(guard_phones))
                        # 落盘完成记录（即使软件关了也能查）
                        try:
                            rec = {'at': time.strftime('%Y-%m-%d %H:%M:%S'),
                                   'wan': sorted(guard_phones),
                                   'stalled': stalled,
                                   'names': {ph: self._acct_display(ph) for ph in guard_phones}}
                            json.dump(rec, open(GUARD_DONE_FILE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
                        except Exception:
                            pass
                        if stalled:
                            self.log(f'守护自动停止：{"、".join(stalled)} 有题连续 3 轮写不进去（见上），其余账号已答完；请人工检查。', 'warn')
                            self.show_done_banner(f'⚠ 答完（有异常）：{names} —— {"、".join(stalled)} 有题没写进去，请人工检查；其余可通知上号。', warn=True)
                        else:
                            self.log('守护自动停止：所有账号的题目都已答完。', 'ok')
                            self.show_done_banner(f'✅ 全部答完！可以通知客户上号了 —— {names}')
                        # 额外弹窗（置顶提醒；不阻塞守护线程，这里在主线程 poll 里）
                        try:
                            self.root.lift(); self.root.attributes('-topmost', True)
                            self.root.after(300, lambda: self.root.attributes('-topmost', False))
                        except Exception:
                            pass
                    continue
                if kind == 'range':
                    # 选中考场触发的范围拉取：后台静默完成，不影响 running 状态
                    self._apply_room_select(val)
                    continue
                if kind == 'jobdone':
                    self.running = False
                    self.running_desc = ''
                    self.set_status('守护中' if self.guard_on else '就绪', ACCENT if self.guard_on else GREEN)
                    if desc == '账号姓名':
                        self._name_fetching = False
                        force = getattr(self, '_name_force', False)
                        self._name_force = False
                        self._apply_names(val, force=force)
                        continue
                    if desc == '考场列表':
                        self._apply_exam_lists(val)
                    elif desc == '考前自检':
                        self._show_multi_check(val)
                    else:
                        self.log(f'{desc} 完成', 'ok')
                    continue
                self.running = False
                self.running_desc = ''
                self.set_status('守护中' if self.guard_on else '就绪', ACCENT if self.guard_on else GREEN)
                if kind == 'error':
                    self.log(f'{desc} 失败：{val}', 'fail')
                elif desc == '考场列表':
                    if val.get('ok'):
                        self.exams = val.get('exams', [])
                        self.tree.delete(*self.tree.get_children())
                        for e in self.exams:
                            status = str(e.get('status') or '')
                            tag = 'ongoing' if status == '1' else ('done' if status == '3' else 'idle')
                            self.tree.insert('', 'end', tags=(tag,), values=(
                                e.get('name') or '', e.get('statusStr') or '',
                                e.get('score') or '—'))
                        self.exam_info.config(text=f'共 {len(self.exams)} 场')
                        self.log(f'已加载 {len(self.exams)} 场考试', 'ok')
                        # 自动选中「进行中」的考场并拉取它的定位范围
                        first_ongoing = None
                        for e in self.exams:
                            if str(e.get('status')) == '1':
                                first_ongoing = e
                                break
                        if first_ongoing is not None:
                            kids = self.tree.get_children()
                            for item, e in zip(kids, self.exams):
                                if e is first_ongoing:
                                    self.tree.selection_set(item)
                                    self.tree.see(item)
                                    break
                            # selection_set 会触发 <<TreeviewSelect>> → on_exam_selected → 拉范围
                    else:
                        self.log(f'加载考场失败：{val.get("error")}', 'fail')
                elif desc == '考前自检':
                    self.show_check(val)
                elif desc == '考场范围':
                    self._apply_room_select(val)
        except queue.Empty:
            pass
        self.root.after(200, self.poll)

    def _apply_exam_lists(self, results):
        """多账号考场列表：逐账号缓存；切换账号时显示该账号的考场。"""
        if not isinstance(results, dict):
            return
        ok_phones = []
        for phone, r in results.items():
            if r and r.get('ok'):
                self.acct_exams[phone] = r.get('exams', [])
                ok_phones.append(phone)
        # 显示“查看账号”下拉对应的列表；没有就用第一个成功账号
        phone = self.view_acct_phone()
        if phone in self.acct_exams:
            self._render_exams_for(phone)
        elif ok_phones:
            first = ok_phones[0]
            for a in self.accounts:
                if a['phone'] == first:
                    self.view_acct_var.set(f"{a.get('name') or a['phone']} ({a['phone']})")
                    break
            self._render_exams_for(first)
        self.log(f"考场列表：{len(ok_phones)} 个账号加载成功"
                 + (f"，失败 {len(results)-len(ok_phones)} 个" if len(results) > len(ok_phones) else ''), 'ok')
        for phone, r in results.items():
            if not (r and r.get('ok')):
                self.log(f"  {phone} 加载失败：{(r or {}).get('error')}", 'fail')

    def _render_exams_for(self, phone):
        self.exams = self.acct_exams.get(phone, [])
        self.tree.delete(*self.tree.get_children())
        for e in self.exams:
            status = str(e.get('status') or '')
            tag = 'ongoing' if status == '1' else ('done' if status == '3' else 'idle')
            self.tree.insert('', 'end', tags=(tag,), values=(
                e.get('name') or '', e.get('statusStr') or '', e.get('score') or '—'))
        self.exam_info.config(text=f'{phone}：共 {len(self.exams)} 场')
        self._update_exam_map_label()
        # 选中的优先级：该账号之前记下的 acct_room → 进行中 → 第一场
        want_rid = self.acct_room.get(phone)
        target = None
        if want_rid:
            for e in self.exams:
                if str(e.get('roomId')) == str(want_rid):
                    target = e
                    break
        if target is None:
            for e in self.exams:
                if str(e.get('status')) == '1':
                    target = e
                    break
        if target is None and self.exams:
            target = self.exams[0]
        if target is not None:
            kids = self.tree.get_children()
            for item, e in zip(kids, self.exams):
                if e is target:
                    self.tree.selection_set(item)
                    self.tree.see(item)
                    break

    def save_prefs_state(self):
        """把每个账号的考场选择、定位选点、人脸设置落盘。"""
        save_prefs({
            'acct_room': self.acct_room,
            'room_loc': self.room_loc,
            'face_verify': self.face_verify_by_acct,
            'face_image': self.face_image_by_acct,
        })

    def _update_exam_map_label(self):
        """顶部一行：每个已勾选账号 → 它自己的考场。"""
        bits = []
        for a in (self.selected_accts() or self.accounts):
            ph = a['phone']
            ex = self.acct_exams.get(ph)
            if not ex:
                bits.append(f"{ph}：未加载")
                continue
            rid = self._auto_room_for(ph)
            name = ''
            for e in ex:
                if str(e.get('roomId')) == str(rid):
                    name = e.get('roomName') or ''
                    break
            bits.append(f"{ph} → {rid or '?'} {name[:18]}")
        txt = ' ｜ '.join(bits) if bits else '（刷新考场后显示）'
        if len(txt) > 90:
            # 太长会把右栏挤窄：压缩成摘要
            loaded = sum(1 for a in (self.selected_accts() or self.accounts) if self.acct_exams.get(a['phone']))
            rooms = {self._auto_room_for(a['phone']) for a in (self.selected_accts() or self.accounts)}
            rtxt = '、'.join(sorted(r for r in rooms if r)) or '?'
            txt = f'{len(bits)} 个账号 → 考场 {rtxt}（已加载列表 {loaded}/{len(bits)}）'
        self.map_label.config(text=txt)

    def show_check(self, r):
        if not r.get('ok'):
            self.log(f'自检失败：{r.get("error")}', 'fail')
            return
        self.log('── 考前自检 ' + time.strftime('%H:%M:%S') + ' ──', 'head')
        self.log(f"考场  {r.get('roomName')}")
        self.log(f"试卷  {r.get('paperName')}")
        f1 = '已通过' if str(r.get('faceState')) == '1' else '未通过'
        p1 = '已签' if str(r.get('promiseState')) == '1' else '未签'
        self.log(f"人脸  {f1}    承诺  {p1}    剩余开考  {r.get('remainingTimes')}")
        cn = r.get('campusNetwork') or {}
        self.log(f"定位  {'开启' if str(r.get('location')) == '1' else '关闭'}    "
                 f"校园网  limit={r.get('campusNetworkLimit')} passed={cn.get('passed')}")
        self.log(f"范围  {r.get('locationStr')}")
        self.log(f"检测  模拟器{r.get('simulatorDetection')}  hook{r.get('hookDetection')}  "
                 f"悬浮窗{r.get('floatingDetection')}  屏固{r.get('screenLock')}  "
                 f"切屏{r.get('switchScreen')}  抓拍{r.get('capture')}", 'dim')
        self.log(f"交卷门槛  {r.get('submitMinLimit')} 分钟    时限  {r.get('timeLimit')} 分钟", 'dim')
        issues = r.get('issues', [])
        if issues:
            self.log(f'待处理 {len(issues)} 项：', 'warn')
            for x in issues:
                self.log('  · ' + x, 'warn')
        else:
            self.log('没有待处理项。', 'ok')

    def show_flow(self, results):
        self.log('── 流程结果 ' + time.strftime('%H:%M:%S') + ' ──', 'head')
        cur_phone = None
        for x in results:
            r = x.get('result', {})
            good = bool(r.get('ok'))
            if r.get('blocked'):
                label = '已拦截'
            else:
                label = '通过' if good else '失败'
            phone = x.get('phone')
            prefix = ''
            if phone and phone != cur_phone:
                cur_phone = phone
                prefix = f'【{phone}】'
            line = f"{prefix}{label}  {x['step']}"
            if r.get('error'):
                line += f"  —  {r['error']}"
            if r.get('msg'):
                line += f"  {r['msg']}"
            if r.get('countdown'):
                line += f"  （{r['countdown']}）"
            if r.get('code') is not None:
                line += f"  code={r.get('code')}"
            if r.get('written') is not None:
                line += f"  写入 {r.get('written')} / 跳过 {r.get('skipped')}"
            if r.get('range'):
                line += f"  定位{'在范围内' if r['range'].get('inside') else '在范围外'}"
            if r.get('note') and (r.get('blocked') or good):
                line += f"  ｜ {r['note']}"
            self.log(line, 'ok' if good else ('warn' if r.get('blocked') else 'fail'))

    # ------------------------------------------------ 动作
    def selected_room_id(self):
        """界面上当前选中的考场 roomId（从 tree 选中行取）。"""
        sel = self.tree.selection()
        if sel:
            idx = self.tree.index(sel[0])
            if idx < len(self.exams):
                return str(self.exams[idx].get('roomId'))
        return None

    def _acct_by_phone(self, phone):
        for a in self.accounts:
            if a['phone'] == phone:
                return a
        return None

    def base_payload(self):
        """当前「查看账号」的 payload：定位地图、自检等都用它（与界面显示一致）。

        没有查看账号时退回第一个勾选账号。所选考场 = 该账号自己的 acct_room，
        没有则用界面当前选中行 → 该账号列表里的进行中 → 第一个。
        """
        phone = self.view_acct_phone()
        a = self._acct_by_phone(phone) if phone else None
        if not a:
            a = self.cur_acct()
        if not a:
            return None
        p = {'phone': a['phone'], 'password': a['password']}
        rid = self.acct_room.get(a['phone']) or self.selected_room_id()
        if not rid:
            rid = self._auto_room_for(a['phone'])
        if rid:
            p['roomId'] = str(rid)
        return p

    def _auto_room_for(self, phone):
        """该账号自己的考场：已记录 → 该账号列表里的进行中 → 该账号列表第一个。

        该账号还没加载过考场列表时返回 None（绝不借用别的账号的考场）。
        """
        rid = self.acct_room.get(phone)
        if rid:
            return str(rid)
        ex = self.acct_exams.get(phone, [])
        for e in ex:
            if str(e.get('status')) == '1':
                return str(e.get('roomId'))
        if ex:
            return str(ex[0].get('roomId'))
        return None

    def skipped_accounts(self):
        """勾选了、但还没有自己考场（列表没加载）的账号。"""
        return [a['phone'] for a in self.selected_accts() if not self._auto_room_for(a['phone'])]

    def base_payloads(self):
        """所有勾选账号的 payload 列表（多账号批量）。每个账号用各自的考场；
        没有自己考场的账号（列表未加载）跳过，绝不借用别的账号的考场。"""
        out = []
        for a in self.selected_accts():
            rid = self._auto_room_for(a['phone'])
            if not rid:
                continue
            out.append({'phone': a['phone'], 'password': a['password'], 'roomId': rid})
        return out

    def need(self):
        p = self.base_payload()
        if not p:
            messagebox.showwarning('没有账号', '请先添加并勾选账号。', parent=self.root)
            return None
        if not p.get('roomId'):
            messagebox.showwarning('没有选中考场', '先点「刷新考场」，再在列表里点选一场考试。',
                                   parent=self.root)
            return None
        return p

    def need_multi(self):
        ps = self.base_payloads()
        if not ps:
            if self.selected_accts():
                messagebox.showwarning('还没有考场', '勾选的账号还没有考场：先点「刷新考场」加载各账号考场。',
                                       parent=self.root)
            else:
                messagebox.showwarning('没有账号', '请先添加并勾选账号。', parent=self.root)
            return None
        return ps

    def cur_room_id(self):
        p = self.base_payload()
        return p.get('roomId') if p else None

    def on_exam_selected(self):
        """选中某场考试：记下属于「查看账号」的选择，实时拉取该考场的定位范围。"""
        rid = self.selected_room_id()
        if not rid:
            self.range_info.config(text='')
            return
        phone = self.view_acct_phone()
        if phone and self.acct_room.get(phone) != str(rid):
            self.acct_room[phone] = str(rid)
            self.save_prefs_state()
        p = self.base_payload()
        if not p:
            return
        p['roomId'] = rid
        self._update_exam_map_label()
        cached = self.room_location.get(rid)
        if cached:
            self._show_room_range(cached)
        phone_now = self.view_acct_phone()
        loc = ((getattr(self, 'acct_loc', {}) or {}).get(phone_now) if phone_now else None) or self.room_loc.get(rid)
        if loc:
            who = self._acct_display(phone_now) if phone_now else ''
            self.loc_label.config(text=f"定位点（{who}）：{loc['lat']:.6f}, {loc['lng']:.6f}（GCJ-02，{loc.get('preset') or '自定义'}）")
        else:
            self.loc_label.config(text='定位点：未选择（默认「示例点」）')
        self._fetch_room_range(p)

    def _fetch_room_range(self, p, keep_all=False):
        """选中考场后静默拉取该考场范围。默认只保留最后一次请求的结果；
        keep_all=True（守护多考场预取）时按 roomId 缓存，不因 seq 过期丢弃。"""
        self._range_seq = getattr(self, '_range_seq', 0) + 1
        seq = self._range_seq
        def worker():
            try:
                r = run_runner({**p, 'action': 'select'}, timeout=60)
            except Exception as e:
                r = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            r = dict(r or {})
            r['_seq'] = seq
            r['_keep_all'] = bool(keep_all)
            self.q.put(('range', '考场范围', r))
        threading.Thread(target=worker, daemon=True).start()

    def _apply_room_select(self, r):
        """把 select 返回的定位配置缓存起来并显示。"""
        if isinstance(r, dict) and r.get('_seq') is not None and not r.get('_keep_all'):
            if r.get('_seq') != getattr(self, '_range_seq', 0):
                return  # 过期结果（用户又点了别的考场）
        if not r or not r.get('ok'):
            self.range_info.config(text='定位范围拉取失败：' + str((r or {}).get('error') or r.get('msg') or '未知'))
            return
        rid = str(r.get('roomId') or '')
        if not rid:
            return
        info = {
            'roomId': rid,
            'roomName': r.get('roomName') or '',
            'location': str(r.get('location')) == '1',
            'locationStr': r.get('locationStr') or '',
            'locationDistance': r.get('locationDistance'),
        }
        rect = geo_mod.parse_location_str(info['locationStr']) if geo_mod else None
        info['rect'] = rect
        info['points'] = (rect or {}).get('points') or []
        info['kind'] = (rect or {}).get('kind') or ''
        self.room_location[rid] = info
        self._show_room_range(info)
        self._update_exam_map_label()

    def _show_room_range(self, info):
        rect = info.get('rect')
        if rect:
            kind = info.get('kind') or ('rect' if len(rect.get('points') or []) == 2 else 'polygon')
            npts = len(rect.get('points') or [])
            self.range_info.config(
                text=f"定位范围（{kind}{f'·{npts}点' if npts > 2 else ''}）："
                     f"{rect['min_lng']:.6f},{rect['min_lat']:.6f} ~ "
                     f"{rect['max_lng']:.6f},{rect['max_lat']:.6f}"
                     + ('（本场启用定位校验）' if info.get('location') else '（本场未启用定位校验）'))
        else:
            self.range_info.config(text='该考场未配置定位范围（locationStr 为空）')

    def load_exams(self):
        ps = [{'phone': a['phone'], 'password': a['password']} for a in self.selected_accts()]
        if not ps:
            messagebox.showwarning('没有账号', '请先添加并勾选账号。', parent=self.root)
            return
        if self.running:
            self.busy_notice('考场列表')
            return

        def job():
            # 每个账号各自拉一份考场列表（服务端绑定账号，不共用）
            # 多账号并发，单个账号失败不影响其他账号
            results = {}
            def one(p):
                try:
                    results[p['phone']] = run_runner({**p, 'action': 'list'}, timeout=240)
                except Exception as e:
                    results[p['phone']] = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            threads = [threading.Thread(target=one, args=(p,), daemon=True) for p in ps]
            for t in threads: t.start()
            for t in threads: t.join()
            return results

        self._async_job(job, '考场列表')

    def check_exam(self):
        ps = self.need_multi()
        if not ps:
            return
        if self.running:
            self.busy_notice('考前自检')
            return
        def job():
            out = {}
            def one(p):
                try:
                    out[p['phone']] = run_runner({**p, 'action': 'check'}, timeout=240)
                except Exception as e:
                    out[p['phone']] = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
            threads = [threading.Thread(target=one, args=(p,), daemon=True) for p in ps]
            for t in threads: t.start()
            for t in threads: t.join()
            return out
        self._async_job(job, '考前自检')

    def _show_multi_check(self, results):
        for phone, r in (results or {}).items():
            self.log(f'===== 自检 {phone} =====', 'head')
            self.show_check(r)

    def open_account_exam_picker(self):
        """弹出「给每个账号指定考场」对话框：每行一个账号 + 它的考场下拉。"""
        if not self.accounts:
            messagebox.showwarning('没有账号', '请先添加账号。', parent=self.root)
            return
        if not any(ph in self.acct_exams for ph in (a['phone'] for a in self.accounts)):
            messagebox.showwarning('还没拉考场', '先点「刷新考场」拉取各账号的考场列表。', parent=self.root)
            return
        AccountExamPicker(self)

    def open_acct_loc_picker(self):
        """弹窗：给每个账号各自选择定位预设（PRESETS 里的预设点 …），保存到 acct_loc.json。"""
        if not self.accounts:
            messagebox.showwarning('没有账号', '请先添加账号。', parent=self.root)
            return
        if geo_mod is None:
            messagebox.showerror('缺少组件', 'geo 模块未加载', parent=self.root)
            return
        AcctLocPicker(self)

    def choose_location(self):
        p = self.need()
        if not p:
            return
        if MapView is None or geo_mod is None:
            messagebox.showerror('缺少组件', '地图组件或 geo 模块未加载（gui/map_widget.py）', parent=self.root)
            return
        LocationDialog(self, p.get('roomId'), self._on_location_chosen, phone=p.get('phone'))

    def on_face_verify_toggle(self):
        ph = self.view_acct_phone()
        if ph:
            self.face_verify_by_acct[ph] = bool(self.face_verify_var.get())
            self.save_prefs_state()

    def choose_face_image(self):
        from tkinter import filedialog
        path = filedialog.askopenfilename(
            parent=self.root, title='选择人脸照片',
            filetypes=[('图片', '*.jpg *.jpeg *.png *.bmp'), ('所有文件', '*.*')])
        if not path:
            return
        self.face_image = path
        ph = self.view_acct_phone()
        if ph:
            self.face_image_by_acct[ph] = path
            self.save_prefs_state()
        self.face_label.config(text='已选照片：' + os.path.basename(path) + '（勾选「服务器人脸检测」才走照片验证）')
        self.log(f'已选择人脸照片（{ph or "当前账号"}）：' + os.path.basename(path), 'ok')

    def _on_location_chosen(self, loc):
        rid = self.cur_room_id()
        phone = (loc.get('phone') if isinstance(loc, dict) else None) or self.view_acct_phone()
        self.loc = loc
        # 账号自己的选点只写进 acct_loc，不覆盖考场级 room_loc（其他账号还要用默认）
        if phone:
            self.acct_loc = getattr(self, 'acct_loc', {}) or {}
            self.acct_loc[str(phone)] = {'lat': loc['lat'], 'lng': loc['lng'],
                                          'inputCoord': loc.get('inputCoord', 'gcj'),
                                          'preset': loc.get('preset') or '',
                                          'force': bool(loc.get('force'))}
            try:
                json.dump(self.acct_loc, open(ACCT_LOC_FILE, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            except Exception as e:
                self.log(f'写入 acct_loc.json 失败：{e}', 'warn')
        self.save_prefs_state()
        self.cur_loc = loc
        who = self._acct_display(phone) if phone else ''
        self.loc_label.config(text=f"定位点（{who}）：{loc['lat']:.6f}, {loc['lng']:.6f}（GCJ-02）")
        self.log(f"已为 {who} 考场 {rid} 选定定位点 {loc['lat']:.6f}, {loc['lng']:.6f}（GCJ-02，{loc.get('preset') or '自定义'}）"
                 + ('，将强制上报' if loc.get('force') else ''), 'ok')

    def _loc_args(self, rid=None, phone=None):
        """把给定考场（默认当前选中）的选点转成 runner 的 action=location 参数。
        若该账号在 acct_loc.json 里有自己的选点，优先用它；
        否则回退到 room_loc[roomId]。"""
        rid = str(rid or self.cur_room_id() or '')
        loc = None
        if phone:
            loc = getattr(self, 'acct_loc', {}).get(str(phone))
        if not loc:
            loc = self.room_loc.get(rid)
        if not loc:
            return {}
        args = {'lat': loc['lat'], 'lng': loc['lng'],
                'inputCoord': 'gcj', 'preset': loc.get('preset') or '',
                'geocode': True}
        if loc.get('force'):
            args['force'] = True
        return args

    def run_steps(self):
        ps = self.need_multi()
        if not ps:
            return
        steps = [{'action': a, 'desc': d} for a, d, _ in STEP_DEF if self.step_vars[a].get()]
        if not steps:
            messagebox.showwarning('没有步骤', '请至少选中一个步骤。', parent=self.root)
            return
        if any(s['action'] == 'submit' for s in steps):
            if not messagebox.askyesno('确认交卷',
                                       f'流程包含「交卷」，会为已勾选的 {len(ps)} 个账号真正提交试卷。继续吗？',
                                       parent=self.root):
                return
        skipped = self.skipped_accounts()
        if skipped:
            self.log('以下账号还没有自己的考场，本次跳过：' + '、'.join(skipped), 'warn')
        if self.running:
            self.busy_notice('执行步骤')
            return
        if self.guard_on:
            messagebox.showinfo('守护运行中',
                                '守护正在后台轮询（每 8 秒）。先点「停止守护」再执行步骤，'
                                '避免同一账号被两个线程同时调用触发限流。',
                                parent=self.root)
            return

        face_map = dict(getattr(self, 'face_image_by_acct', {}) or {})
        verify_map = dict(getattr(self, 'face_verify_by_acct', {}) or {})

        total_steps = len(steps)
        parallel = getattr(self, 'parallel_accts_var', None)
        use_parallel = bool(parallel.get()) if parallel is not None else True
        done_accounts = {'n': 0}
        done_lock = threading.Lock()

        def run_one(ai, p):
            """一个账号跑完整套步骤，返回它自己的结果列表。"""
            out = []
            for i, st in enumerate(steps):
                payload = dict(p); payload.update(st); payload['action'] = st['action']
                if st['action'] == 'location':
                    la = self._loc_args(p.get('roomId'), p.get('phone'))
                    if la:
                        payload.update(la)
                if st['action'] == 'answer':
                    payload['llmWorkers'] = 3   # 并发问 LLM（写答案仍串行）
                if st['action'] == 'face':
                    img = face_map.get(p['phone']) or ''
                    if img:
                        payload['faceImage'] = img
                    payload['faceVerify'] = bool(verify_map.get(p['phone'], False))
                try:
                    r = run_runner(payload, timeout=420)
                except Exception as e:
                    r = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
                out.append({'phone': p['phone'], 'step': st['desc'], 'action': st['action'], 'result': r})
                with done_lock:
                    finished = done_accounts['n']
                frac = (finished * total_steps + i + 1) / (len(ps) * total_steps)
                self.q.put(('tick', f'{p["phone"]} {i+1}/{total_steps} {st["desc"]}', frac))
                if not r.get('ok') and st['action'] != 'submit':
                    break
            with done_lock:
                done_accounts['n'] += 1
            return out

        def job():
            if len(ps) <= 1 or not use_parallel:
                # 单账号 或 串行模式：按勾选顺序逐个跑
                all_out = []
                for ai, p in enumerate(ps):
                    all_out.extend(run_one(ai, p))
                return all_out
            # 多账号并行：每个账号一个线程，互相不等待；
            # 错峰 0.4 秒起跑，避免所有账号同一刻砸同一域名触发限流/超时
            results = [None] * len(ps)
            def worker(ai, p):
                try:
                    results[ai] = run_one(ai, p)
                except Exception as e:
                    results[ai] = [{'phone': p['phone'], 'step': '异常', 'action': 'error',
                                    'result': {'ok': False, 'error': f'{type(e).__name__}: {e}'}}]
            threads = []
            for ai, p in enumerate(ps):
                def start(ai=ai, p=p):
                    time.sleep(ai * 0.4)
                    worker(ai, p)
                t = threading.Thread(target=start, daemon=True)
                t.start()
                threads.append(t)
            for t in threads: t.join()
            all_out = []
            for r in results: all_out.extend(r or [])
            return all_out

        self.running = True
        self.progress['value'] = 0
        self.set_status('执行中…', ACCENT)
        self._pending_recover = {}
        def worker():
            try:
                all_out = job()
                self.q.put(('flowdone', '', all_out))
                # 流程跑完：失败的账号放进待补跑队列，后台接着重试
                self._collect_failed_for_recover(ps, steps, all_out)
            except Exception as e:
                self.q.put(('error', '流程', f'{type(e).__name__}: {e}'))
        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------ 断线补跑（失败的账号不丢）
    def _collect_failed_for_recover(self, ps, steps, results):
        """流程结束后挑出失败账号：算出它还剩哪些步骤，排队后台补跑。"""
        if any(s['action'] == 'submit' for s in steps):
            return  # 含交卷的流程不自动补跑，交卷由人确认
        by_phone = {}
        for x in results or []:
            by_phone.setdefault(x.get('phone'), []).append(x)
        step_actions = [s['action'] for s in steps]
        pmap = {p['phone']: p for p in ps}
        for phone, items in by_phone.items():
            fail_row = None
            for x in items:
                r = x.get('result') or {}
                if not r.get('ok') and not r.get('blocked') and x.get('action') != 'submit':
                    fail_row = x
                    break
            if not fail_row:
                continue
            p = pmap.get(phone)
            if not p:
                continue
            try:
                start_i = step_actions.index(fail_row.get('action'))
            except ValueError:
                start_i = 0
            remain = steps[start_i:]
            self._pending_recover[phone] = {'p': dict(p), 'steps': remain}
        pending = list(self._pending_recover.keys())
        if pending:
            self.q.put(('guard', '', f"以下账号有失败步骤，已排队后台补跑：{'、'.join(pending)}（网络恢复后自动续跑）"))
            self._ensure_recover_thread()

    def _ensure_recover_thread(self):
        if getattr(self, 'recover_thread', None) and self.recover_thread.is_alive():
            return
        if self.guard_on:
            return   # 守护已经在轮询所有账号，不重复起
        self.recover_stop_evt = threading.Event()
        self.recover_thread = threading.Thread(target=self._recover_loop, daemon=True)
        self.recover_thread.start()

    def _recover_loop(self):
        """后台补跑队列：每轮挑每个失败账号剩余的步骤重试，成功就移除。"""
        round_i = 0
        while not self.recover_stop_evt.is_set():
            wait = 1
            if self.guard_on:
                # 守护接手：退出补跑线程，避免同账号被两路调用
                return
            if self._pending_recover:
                round_i += 1
                wait = min(15 + round_i * 5, 60)   # 越往后等越久，别死磕
                for phone in list(self._pending_recover.keys()):
                    if self.recover_stop_evt.is_set() or self.guard_on:
                        return
                    jobitem = self._pending_recover.get(phone)
                    if not jobitem:
                        continue
                    p, remain = jobitem['p'], list(jobitem['steps'])
                    if not p.get('roomId'):
                        self._pending_recover.pop(phone, None)
                        continue
                    done_actions = []
                    blocked_now = False
                    for st in remain:
                        if self.recover_stop_evt.is_set() or self.guard_on:
                            return
                        payload = dict(p); payload.update(st); payload['action'] = st['action']
                        if st['action'] == 'location':
                            la = self._loc_args(p.get('roomId'), p.get('phone'))
                            if la:
                                payload.update(la)
                        if st['action'] == 'face':
                            img = self.face_image_by_acct.get(phone, '')
                            if img:
                                payload['faceImage'] = img
                            payload['faceVerify'] = bool(self.face_verify_by_acct.get(phone, False))
                        try:
                            r = run_runner(payload, timeout=420)
                        except Exception as e:
                            r = {'ok': False, 'error': f'{type(e).__name__}: {e}'}
                        self.q.put(('guard', '', f'[{phone}] 补跑 {st["desc"]}：{"通过" if r.get("ok") else "失败 " + str(r.get("error") or r.get("msg"))[:80]}'))
                        if not r.get('ok'):
                            if r.get('blocked'):
                                # 被业务规则拦住（未开考/已结束）：整号退出补跑，等下次手动
                                blocked_now = True
                            break
                        done_actions.append(st['action'])
                        time.sleep(0.3)
                    remain = [s for s in remain if s['action'] not in done_actions]
                    if blocked_now:
                        self._pending_recover.pop(phone, None)
                        self.q.put(('guard', '', f'[{phone}] 被业务规则拦住，移出补跑队列'))
                    elif not remain:
                        self._pending_recover.pop(phone, None)
                        self.q.put(('guard', '', f'[{phone}] 断线补跑完成'))
                    else:
                        self._pending_recover[phone]['steps'] = remain
                if not self._pending_recover:
                    self.q.put(('guard', '', '断线补跑队列已清空'))
                    return
            self.recover_stop_evt.wait(wait if self._pending_recover else 1)
            if not self._pending_recover:
                return

    # ------------------------------------------------ 守护：应对考试中的随机抽检
    def _auto_guard_on_start(self):
        """读 autostart_guard.json：{"enabled": true, "phones": [...]}
        把 phones 里的账号勾上并把 acct_room 设为该考场 → 自动开启守护（默认开考时间自动开考+自动答题）。"""
        if not os.path.exists(AUTO_GUARD_FILE):
            return
        try:
            cfg = json.load(open(AUTO_GUARD_FILE, encoding='utf-8'))
        except Exception as e:
            self.log(f'autostart_guard.json 读取失败：{e}', 'warn'); return
        if not isinstance(cfg, dict) or not cfg.get('enabled'):
            return
        phones = [str(x) for x in (cfg.get('phones') or [])]
        room = str(cfg.get('room') or '')
        if not phones:
            phones = [a['phone'] for a in self.accounts if a.get('phone') in (getattr(self, 'acct_room', {}) or {})]
        # 勾选：只勾 phones 里的
        for ph, v in (getattr(self, 'acct_vars', {}) or {}).items():
            try:
                v.set(str(ph) in phones)
            except Exception:
                pass
        # 保证 acct_room
        if room:
            self.acct_room = getattr(self, 'acct_room', {}) or {}
            for ph in phones:
                self.acct_room[ph] = room
            self.save_prefs_state()
        self._update_exam_map_label()
        self.on_view_acct()
        self.auto_start_var.set(True)
        self.auto_answer_var.set(True)
        # 先静默拉一次该考场的定位范围（ram_location 需要 location 标志才会续报定位）
        try:
            # 每个账号各自的考场都预取一次范围（后续定位续报要用 room_location[rid].location）
            seen_rid = set()
            for a in self.accounts:
                if a['phone'] not in phones:
                    continue
                rid = self.acct_room.get(a['phone'])
                if not rid or rid in seen_rid:
                    continue
                seen_rid.add(rid)
                self._fetch_room_range({'phone': a['phone'], 'password': a.get('password', ''), 'roomId': rid}, keep_all=True)
        except Exception as e:
            self.log(f'预取考场范围失败（可忽略，稍后自动重试）：{e}', 'warn')
        self.log(f'启动自动守护：{len(phones)} 个账号 → 考场 {room or "各自已选"}（到点自动开考 + 开考后自动答题）', 'head')
        self.root.after(2500, self.toggle_guard)

    def toggle_guard(self):
        if self.guard_on:
            self.guard_on = False
            self.guard_stop_evt.set()
            self.guard_btn.config(text='● 开启守护')
            self.set_status('就绪', GREEN)
            self.log('守护已停止。', 'warn')
            return
        ps = self.need_multi()
        if not ps:
            return
        if self.running:
            self.busy_notice('开启守护')
            return
        self.guard_on = True
        self._guard_done = {}
        self._guard_stall = {}
        self._guard_stall_cnt = {}
        self._guard_cd_seen = {}
        self._guard_started_seen = {}
        self.guard_stop_evt = threading.Event()   # 每次新开一个，旧线程的 stop_evt 永不再清
        self.guard_btn.config(text='■ 停止守护')
        self.set_status('守护中', ACCENT)
        auto_txt = '，到点自动开考（承诺→人脸→开考→答题）' if self.auto_start_var.get() else '（自动开考关闭）'
        self.log(f'守护已开启（{len(ps)} 个账号）：后台每约 8 秒复查一次考场状态，自动续报定位、人脸、承诺、抓拍与心跳{auto_txt}；题目全部答完即停止对该账号发请求。', 'head')
        self._guard_phones = {p.get('phone') for p in ps if p.get('phone')}
        self._ensure_status_rows([p.get('phone') for p in ps if p.get('phone')])
        # 主线程快照 tkinter 变量（后台线程不可读 Tk 变量）
        self._guard_snap_auto_start = bool(self.auto_start_var.get())
        self._guard_snap_auto_answer = bool(self.auto_answer_var.get())
        self.guard_thread = threading.Thread(target=self._guard_loop, args=(ps,), daemon=True)
        self.guard_thread.start()
        n = len(self.selected_accts())
        if n > 1:
            self.log(f'守护已开启：{n} 个账号依次轮询。', 'head')

    def _guard_once(self, base):
        """一次守护周期：复查 + 按开关自动续报；到点自动开考（承诺→人脸→开考）。"""
        q = self.q
        phone = base.get('phone') or ''
        prefix = f'[{phone}] ' if base.get('_multi') else ''
        def post(msg):
            q.put(('guard', '', time.strftime('%H:%M:%S') + '  ' + prefix + msg))
        def setst(text, pct=0, color=None):
            q.put(('acct', phone, (text, pct, color)))
        # 0) 安全校验：这个 roomId 必须是该账号自己列表里的考场，否则不碰
        rid0 = str(base.get('roomId') or '')
        own = [str(e.get('roomId')) for e in self.acct_exams.get(phone, [])]
        if own and rid0 and rid0 not in own:
            post(f"该账号已不包含考场 {rid0}（可能换了考场），请重新「刷新考场」")
            return
        # 自动开考开关（线程里不碰 tkinter 变量：用 _guard_loop 快照的 base['_auto_start']）
        want_auto = bool(base.get('_auto_start'))
        auto_answer = bool(base.get('_auto_answer'))
        # 已答完全部题目 → 不再发任何请求（避免干扰客户手机端正常登录/作答）
        if getattr(self, '_guard_done', {}).get(phone):
            return
        # 1) 复查考场状态（do_status 在 open 时会调 exam_start → 相当于“到点开考”）
        st = run_runner({**base, 'action': 'status'}, timeout=90)
        if not st.get('ok'):
            post(f"状态复查失败：{st.get('error') or st.get('msg')}")
            return
        # 全部答完（已开考且服务端已存答案数 >= 总题数）→ 收工，停止轮询
        if st.get('allAnswered'):
            self._guard_done = getattr(self, '_guard_done', {})
            self._guard_done[phone] = True
            post(f"全部题目已答完（{st.get('filledAnswers')}/{st.get('totalQuestions')}），守护停止对该账号发请求，不再干扰其他端登录")
            setst(f"✅ 已答完 {st.get('filledAnswers')}/{st.get('totalQuestions')}", 100, GREEN)
            self.q.put(('guard_done', phone, ''))
            return
        if st.get('phase') == 'before':
            # 未开考：提示倒计时（变化才打一行）；到点前先预签承诺/预报名人脸
            cd = st.get('countdown') or ''
            seen = getattr(self, '_guard_cd_seen', None)
            if seen is None:
                seen = {}; self._guard_cd_seen = seen
            if seen.get(phone) != cd:
                seen[phone] = cd
                post(f"考试未开始：{cd}（{st.get('note') or ''}）")
            setst('等待开考 ' + (cd or ''), 0, TEXT2)
            if want_auto:
                face_b = str(st.get('faceState'))
                promise_b = str(st.get('promiseState'))
                if promise_b != '1':
                    r = run_runner({**base, 'action': 'promise'}, timeout=90)
                    post(f"自动开考·预签承诺：{'成功' if r.get('ok') else '失败 ' + str(r.get('error') or r.get('msg'))}")
                if face_b != '1':
                    fp = {**base, 'action': 'face'}
                    if base.get('_face_image'):
                        fp['faceImage'] = base['_face_image']
                    fp['faceVerify'] = bool(base.get('_face_verify'))
                    r = run_runner(fp, timeout=120)
                    post(f"自动开考·预报名人脸：{'成功' if r.get('ok') else '失败 ' + str(r.get('error') or r.get('note'))}")
            return
        seen = getattr(self, '_guard_cd_seen', None)
        if seen is not None:
            seen.pop(phone, None)
        if st.get('phase') == 'after':
            post('考试已结束，守护无事可做')
            return
        face = str(st.get('faceState'))
        promise = str(st.get('promiseState'))
        left = st.get('leftMinutes')
        # 2) 到点自动开考：窗口已开 → 承诺 → 人脸 → 开考 →（可选）自动答题
        if want_auto:
            started_now = False
            setst('开考准备…', 3, ACCENT)
            # do_status 在 phase=open 时会调 exam_start；这里再显式确认开考（幂等）
            if not st.get('examStarted'):
                if promise != '1':
                    r = run_runner({**base, 'action': 'promise'}, timeout=90)
                    post(f"自动开考·承诺：{'成功' if r.get('ok') else '失败 ' + str(r.get('error') or r.get('msg'))}")
                if face != '1':
                    fp = {**base, 'action': 'face'}
                    if base.get('_face_image'):
                        fp['faceImage'] = base['_face_image']
                    fp['faceVerify'] = bool(base.get('_face_verify'))
                    r = run_runner(fp, timeout=120)
                    post(f"自动开考·人脸：{'成功' if r.get('ok') else '失败 ' + str(r.get('error') or r.get('note'))}")
                r = run_runner({**base, 'action': 'start'}, timeout=90)
                if r.get('ok'):
                    started_now = True
                    post(f"自动开考成功：已开考（剩余 {r.get('leftMinutes')} 分钟）")
                else:
                    post(f"自动开考失败：{r.get('error') or r.get('msg') or r.get('note') or '未知原因'}")
            else:
                # 已开考：只在首次（状态变化）时提示一次，避免每 8 秒刷屏
                seen2 = getattr(self, '_guard_started_seen', None)
                if seen2 is None:
                    seen2 = {}; self._guard_started_seen = seen2
                if not seen2.get(phone):
                    seen2[phone] = True
                    post(f"自动开考：已开考（剩余 {left} 分钟）")
            # 已开考且勾了自动答题：没答完就继续答（断点续跑，已存的题跳过）
            if want_auto and auto_answer:
                ar = run_runner({**base, 'action': 'answer', 'useLlm': False, 'interval': 0.3}, timeout=420)
                if ar.get('ok'):
                    total_q = st.get('totalQuestions') or 0
                    saved_n = ar.get('savedOnServer') or 0
                    post(f"自动答题：写入 {ar.get('written')} 题，服务端已存 {saved_n}/{total_q or '?'} 题")
                    pct = (saved_n / total_q * 100.0) if total_q else 0
                    setst(f"答题中 {saved_n}/{total_q or '?'}", pct, ACCENT)
                    if total_q and saved_n >= total_q:
                        self._guard_done = getattr(self, '_guard_done', {})
                        self._guard_done[phone] = True
                        self._guard_stall.pop(phone, None)
                        post(f"全部题目已答完（{saved_n}/{total_q}），守护停止对该账号发请求，不再干扰其他端登录")
                        setst(f"✅ 已答完 {saved_n}/{total_q}", 100, GREEN)
                        self.q.put(('guard_done', phone, ''))
                        return
                    # 无进展保护：连续 3 轮答案数没涨 → 有题实在答不了，停止重试，避免一直打扰服务器
                    prev_n = self._guard_stall.get(phone)
                    if prev_n is None or saved_n > prev_n:
                        self._guard_stall[phone] = saved_n
                        stall = 0
                    else:
                        stall = getattr(self, '_guard_stall_cnt', {}).get(phone, 0) + 1
                    self._guard_stall_cnt = getattr(self, '_guard_stall_cnt', {}) or {}
                    self._guard_stall_cnt[phone] = stall
                    if stall >= 3:
                        self._guard_done[phone] = True
                        post(f"仍有 {total_q - saved_n} 题答不上（连续 3 轮无进展），停止对该账号的请求；剩余题目请人工处理")
                        self.q.put(('guard_done', phone, ''))
                        return
                    post(f'还没答完，下一轮继续补答（断点续跑，已存 {saved_n}/{total_q}）')
                else:
                    post(f"自动答题失败：{ar.get('error') or ar.get('note') or '未知'}；下一轮继续重试")
            # 已开考 → 走后续承诺/人脸/定位/心跳续报
        # 3) 承诺未签 → 自动补签
        if promise != '1':
            r = run_runner({**base, 'action': 'promise'}, timeout=90)
            post(f"承诺未签，自动补签：{'成功' if r.get('ok') else '失败 ' + str(r.get('error'))}")
        # 4) 人脸未过 → 自动续报 face_compare
        if face != '1':
            fp = {**base, 'action': 'face'}
            if base.get('_face_image'):
                fp['faceImage'] = base['_face_image']
            fp['faceVerify'] = bool(base.get('_face_verify'))
            r = run_runner(fp, timeout=120)
            if r.get('ok'):
                post(f"人脸未通过，已上报（{'照片验证' if fp['faceVerify'] else '无照片绕过'}）")
            else:
                post('人脸未通过，自动续报：' + str(r.get('error') or r.get('note') or '失败'))
        # 5) 定位：本场启用定位校验时，按当前选点续报（geocode 刷新地址文本）
        rid = base.get('roomId')
        info = self.room_location.get(str(rid)) if hasattr(self, 'room_location') else None
        if info and info.get('location'):
            args = self._loc_args(str(rid), phone)
            payload = {**base, 'action': 'location', 'geocode': True}
            payload.update(args or {})
            r = run_runner(payload, timeout=90)
            post(f"定位续报：{'成功' if r.get('ok') else '失败 ' + str(r.get('error') or r.get('msg'))}")
        # 6) 开考后：抓拍开关开启时上报 face_capture 心跳
        conf = self.room_location.get(str(rid)) or {}
        if left is not None and left > 0 and str(conf.get('capture')) == '1':
            r = run_runner({**base, 'action': 'userlog', 'actionType': 'face_capture',
                            'status': 0, 'content': ''}, timeout=90)
            post(f"抓拍日志：{'已上报' if r.get('ok') else '失败 ' + str(r.get('error'))}")
        # 7) 心跳：screen_in 表示仍在考试界面
        run_runner({**base, 'action': 'userlog', 'actionType': 'screen_in',
                    'status': 0, 'content': ''}, timeout=60)
        post(f"守护周期完成（剩余 {left} 分钟）")

    def _guard_loop(self, bases):
        if isinstance(bases, dict):
            bases = [bases]
        # 线程里不碰 tkinter 变量：提前快照 是否多账号 + 每账号的人脸设置
        multi = len(bases) > 1
        face_map = dict(getattr(self, 'face_image_by_acct', {}) or {})
        verify_map = dict(getattr(self, 'face_verify_by_acct', {}) or {})
        auto_ans = bool(getattr(self, '_guard_snap_auto_answer', False))
        auto_start_on = bool(getattr(self, '_guard_snap_auto_start', False))
        for b in bases:
            ph = b.get('phone')
            b['_multi'] = multi
            b['_face_image'] = face_map.get(ph, '')
            b['_face_verify'] = bool(verify_map.get(ph, False))
            b['_auto_answer'] = auto_ans
            b['_auto_start'] = auto_start_on
        # 每个账号一条独立线程：某个账号网络卡住/报错，不会拖住其他账号
        def acct_worker(base):
            ph = base.get('phone', '')
            fail_streak = 0
            while self.guard_on and not self.guard_stop_evt.is_set():
                try:
                    self._guard_once(base)
                    if fail_streak:
                        self.q.put(('guard', '', f'[{ph}] 网络恢复，守护继续'))
                    fail_streak = 0
                except Exception as e:
                    fail_streak += 1
                    self.q.put(('guard', '', f'守护异常（{ph}，连续第 {fail_streak} 次）：{type(e).__name__}: {e}'))
                if getattr(self, '_guard_done', {}).get(ph):
                    break
                # 连续失败时单账号自己拉长间隔，其他账号照常
                wait = 8 if fail_streak == 0 else min(8 + fail_streak * 4, 40)
                self.guard_stop_evt.wait(wait)

        threads = [threading.Thread(target=acct_worker, args=(b,), daemon=True) for b in bases]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

    def quick_run(self):
        for a, _, _ in STEP_DEF:
            self.step_vars[a].set(a in ('promise', 'location', 'face', 'start', 'answer'))
        for t in self.step_toggles:
            t.draw()
        self.run_steps()


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
