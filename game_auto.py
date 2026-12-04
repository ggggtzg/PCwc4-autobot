# -*- coding: utf-8 -*-
"""
世界征服者4 自动辅助脚本（内容区比例版 v12.2）
纯 Python 标准库实现，无需安装任何第三方库。

核心：所有图标位置用「游戏画面内容区」的比例定位，而不是窗口比例。
  游戏画面内容区固定 16:10，窗口会带黑边/标题栏且比例会变；
  脚本每轮先用色差法从屏幕中找出内容区矩形，再按比例换算图标坐标。

逻辑：
  每轮立即检测红勾，出现就点掉（中下方窄竖条）；
  然后优先判定右下角沙漏图形、再判定左下角快进图形，命中就点其中心；
  两者图形都没有时用 F2/F3 校准点（严格交替），再没有则等待后中止。
  沙漏/快进底板半透明，颜色随背景变化，所以只比较图形亮度和形状。

暂停/恢复：
  - 用户移动鼠标 -> 脚本立刻暂停
  - F1 -> 暂停时恢复；运行时完全退出
  - F2 -> 把鼠标当前位置设为快进坐标并保存（按内容区比例）
  - F3 -> 把鼠标当前位置设为沙漏坐标并保存（按内容区比例）
  - F4 -> 把鼠标当前位置设为红叉坐标并保存（按内容区比例）

运行：双击桌面「世界征服者4自动脚本」快捷方式，或 game_auto.exe
"""
import atexit
import ctypes
import json
import os
import sys
import threading
import time
from ctypes import wintypes, byref

# 让打包后的 exe 直接双击也能正常显示中文（不必先 chcp）
try:
    ctypes.windll.kernel32.SetConsoleOutputCP(65001)
except Exception:
    pass
try:
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')
except Exception:
    pass

# 关键：声明 DPI 感知，否则 2.5K 屏会被虚拟成 1707x1067，坐标错乱
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(2)   # PER_MONITOR_AWARE_V2
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

user32 = ctypes.windll.user32
gdi32 = ctypes.windll.gdi32

SW_MAXIMIZE = 3
SW_RESTORE = 9
VK_F1, VK_F2, VK_F3, VK_F4 = 0x70, 0x71, 0x72, 0x73
VK_LBUTTON = 0x01
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEUP = 0x0040

# PyInstaller 打包后 __file__ 指向临时解压目录，配置和调试文件要放 exe 旁边
if getattr(sys, 'frozen', False):
    HERE = os.path.dirname(sys.executable)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "game_auto_config.json")

# ---------------------------------------------------------------- 内容区比例常量
# 以下比例都是相对「游戏画面内容区」(16:10)，由实测换算得到：
# 图形按钮检测（v12）：沙漏/快进底板都是半透明的，颜色会随背景变化，
# 所以不再用「深蓝黑」「固定深色占比」这类绝对颜色判据。改为：
#   1) 在内容区固定角落找中性白/灰连通图形；
#   2) 只要求图形比它周围底色明显亮（相对对比度），不要求底色是某个颜色；
#   3) 归一化成 24x24 与实拍图形模板做 Dice 匹配；
#   4) 命中后点图形自身中心。
GLYPH_WHITE_MIN = 70               # 白色/灰色像素阈值（半透明图形常被压暗）
GLYPH_WHITE_COLOR_MAX_DIFF = 55    # 白/灰：三通道差不能太大
GLYPH_BG_MIN_CONTRAST = 18         # 图形平均亮度 - 周围底色平均亮度 的下限
GLYPH_TEMPLATE_N = 24

HOURGLASS_SEARCH_BOX = (0.86, 0.84, 1.01, 1.00)  # 右下按钮区（上界放宽防截断）
HOURGLASS_MIN_PIXELS_RATIO = 0.00006
HOURGLASS_BOX_W_RATIO = (0.010, 0.060)
HOURGLASS_BOX_H_RATIO = (0.015, 0.095)
HOURGLASS_ASPECT_RANGE = (0.55, 1.85)
HOURGLASS_MATCH_MIN = 0.68

# 沙漏图形模板（24x24，实拍提取，#=白色图形）。
HOURGLASS_TEMPLATE = """
...........#............
..........##............
.........####...........
........#####...........
.......######...........
......########..........
.....#####..##..........
....#####...##..........
...#####....##..........
..####......##..........
..####.....##...........
.#####.....#########....
..##.##################.
......###...##.....#####
............##.....#####
...........##.....######
...........##....######.
...........##...######..
...........##..######...
............########....
.............######.....
............######......
............####........
..............#.........
"""

# 快进（左下角白底黑框 + 白色三箭头>>>）图形模板。
# 用户明确：快进键和握手键永远都在左下角。
# 之前误把快进框移到右下角导致识别不到，现恢复左下区域。
# 快进实际在内容区 x≈0.16 y≈0.93，握手在其更左侧或同区域。
FASTFORWARD_SEARCH_BOX = (0.00, 0.84, 0.25, 1.00)  # 左下按钮区（上界放宽防截断；形状判据区分握手）
FASTFORWARD_MIN_PIXELS_RATIO = 0.00006
FASTFORWARD_BOX_W_RATIO = (0.010, 0.12)
FASTFORWARD_BOX_H_RATIO = (0.012, 0.12)
FASTFORWARD_ASPECT_RANGE = (1.10, 3.20)
FASTFORWARD_MATCH_MIN = 0.85  # 真快进0.94/0.93；0.62~0.76是误检，必须过滤

FASTFORWARD_TEMPLATE = """
............#...........
##..........##..........
###.........###.........
####........###.........
####........####........
######......######......
#######.....#######.....
########....########....
#########...########....
##########..#########...
###########.###########.
########################
########################
########################
########################
##########..##########..
#########...#########...
#########...########....
########....#######.....
#######.....#######.....
#####.......#####.......
####........####........
###.........###.........
##..........##..........
"""


def _template_bits(s):
    return [1 if c == '#' else 0 for c in s.replace('\n', '')]


HOURGLASS_TEMPLATE_BITS = _template_bits(HOURGLASS_TEMPLATE)
HOURGLASS_TEMPLATE_COUNT = sum(HOURGLASS_TEMPLATE_BITS)
FASTFORWARD_TEMPLATE_BITS = _template_bits(FASTFORWARD_TEMPLATE)
FASTFORWARD_TEMPLATE_COUNT = sum(FASTFORWARD_TEMPLATE_BITS)
WAIJIAO_TW, WAIJIAO_TH = 30, 18

# 红勾区域（相对内容区）—— 红勾只出现在画面左侧到中间，绝不会在偏右处；
# 右侧的红色是地图单位/占领区，必须排除，否则会误检。
# 上下范围放宽（弹窗可能偏上或偏下），靠颜色+尺寸+填充率筛选防误检。
RED_ZONE_X = (0.20, 0.62)
RED_ZONE_Y = (0.25, 1.00)

# 红勾识别参数：半透明红勾 G/B 可能到 60~70，放宽但要保证 R 明显占优
RED_R_MIN = 125
RED_R_MAX = 255
RED_GB_MAX = 75
RED_R_DOMINANCE = 55          # r - max(g,b) 下限，排除橙色/地图杂色
# 尺寸/像素阈值按「内容区」比例定，窗口缩小时红勾按钮变小也能识别
# 实测最大化内容区2368x1480时按钮约214x60 -> 占比 0.090 x 0.041
RED_PIXELS_RATIO = 0.00006
RED_BOX_W_RATIO = (0.045, 0.24)
RED_BOX_H_RATIO = (0.018, 0.15)
MIN_FILL_RATIO = 0.45
# 真红勾按钮里有白色对勾；地图红褐色地形块没有白色。白色占比低于此值判为地形误检。
RED_WHITE_MIN_RATIO = 0.008   # 实测白勾占比约1.4%，阈值取0.8%留余量；地形无白色故能排除

# 点沙漏后弹出的“结束当前回合”确认框：红勾是亮红按钮+白色对勾，
# 有时落在内容区检测之外，单独用屏幕中央区域兜底识别。
MODAL_RED_ZONE_X = (0.20, 0.62)   # 同样排除画面右侧（地图红色），红勾只在左侧到中间
MODAL_RED_ZONE_Y = (0.30, 0.80)
MODAL_RED_R_MIN = 170
MODAL_RED_GB_MAX = 70
MODAL_RED_DOMINANCE = 110
MODAL_BOX_W_RATIO = (0.03, 0.20)
MODAL_BOX_H_RATIO = (0.012, 0.10)
MODAL_MIN_FILL = 0.45
MODAL_WHITE_RATIO = 0.005   # 白色对勾只占按钮约1.4%，不能设太高
MODAL_RED_TIMEOUT = 5.0

CHECK_INTERVAL = 0     # 其他循环间隔全部去掉（全速轮询）
MIN_CLICK_INTERVAL = 0.0  # 普通点击（红勾/红叉）不等待，能快就快
ACTION_CLICK_GAP = 0.3    # 沙漏/快进最低点击间隔0.3秒
SAME_KIND_WINDOW = 0.4    # 连点判定窗口：两次同种点击间隔<=0.4秒才算连点
_last_click_time = 0.0    # 上一次点击的时间戳
FIRST_RED_WAIT = 0.1   # 启动后等首个红勾的最长时间（秒），超时改为点沙漏


def tick():
    """每轮统一节流（间隔已设为0，不做实际等待）。"""
    if CHECK_INTERVAL > 0:
        time.sleep(CHECK_INTERVAL)

VIEW_ASPECT = 1.6          # 游戏画面内容区固定比例


class RECT(ctypes.Structure):
    _fields_ = [('left', ctypes.c_long), ('top', ctypes.c_long),
                ('right', ctypes.c_long), ('bottom', ctypes.c_long)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [('biSize', ctypes.c_uint32), ('biWidth', ctypes.c_int32),
                ('biHeight', ctypes.c_int32), ('biPlanes', ctypes.c_uint16),
                ('biBitCount', ctypes.c_uint16), ('biCompression', ctypes.c_uint32),
                ('biSizeImage', ctypes.c_uint32), ('biXPelsPerMeter', ctypes.c_int32),
                ('biYPelsPerMeter', ctypes.c_int32), ('biClrUsed', ctypes.c_uint32),
                ('biClrImportant', ctypes.c_uint32)]


class BITMAPINFO(ctypes.Structure):
    _fields_ = [('bmiHeader', BITMAPINFOHEADER), ('bmiColors', ctypes.c_uint32 * 3)]


class POINT(ctypes.Structure):
    _fields_ = [('x', ctypes.c_long), ('y', ctypes.c_long)]


# 校准坐标（内容区比例）：F2=快进，F3=沙漏，F4=红叉；None = 用户还没校准
# 不再内置默认坐标：图形和校准点都没有时应当停下让用户处理，而不是瞎点
state = {
    'fastforward_rel': None,
    'hourglass_rel': None,
    'close_rel': None,      # F4校准的红叉位置（内容区比例）
}
paused = False
stopped = False         # 10 秒识别不到后的中止状态；F1 可从这里恢复
mouse_baseline = None
script_moving = False
SW, SH = 0, 0                 # 屏幕尺寸，main 里设置
_cached_view = None           # 缓存内容区矩形
_cached_winkey = None
# 只有主循环用 grab，避免热键线程再占一份 GDI 位图+缓冲区（约31MB）
_grab_local = threading.local()
_cached_hwnd = None
# 热键线程只发校准请求，主循环复用截图处理
calib_request = None          # None / 'F2' / 'F3' / 'F4'
calib_pos = (0, 0)


def load_config():
    """启动时加载校准点。F2/F3/F4 校准点持久化保存，重启后继续有效。"""
    if os.path.exists(CONFIG):
        try:
            with open(CONFIG, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if 'fastforward_rel' in d:
                state['fastforward_rel'] = list(d['fastforward_rel'])
            if 'hourglass_rel' in d:
                state['hourglass_rel'] = list(d['hourglass_rel'])
            if 'close_rel' in d:
                state['close_rel'] = list(d['close_rel'])
            return True
        except Exception:
            pass
    return False


def save_config():
    with open(CONFIG, 'w', encoding='utf-8') as f:
        json.dump({'fastforward_rel': state['fastforward_rel'],
                   'hourglass_rel': state['hourglass_rel'],
                   'close_rel': state['close_rel']},
                  f, ensure_ascii=False, indent=2)


def get_cursor():
    p = POINT()
    user32.GetCursorPos(byref(p))
    return p.x, p.y


def key_down(vk):
    return user32.GetAsyncKeyState(vk) & 0x8000 != 0


def hotkey_listener():
    """独立线程：监听 F1/F2/F3 上升沿，并检测用户是否移动了鼠标。
    F2/F3 只发校准请求，由主循环复用截图处理。"""
    global paused, stopped, mouse_baseline, script_moving, calib_request, calib_pos
    mouse_baseline = get_cursor()
    prev = {VK_F1: False, VK_F2: False, VK_F3: False, VK_F4: False}
    while True:
        now = {vk: key_down(vk) for vk in prev}

        if now[VK_F1] and not prev[VK_F1]:
            if stopped:
                # 从「识别不到而中止」状态恢复，重新检测继续跑
                stopped = False
                mouse_baseline = get_cursor()
                reset_view()
                print("\n[F1] 已从等待状态恢复运行（已重新检测游戏画面）")
            elif paused:
                mouse_baseline = get_cursor()
                paused = False
                reset_view()   # 恢复时重新判定内容区，不沿用旧缓存
                print("\n[F1] 已恢复运行（已重新检测游戏画面）")
            else:
                print("\n[F1] 完全停止，脚本已退出（校准点已保留）。")
                sys.stdout.flush()
                release_mouse_buttons()
                restore_game_window()
                os._exit(0)
            sys.stdout.flush()

        if now[VK_F2] and not prev[VK_F2]:
            calib_pos = get_cursor()
            calib_request = 'F2'
            sys.stdout.flush()

        if now[VK_F3] and not prev[VK_F3]:
            calib_pos = get_cursor()
            calib_request = 'F3'
            sys.stdout.flush()

        if now[VK_F4] and not prev[VK_F4]:
            calib_pos = get_cursor()
            calib_request = 'F4'
            sys.stdout.flush()

        prev = now
        if not paused and not script_moving and mouse_baseline is not None:
            cur = get_cursor()
            if cur != mouse_baseline:
                paused = True
                print("\n[鼠标移动] 已暂停点击，按 F1 恢复运行。")
                sys.stdout.flush()
        time.sleep(0.005)


def is_game_title(title):
    """游戏窗口标题：中文「世界征服者」或英文「World Conqueror」。
    两种都要支持，否则英文标题的真实游戏窗口会被漏掉。
    注意：本脚本的控制台窗口标题是「世界征服者4自动脚本」，也含「世界征服者」，
    必须排除，否则会把自己的黑窗口当成游戏去识别。"""
    if '自动脚本' in title:
        return False
    t = title.lower()
    return ('世界征服者' in title) or ('world conqueror' in t)


def is_real_game_window(hwnd):
    """判断是不是真游戏窗口。
    游戏是 UWP 应用：外层 ApplicationFrameWindow 标题「世界征服者4」，
    里面有个子窗口标题「World Conqueror 4」——这才是真游戏。
    所以 ApplicationFrameWindow 不能一概排除，要查子窗口标题确认。
    """
    try:
        cls = ctypes.create_unicode_buffer(256)
        user32.GetClassNameW(hwnd, cls, 256)
        # 控制台/终端窗口类名：绝不能当成游戏窗口
        if cls.value in ('ConsoleWindowClass', 'CASCADIA_HOSTING_WINDOW_CLASS'):
            return False
        if cls.value == 'ApplicationFrameWindow':
            # 查子窗口里有没有 World Conqueror（真游戏的核心视图）
            found = [False]
            EP = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

            def cb(child, lp):
                n = user32.GetWindowTextLengthW(child)
                if n > 0:
                    b = ctypes.create_unicode_buffer(n + 1)
                    user32.GetWindowTextW(child, b, n + 1)
                    if 'world conqueror' in b.value.lower() or '世界征服者' in b.value:
                        found[0] = True
                        return False
                return True

            user32.EnumChildWindows(hwnd, EP(cb), 0)
            return found[0]
    except Exception:
        pass
    return True


def find_game_window():
    """找游戏窗口。先用缓存 hwnd 直接 GetWindowRect；失效时才 EnumWindows。
    最小化的窗口 rect 是 (-32000,-32000,237,39)，尺寸判定会漏掉它，
    所以按标题匹配即纳入，让主循环能自动还原。"""
    global _cached_hwnd
    hwnd = _cached_hwnd
    if hwnd and user32.IsWindow(hwnd):
        n = user32.GetWindowTextLengthW(hwnd)
        if n > 0:
            b = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, b, n + 1)
            if is_game_title(b.value) and is_real_game_window(hwnd):
                r = RECT()
                user32.GetWindowRect(hwnd, byref(r))
                w, h = r.right - r.left, r.bottom - r.top
                if user32.IsIconic(hwnd) or (w > 400 and h > 300):
                    return (hwnd, r.left, r.top, w, h)
    found = []
    min_windows = []
    EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def cb(hwnd, lparam):
        if user32.IsWindowVisible(hwnd):
            n = user32.GetWindowTextLengthW(hwnd)
            if n > 0:
                b = ctypes.create_unicode_buffer(n + 1)
                user32.GetWindowTextW(hwnd, b, n + 1)
                if is_game_title(b.value) and is_real_game_window(hwnd):
                    r = RECT()
                    user32.GetWindowRect(hwnd, byref(r))
                    w, h = r.right - r.left, r.bottom - r.top
                    if user32.IsIconic(hwnd):
                        min_windows.append((hwnd, r.left, r.top, w, h))
                    elif w > 400 and h > 300:
                        found.append((hwnd, r.left, r.top, w, h))
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    if found:
        result = max(found, key=lambda x: x[3] * x[4])
        _cached_hwnd = result[0]
        return result
    if min_windows:
        _cached_hwnd = min_windows[0][0]
        return min_windows[0]      # 只有最小化窗口时返回它，供还原用
    _cached_hwnd = None
    return None


def restore_game_window():
    """退出时取消游戏窗口置顶，恢复正常使用其它窗口。"""
    try:
        win = find_game_window()
        if win:
            HWND_NOTOPMOST = -2
            user32.SetWindowPos(win[0], HWND_NOTOPMOST, 0, 0, 0, 0, 0x0001 | 0x0002)
    except Exception:
        pass


def move_console_away():
    """把本脚本的控制台黑窗口移到屏幕左上角并缩小，避免挡住游戏画面。
    黑窗口若盖在游戏右下角，沙漏/快进就会被遮住导致识别不到。
    游戏随后还会被置顶，双保险。"""
    try:
        k32 = ctypes.windll.kernel32
        k32.GetConsoleWindow.restype = wintypes.HWND
        hwnd = k32.GetConsoleWindow()
        if not hwnd:
            return
        # 找游戏窗口位置，把控制台放到离它最远的屏幕角落
        sw, sh = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
        cw, ch = 560, 300
        win = find_game_window()
        # 默认左上角；若游戏在左上区域则改放右下
        x, y = 0, 0
        if win:
            gx, gy = win[1], win[2]
            if gx < cw + 100 and gy < ch + 100:
                x, y = sw - cw, sh - ch
        user32.MoveWindow(hwnd, x, y, cw, ch, True)
        user32.ShowWindow(hwnd, 5)   # SW_SHOW，确保移动生效
    except Exception:
        pass


def prepare_game_window():
    """只把窗口置前，不强制最大化——尊重用户当前的窗口尺寸。
    所有坐标按内容区比例换算，窗口任意大小都能对准。"""
    win = find_game_window()
    if not win:
        return None
    hwnd = win[0]
    if user32.IsIconic(hwnd):          # 最小化时还原
        user32.ShowWindow(hwnd, SW_RESTORE)
    user32.SetForegroundWindow(hwnd)
    # 游戏窗口置顶：防止控制台/其它窗口盖住画面导致红勾/沙漏识别不到。
    # 红勾是游戏内部绘制的，不会被自己窗口的置顶盖住。
    HWND_TOPMOST = -1
    user32.SetWindowPos(hwnd, HWND_TOPMOST, 0, 0, 0, 0, 0x0001 | 0x0002)  # NOSIZE|NOMOVE
    r = RECT()
    user32.GetWindowRect(hwnd, byref(r))
    return (hwnd, r.left, r.top, r.right - r.left, r.bottom - r.top)


def grab(w, h):
    """截屏。用 CreateDIBSection 让 GDI 位图和像素缓冲共用同一块内存
    （原来 DDB 位图 + GetDIBits 缓冲是两份 15.6MB），且只主循环持有。
    返回零拷贝 memoryview(B)。"""
    c = getattr(_grab_local, 'cache', None)
    if c is None or c['w'] != w or c['h'] != h:
        if c is not None and c['memdc']:
            gdi32.DeleteObject(c['bmp'])
            gdi32.DeleteDC(c['memdc'])
            user32.ReleaseDC(0, c['hdc'])
        hdc = user32.GetDC(0)
        memdc = gdi32.CreateCompatibleDC(hdc)
        bi = BITMAPINFO()
        bi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.bmiHeader.biWidth = w
        bi.bmiHeader.biHeight = -h
        bi.bmiHeader.biPlanes = 1
        bi.bmiHeader.biBitCount = 32
        bi.bmiHeader.biCompression = 0
        # DIB section: 位图像素直接落在 ppvBits 指向的内存，无需 GetDIBits 拷贝
        ppv = ctypes.c_void_p()
        gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                           ctypes.c_uint, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_uint]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
        bmp = gdi32.CreateDIBSection(hdc, byref(bi), 0, byref(ppv), None, 0)
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.SelectObject(memdc, bmp)
        buf = ctypes.cast(ppv, ctypes.POINTER(ctypes.c_ubyte * (w * h * 4))).contents
        c = {'w': w, 'h': h, 'hdc': hdc, 'memdc': memdc, 'bmp': bmp,
             'bi': bi, 'buf': buf, 'view': memoryview(buf).cast('B')}
        _grab_local.cache = c
    gdi32.BitBlt(c['memdc'], 0, 0, w, h, c['hdc'], 0, 0, 0x00CC0020)
    return c['view']


def default_view(w, h, win=None):
    """检测失败时的兜底：按「游戏窗口」推算内容区（不是全屏！）。
    游戏窗口里画面是 16:10，上下有标题栏/黑边，左右有窄黑边。"""
    if win:
        wl, wt, ww, wh = win[1], win[2], win[3], win[4]
    else:
        wl, wt, ww, wh = 0, 0, w, h
    # 标题栏约占窗口高的 5%（实测 998x672 窗口标题栏约35px）
    top_pad = int(wh * 0.05)
    avail_h = wh - top_pad
    avail_w = ww
    # 游戏画面 16:10，取能放进可用区的最小约束
    if avail_w / avail_h > VIEW_ASPECT:
        ch = avail_h
        cw = int(ch * VIEW_ASPECT)
    else:
        cw = avail_w
        ch = int(cw / VIEW_ASPECT)
    cl = wl + (ww - cw) // 2
    ct = wt + top_pad + (avail_h - ch) // 2
    return (cl, ct, cl + cw, ct + ch)


def _dense_range(vals, threshold, max_gap=12):
    """vals=[(位置,彩色占比)]，返回占比>=threshold 的最长连续段(起,止)。
    允许中间最多 max_gap 像素的缺口，这样内容区里的纯色横条不会切断边界；
    同时不会被标题栏/黑边上的零星彩色图标带偏（旧分位数法在高窗口会失准）。"""
    hits = sorted(pos for pos, ratio in vals if ratio >= threshold)
    if not hits:
        return None
    best_lo = best_hi = cur_lo = cur_hi = hits[0]
    for p in hits[1:]:
        if p - cur_hi <= max_gap:
            cur_hi = p
        else:
            if cur_hi - cur_lo > best_hi - best_lo:
                best_lo, best_hi = cur_lo, cur_hi
            cur_lo = cur_hi = p
    if cur_hi - cur_lo > best_hi - best_lo:
        best_lo, best_hi = cur_lo, cur_hi
    return (best_lo, best_hi)


def _clamp_view(v, w, h):
    """内容区不能超出屏幕；否则点击会落到屏幕外。"""
    if not v:
        return v
    L, T, R, B = v
    L, R = max(0, min(w, L)), max(0, min(w, R))
    T, B = max(0, min(h, T)), max(0, min(h, B))
    if R - L < 50 or B - T < 50:
        return None
    return (L, T, R, B)


def reset_view():
    """清空内容区缓存，让下一次 get_view 重新判定。
    启动脚本、F1 恢复运行时都要调用，避免沿用上一次的错误内容区。"""
    global _cached_view, _cached_winkey
    _cached_view = None
    _cached_winkey = None


def _valid_view(v, w, h):
    """内容区合法性校验：宽高比接近 16:10、尺寸不能小得离谱、不能超出屏幕。
    不合法返回 None，避免基于错误内容区算出 >1 的比例坐标。"""
    v = _clamp_view(v, w, h)
    if not v:
        return None
    dw, dh = v[2] - v[0], v[3] - v[1]
    aspect = dw / max(1, dh)
    if not (1.45 <= aspect <= 1.75):
        return None
    if dw < w * 0.15 or dh < h * 0.15:
        return None
    return v


def get_view(img, w, h):
    """检测游戏画面内容区 (L,T,R,B)。
    v12.31：先按窗口几何算出内容区(default_view)，它不受其它窗口遮挡影响；
    颜色检测只在结果合理且与几何结果接近时才采纳，否则用几何值。
    这样即使游戏窗口被别的窗口挡住，内容区也不会跑偏。"""
    global _cached_view, _cached_winkey
    win = find_game_window()
    winkey = (win[1], win[2], win[3], win[4]) if win else None
    if _cached_view is not None and winkey == _cached_winkey:
        return _cached_view

    # 窗口尺寸/位置变化（含用户随时拖动缩放）：直接用窗口几何算内容区。
    # 颜色检测依赖当前帧，若那一帧被遮挡/半透明/缩放伪影污染会跑偏；
    # 而窗口矩形是系统实时给的、不受遮挡影响，按它推16:10内容区最可靠。
    # 校准点/按钮都按内容区比例存储，内容区几何准 -> 缩放后点击自动跟随。
    if win and _cached_winkey is not None and winkey != _cached_winkey:
        geo = _valid_view(default_view(w, h, win), w, h) or default_view(w, h, win)
        _cached_view = geo
        _cached_winkey = winkey
        return geo

    if win:
        wx, wy, ww, wh = win[1], win[2], win[3], win[4]
        x0, x1 = max(0, wx), min(w, wx + ww)
        y0, y1 = max(0, wy), min(h, wy + wh)
        visible = (x1 - x0) * (y1 - y0) / max(1, ww * wh)
    else:
        wx = wy = 0
        ww, wh = w, h
        x0, y0, x1, y1 = 0, 0, w, h
        visible = 1.0

    # 窗口大部分在屏幕外时，颜色检测没有意义；用几何兜底并夹到屏幕内
    if visible < 0.25:
        base = _valid_view(default_view(w, h, win), w, h) or default_view(w, h, win)
        _cached_view = base
        _cached_winkey = winkey
        return _cached_view

    def colorful(px, py):
        p = (py * w + px) * 4
        b, g, r = img[p], img[p + 1], img[p + 2]
        return (max(r, g, b) - min(r, g, b) > 18) and (r + g + b > 90)

    # 第一步：逐行找内容区上下边界（黑边行彩色占比为 0）
    # 横向只采样窗口中间 80%，避开左右边框/按钮
    mx0 = x0 + int((x1 - x0) * 0.10)
    mx1 = x1 - int((x1 - x0) * 0.10)
    row_vals = []
    for y in range(y0, y1, 3):
        cnt = tot = 0
        for x in range(mx0, mx1, 8):
            tot += 1
            if colorful(x, y):
                cnt += 1
        row_vals.append((y, cnt / max(1, tot)))
    vert = _dense_range(row_vals, 0.20, max_gap=12)

    # 第二步：只在内容区高度内逐列找左右边界，避免上下黑边稀释列占比。
    # 再取检测区中间 70%，避开底部控制栏/顶部黑边残留的彩色图标。
    if vert:
        vh = vert[1] - vert[0]
        sy0 = vert[0] + int(vh * 0.15)
        sy1 = vert[1] - int(vh * 0.15)
    else:
        sy0, sy1 = y0, y1
    col_vals = []
    for x in range(x0, x1, 3):
        cnt = tot = 0
        for y in range(sy0, sy1, 8):
            tot += 1
            if colorful(x, y):
                cnt += 1
        col_vals.append((x, cnt / max(1, tot)))
    horiz = _dense_range(col_vals, 0.20, max_gap=12)

    if not vert or not horiz:
        _cached_view = _cached_view or _valid_view(default_view(w, h, win), w, h) or default_view(w, h, win)
        _cached_winkey = winkey
        return _cached_view

    T, B = vert
    L, R = horiz
    # 边界外扩一点（采样法会略偏内），按各自跨度算，不按整扇窗口算
    pad_y = max(2, int((B - T) * 0.01))
    pad_x = max(2, int((R - L) * 0.01))
    T = max(y0, T - pad_y); B = min(y1, B + pad_y)
    L = max(x0, L - pad_x); R = min(x1, R + pad_x)

    if R - L < w * 0.10 or B - T < h * 0.10:
        _cached_view = _cached_view or _valid_view(default_view(w, h, win), w, h) or default_view(w, h, win)
        _cached_winkey = winkey
        return _cached_view

    # 关键：按窗口形状决定「信任哪条边」，不要再对检测到的宽/高做居中修正。
    # 高窗口(宽<高*1.6)：左右边界最可靠，内容高度=宽度/1.6，顶部从检测行开始。
    # 宽窗口：上下边界最可靠，内容宽度=高度*1.6，左侧从检测列开始。
    win_aspect = ww / max(1, wh)
    if win_aspect < VIEW_ASPECT:
        cw = R - L
        ch = int(cw / VIEW_ASPECT)
        target_b = T + ch
        if abs(target_b - B) <= ch * 0.15:
            B = (target_b + B) // 2
        else:
            B = target_b
    else:
        ch = B - T
        cw = int(ch * VIEW_ASPECT)
        target_r = L + cw
        if abs(target_r - R) <= cw * 0.15:
            R = (target_r + R) // 2
        else:
            R = target_r

    detected = _valid_view((L, T, R, B), w, h)
    # 几何兜底（基于窗口尺寸，不受遮挡影响）作为基准
    geo = _valid_view(default_view(w, h, win), w, h) or default_view(w, h, win)
    # 颜色检测结果只有在和几何结果「接近」时才采纳，否则用几何值。
    # 窗口被别的窗口遮挡时，颜色检测会采到遮挡物导致边界跑偏，此时必须信几何。
    if detected and geo:
        dw = abs(detected[0] - geo[0]) + abs(detected[2] - geo[2])
        dh = abs(detected[1] - geo[1]) + abs(detected[3] - geo[3])
        near_x = 0.15 * (geo[2] - geo[0])
        near_y = 0.15 * (geo[3] - geo[1])
        if dw <= near_x and dh <= near_y:
            _cached_view = detected        # 两者一致，用更精确的颜色检测
        else:
            _cached_view = geo             # 差太多，颜色检测被遮挡带偏，用几何
    else:
        _cached_view = detected or geo
    _cached_winkey = winkey
    return _cached_view


def rel_to_abs(view, rx, ry):
    """内容区比例 -> 屏幕绝对坐标"""
    L, T, R, B = view
    return int(L + rx * (R - L)), int(T + ry * (B - T))


def _red_thresholds(view, w, h, step=2):
    """按内容区尺寸计算红勾阈值；step 变大时按比例降低采样像素数门槛。"""
    if view:
        cw, ch = view[2] - view[0], view[3] - view[1]
    else:
        cw, ch = w, h
    # 基准是隔2采样；隔3/4采样时红色像素样本数按平方减少
    min_px = max(30, int(cw * ch * RED_PIXELS_RATIO * (2.0 / step) ** 2))
    min_w, max_w = cw * RED_BOX_W_RATIO[0], cw * RED_BOX_W_RATIO[1]
    min_h, max_h = ch * RED_BOX_H_RATIO[0], ch * RED_BOX_H_RATIO[1]
    return min_px, min_w, max_w, min_h, max_h


def _red_zone_rect(view, w, h):
    """把红勾扫描限制在内容区中下方，避免全屏扫描拖慢速度。"""
    if view:
        vx0, vy0, vx1, vy1 = view
        cw, ch = vx1 - vx0, vy1 - vy0
        x0 = max(0, int(vx0 + RED_ZONE_X[0] * cw))
        y0 = max(0, int(vy0 + RED_ZONE_Y[0] * ch))
        x1 = min(w, int(vx0 + RED_ZONE_X[1] * cw) + 2)
        y1 = min(h, int(vy0 + RED_ZONE_Y[1] * ch) + 2)
    else:
        x0 = max(0, int(w * RED_ZONE_X[0]))
        y0 = max(0, int(h * RED_ZONE_Y[0]))
        x1 = min(w, int(w * RED_ZONE_X[1]) + 2)
        y1 = min(h, int(h * RED_ZONE_Y[1]) + 2)
    return (x0, y0, max(x0 + 1, x1), max(y0 + 1, y1))


def find_red(img, w, h, view=None):
    """找单个红勾（测试模式用）。实际点击用 find_all_red。"""
    rs = find_all_red(img, w, h, view)
    if not rs:
        return None
    cx, cy, cnt, fill = max(rs, key=lambda r: r[3])
    return (cx, cy, cnt, (cx - 5, cy - 5, cx + 5, cy + 5))


def find_all_red(img, w, h, view=None):
    """返回所有符合条件的红勾。只扫描内容区中下方，避免全屏扫描拖慢速度。"""
    # 内容区越大，采样步长越大：全屏时红勾扫描量可降到约 1/4，小窗口仍用 step2
    if view:
        area = (view[2] - view[0]) * (view[3] - view[1])
    else:
        area = w * h
    step = 2
    if area >= 3000000:
        step = 4
    elif area >= 1500000:
        step = 3
    min_px, min_w, max_w, min_h, max_h = _red_thresholds(view, w, h, step)
    x0, y0, x1, y1 = _red_zone_rect(view, w, h)
    gw = max(1, (x1 - x0 + step - 1) // step)
    gh = max(1, (y1 - y0 + step - 1) // step)
    red = bytearray(gw * gh)
    for gy in range(gh):
        sy = y0 + gy * step
        if sy >= y1:
            break
        row = sy * w * 4
        base = gy * gw
        for gx in range(gw):
            sx = x0 + gx * step
            if sx >= x1:
                break
            p = row + sx * 4
            b, g, r = img[p], img[p + 1], img[p + 2]
            if (RED_R_MIN < r < RED_R_MAX and g < RED_GB_MAX and b < RED_GB_MAX
                    and r - max(g, b) >= RED_R_DOMINANCE):
                red[base + gx] = 1

    visited = bytearray(gw * gh)
    result = []
    for gy in range(gh):
        base = gy * gw
        for gx in range(gw):
            idx = base + gx
            if not red[idx] or visited[idx]:
                continue
            stack = [idx]
            visited[idx] = 1
            cnt = 0
            minx = maxx = gx
            miny = maxy = gy
            while stack:
                cur = stack.pop()
                cy, cx = divmod(cur, gw)
                cnt += 1
                if cx < minx: minx = cx
                if cx > maxx: maxx = cx
                if cy < miny: miny = cy
                if cy > maxy: maxy = cy
                for nx, ny in ((cx-1,cy),(cx+1,cy),(cx,cy-1),(cx,cy+1)):
                    if 0 <= nx < gw and 0 <= ny < gh:
                        ni = ny*gw + nx
                        if red[ni] and not visited[ni]:
                            visited[ni] = 1
                            stack.append(ni)
            bw, bh = (maxx-minx)*step, (maxy-miny)*step
            if cnt < min_px:
                continue
            if not (min_w < bw < max_w and min_h < bh < max_h):
                continue
            fill = cnt / max(1, ((maxx-minx+1)*(maxy-miny+1)))
            if fill < MIN_FILL_RATIO:
                continue
            # 关键：真红勾按钮里有白色对勾，红褐色地形块没有白色。
            # 不加这个验证，地图上的深红褐色区域会误检成红勾。
            bx0, by0 = x0 + minx*step, y0 + miny*step
            bx1, by1 = x0 + maxx*step, y0 + maxy*step
            white = total = 0
            for sy in range(by0, by1 + 1):
                if sy >= h:
                    continue
                row = sy * w * 4
                for sx in range(bx0, bx1 + 1):
                    if sx >= w:
                        continue
                    q = row + sx * 4
                    br, bg, rr = img[q], img[q+1], img[q+2]
                    total += 1
                    if rr > 170 and bg > 170 and br > 170 and max(rr, bg, br) - min(rr, bg, br) < 60:
                        white += 1
            if total and white / total < RED_WHITE_MIN_RATIO:
                continue
            cx = (x0 + (minx+maxx)//2*step)
            cy = (y0 + (miny+maxy)//2*step)
            result.append((cx, cy, cnt, fill))
    return result


def find_modal_red(img, w, h):
    """找“结束当前回合”弹窗里的亮红对勾按钮（屏幕坐标，独立于内容区）。"""
    x0, x1 = int(w * MODAL_RED_ZONE_X[0]), int(w * MODAL_RED_ZONE_X[1])
    y0, y1 = int(h * MODAL_RED_ZONE_Y[0]), int(h * MODAL_RED_ZONE_Y[1])
    step = 3 if w * h < 3000000 else 4
    gw = max(1, (x1 - x0 + step - 1) // step)
    gh = max(1, (y1 - y0 + step - 1) // step)
    red = bytearray(gw * gh)
    for gy in range(gh):
        sy = y0 + gy * step
        if sy >= y1:
            break
        row = sy * w * 4
        base = gy * gw
        for gx in range(gw):
            sx = x0 + gx * step
            if sx >= x1:
                break
            p = row + sx * 4
            b, g, r = img[p], img[p + 1], img[p + 2]
            if (r > MODAL_RED_R_MIN and g < MODAL_RED_GB_MAX and b < MODAL_RED_GB_MAX
                    and r - max(g, b) >= MODAL_RED_DOMINANCE):
                red[base + gx] = 1

    visited = bytearray(gw * gh)
    best = None
    for gy in range(gh):
        base = gy * gw
        for gx in range(gw):
            idx = base + gx
            if not red[idx] or visited[idx]:
                continue
            stack = [idx]
            visited[idx] = 1
            cnt = 0
            minx = maxx = gx
            miny = maxy = gy
            while stack:
                cur = stack.pop()
                cy, cx = divmod(cur, gw)
                cnt += 1
                if cx < minx: minx = cx
                if cx > maxx: maxx = cx
                if cy < miny: miny = cy
                if cy > maxy: maxy = cy
                for nx in (cx - 1, cx, cx + 1):
                    if nx < 0 or nx >= gw:
                        continue
                    for ny in (cy - 1, cy, cy + 1):
                        if ny < 0 or ny >= gh or (nx == cx and ny == cy):
                            continue
                        ni = ny * gw + nx
                        if red[ni] and not visited[ni]:
                            visited[ni] = 1
                            stack.append(ni)

            bx0, by0 = x0 + minx * step, y0 + miny * step
            bx1, by1 = x0 + maxx * step, y0 + maxy * step
            bw, bh = bx1 - bx0 + 1, by1 - by0 + 1
            if not (MODAL_BOX_W_RATIO[0] <= bw / w <= MODAL_BOX_W_RATIO[1] and
                    MODAL_BOX_H_RATIO[0] <= bh / h <= MODAL_BOX_H_RATIO[1]):
                continue
            fill = cnt / max(1, ((maxx - minx + 1) * (maxy - miny + 1)))
            if fill < MODAL_MIN_FILL:
                continue
            white = total = 0
            # 白色对勾可能贴着红块边缘，采样框外扩 3px，避免漏掉
            wy0, wy1 = max(0, by0 - 3), min(h, by1 + 4)
            wx0, wx1 = max(0, bx0 - 3), min(w, bx1 + 4)
            for sy in range(wy0, wy1, step):
                row = sy * w * 4
                for sx in range(wx0, wx1, step):
                    p = row + sx * 4
                    b, g, r = img[p], img[p + 1], img[p + 2]
                    total += 1
                    if (r > 170 and g > 120 and b > 120 and
                            max(r, g, b) - min(r, g, b) < 60):
                        white += 1
            white_ratio = white / max(1, total)
            if white_ratio < MODAL_WHITE_RATIO:
                continue
            cx, cy = (bx0 + bx1) // 2, (by0 + by1) // 2
            score = cnt * white_ratio
            if best is None or score > best[2]:
                best = (cx, cy, score, (cnt, white_ratio, bw, bh))
    return best


def _detect_template_glyph(img, w, h, view, search_box, min_pixels_ratio,
                           box_w_ratio, box_h_ratio, aspect_range,
                           tpl_bits, tpl_count, match_min):
    """通用图形识别：在指定角落找白色连通块，按相对亮度+形状模板匹配。
    返回 (中心x, 中心y, Dice相似度, 调试信息)；未匹配到返回 None。
    关键点：只比较「图形比周围亮多少」，不要求底板是固定颜色——半透明按键
    在海洋/陆地/夜晚背景上颜色不同，但白色图形始终明显更亮。"""
    if not view:
        return None
    L, T, R, B = view
    cw, ch = R - L, B - T
    x0 = max(0, int(L + search_box[0] * cw))
    y0 = max(0, int(T + search_box[1] * ch))
    x1 = min(w, int(L + search_box[2] * cw))
    y1 = min(h, int(T + search_box[3] * ch))
    rw, rh = x1 - x0, y1 - y0
    if rw <= 8 or rh <= 8:
        return None

    # 自适应白色图形掩膜：半透明按钮在海洋/陆地/夜晚底色下，白色图形
    # 会被压暗或染色，固定绝对阈值/严格色中性都会漏检。
    # 改为：先采样搜索区亮度分布，取背景基线(中位数)，白像素判定为
    #   (亮度 >= max(绝对下限, 基线+相对增量)) 且 不过分偏色。
    # 这样暗背景下被压暗的白图形、浅色地形上的白图形都能提取。
    brights = []
    for y in range(y0, y1, 2):
        row = y * w * 4
        for x in range(x0, x1, 2):
            p = row + x * 4
            b, g, r = img[p], img[p + 1], img[p + 2]
            brights.append((r + g + b) // 3)
    brights.sort()
    bg_base = brights[len(brights) // 2] if brights else 60   # 中位亮度=背景基线
    # 白色下限：绝对下限与"背景+增量"取较大者；增量不宜太大以免切掉半透明白图形
    white_floor = max(GLYPH_WHITE_MIN - 25, bg_base + 12)
    white = bytearray(rw * rh)
    for yy, y in enumerate(range(y0, y1)):
        row = y * w * 4
        for xx, x in enumerate(range(x0, x1)):
            p = row + x * 4
            b, g, r = img[p], img[p + 1], img[p + 2]
            br = (r + g + b) // 3
            # 放宽色差上限（半透明透底色会染色），但要求三通道都够亮
            if (br >= white_floor and min(r, g, b) >= white_floor - 30 and
                    max(r, g, b) - min(r, g, b) <= GLYPH_WHITE_COLOR_MAX_DIFF + 35):
                white[yy * rw + xx] = 1

    visited = bytearray(rw * rh)
    best = None
    min_pixels = max(25, int(cw * ch * min_pixels_ratio))
    N = GLYPH_TEMPLATE_N

    for yy in range(rh):
        for xx in range(rw):
            idx = yy * rw + xx
            if not white[idx] or visited[idx]:
                continue
            stack = [idx]
            visited[idx] = 1
            cnt = 0
            minx = maxx = xx
            miny = maxy = yy
            while stack:
                cur = stack.pop()
                cy, cx = divmod(cur, rw)
                cnt += 1
                if cx < minx: minx = cx
                if cx > maxx: maxx = cx
                if cy < miny: miny = cy
                if cy > maxy: maxy = cy
                for nx in (cx - 1, cx, cx + 1):
                    if nx < 0 or nx >= rw:
                        continue
                    for ny in (cy - 1, cy, cy + 1):
                        if ny < 0 or ny >= rh or (nx == cx and ny == cy):
                            continue
                        ni = ny * rw + nx
                        if white[ni] and not visited[ni]:
                            visited[ni] = 1
                            stack.append(ni)

            if cnt < min_pixels:
                continue
            bx0, by0 = x0 + minx, y0 + miny
            bx1, by1 = x0 + maxx, y0 + maxy
            bw, bh = bx1 - bx0 + 1, by1 - by0 + 1
            if not (box_w_ratio[0] <= bw / cw <= box_w_ratio[1] and
                    box_h_ratio[0] <= bh / ch <= box_h_ratio[1]):
                continue
            aspect = bw / bh
            if not (aspect_range[0] <= aspect <= aspect_range[1]):
                continue
            rcx = (bx0 + bx1) // 2
            box_cy = (by0 + by1) // 2
            # 范围检查用原始包围盒中心，避免下方偏移后超出搜索框被过滤
            rx, ry = (rcx - L) / cw, (box_cy - T) / ch
            if not (search_box[0] <= rx <= search_box[2] and
                    search_box[1] <= ry <= search_box[3]):
                continue
            # 图形(沙漏/箭头)上宽下窄，包围盒中心偏上；
            # 可点击中心约在包围盒中心下方15%高度处。
            rcy = box_cy + int(bh * 0.15)

            # 相对亮度判据：图形必须明显亮于它周围的半透明底板/背景。
            glyph_sum = glyph_n = ring_sum = ring_n = 0
            for sy in range(by0, by1):
                row = sy * w * 4
                for sx in range(bx0, bx1):
                    p = row + sx * 4
                    b, g, r = img[p], img[p + 1], img[p + 2]
                    bright = (r + g + b) // 3
                    if white[(sy - y0) * rw + (sx - x0)]:
                        glyph_sum += bright
                        glyph_n += 1
                    else:
                        ring_sum += bright
                        ring_n += 1
            if glyph_n == 0 or ring_n == 0:
                continue
            contrast = glyph_sum / glyph_n - ring_sum / ring_n
            if contrast < GLYPH_BG_MIN_CONTRAST:
                continue

            # 归一化成 24x24 与模板比较（Dice 相似度）
            cand = []
            for j in range(N):
                sy = by0 + j * bh // N
                for i in range(N):
                    sx = bx0 + i * bw // N
                    cand.append(white[(sy - y0) * rw + (sx - x0)])
            inter = sum(1 for a, c in zip(tpl_bits, cand) if a and c)
            score = 2.0 * inter / max(1, tpl_count + sum(cand))
            if score >= match_min and (best is None or score > best[2]):
                best = (rcx, rcy, score, (cnt, round(contrast, 1), bw, bh))

    return best


def _box_around(rel, rx=0.05, ry=0.06):
    """以校准点为中心生成小搜索框（内容区比例）。"""
    if not rel:
        return None
    return (rel[0] - rx, rel[1] - ry, rel[0] + rx, rel[1] + ry)


def detect_hourglass(img, w, h, view, search_box=None):
    """沙漏：白色图形模板匹配，点图形中心。search_box 可传校准位置的小窗。"""
    return _detect_template_glyph(
        img, w, h, view,
        search_box or HOURGLASS_SEARCH_BOX, HOURGLASS_MIN_PIXELS_RATIO,
        HOURGLASS_BOX_W_RATIO, HOURGLASS_BOX_H_RATIO,
        HOURGLASS_ASPECT_RANGE,
        HOURGLASS_TEMPLATE_BITS, HOURGLASS_TEMPLATE_COUNT,
        HOURGLASS_MATCH_MIN)


def _is_fastforward_arrows(img, w, h, cx, cy, bw, bh):
    """区分快进(▶▶两个分离白三角)与握手(一整块白手掌)。
    依据用户实拍图标：快进白色图案25x14、两块分离三角，中间有垂直缝隙；
    握手白色图案24x20、连成一片的手掌。
    判据：白色连通块数>=2 => 快进；否则握手。
    （不依赖底色——半透明按钮底色随地形变化，红/青都可能出现）"""
    x0, x1 = cx - bw // 2, cx + bw // 2
    y0, y1 = cy - bh // 2, cy + bh // 2
    rw, rh = x1 - x0, y1 - y0
    if rw < 5 or rh < 5:
        return False
    mask = bytearray(rw * rh)
    for yy in range(rh):
        sy = y0 + yy
        if not (0 <= sy < h):
            continue
        row = sy * w * 4
        for xx in range(rw):
            sx = x0 + xx
            if not (0 <= sx < w):
                continue
            q = row + sx * 4
            b, g, r = img[q], img[q + 1], img[q + 2]
            # 白色图案(用户实拍: 亮度>150, 三通道接近)
            if r > 150 and g > 150 and b > 150 and abs(r - g) < 40 and abs(g - b) < 40:
                mask[yy * rw + xx] = 1
    # 连通块计数
    vis = bytearray(rw * rh)
    blocks = 0
    sizes = []
    for yy in range(rh):
        for xx in range(rw):
            i = yy * rw + xx
            if not mask[i] or vis[i]:
                continue
            blocks += 1
            st = [i]; vis[i] = 1; cnt = 0
            while st:
                cur = st.pop(); cyy, cxx = divmod(cur, rw); cnt += 1
                for nx, ny in ((cxx-1,cyy),(cxx+1,cyy),(cxx,cyy-1),(cxx,cyy+1)):
                    if 0 <= nx < rw and 0 <= ny < rh:
                        ni = ny * rw + nx
                        if mask[ni] and not vis[ni]:
                            vis[ni] = 1; st.append(ni)
            sizes.append(cnt)
    # 用户实拍：快进白色图案25x14(宽高比1.79,扁)，握手24x20(宽高比1.20,方)。
    # 用白色像素的宽高比区分——快进明显更扁。
    if blocks == 0:
        return False
    total_white = sum(sizes)
    if total_white < 20:
        return False
    # 计算白色图案的实际包围盒
    wx0 = rw; wx1 = 0; wy0 = rh; wy1 = 0
    for yy in range(rh):
        for xx in range(rw):
            if mask[yy * rw + xx]:
                wx0 = min(wx0, xx); wx1 = max(wx1, xx)
                wy0 = min(wy0, yy); wy1 = max(wy1, yy)
    ww = wx1 - wx0 + 1
    hh = wy1 - wy0 + 1
    if hh == 0:
        return False
    ratio = ww / hh
    # 快进ratio约1.79(白像素~181), 握手约1.20(白像素~291)。
    # 阈值放宽到1.4避免误杀；灰区用白像素数辅助(快进更少)。
    if ratio >= 1.45:
        return True
    if 1.25 <= ratio < 1.45 and total_white < 230:
        return True
    return False


def detect_fastforward(img, w, h, view, search_box=None):
    """快进：白色双箭头▶▶模板匹配，点图形中心。search_box 可传校准位置的小窗。
    真快进实测相似度0.94/0.93；低分0.62~0.76多为误检(握手/地图白块)。
    阈值FASTFORWARD_MATCH_MIN=0.85过滤误检；形状判据再区分快进/握手。"""
    r = _detect_template_glyph(
        img, w, h, view,
        search_box or FASTFORWARD_SEARCH_BOX, FASTFORWARD_MIN_PIXELS_RATIO,
        FASTFORWARD_BOX_W_RATIO, FASTFORWARD_BOX_H_RATIO,
        FASTFORWARD_ASPECT_RANGE,
        FASTFORWARD_TEMPLATE_BITS, FASTFORWARD_TEMPLATE_COUNT,
        FASTFORWARD_MATCH_MIN)
    if r:
        # 高置信兜底：真快进实测相似度0.94/0.93，握手误检约0.70~0.76。
        # 相似度>=0.88直接判快进，避免形状判据在极端缩放下误杀真快进。
        if r[2] >= 0.88:
            return r
        if not _is_fastforward_arrows(img, w, h, r[0], r[1], r[3][2], r[3][3]):
            return None   # 形状判为握手，排除
    return r


def find_action(img, w, h, view, prefer=None):
    """有F2/F3校准点直接用校准坐标（手动指的位置最准，图形中心偏高）；
    无校准点才用图形识别（用校准框/默认框搜索）。
    按 prefer 交替。返回 (kind,x,y,note)；都找不到 None。
    """
    def hourglass_option():
        if state['hourglass_rel']:
            r = state['hourglass_rel']
            x, y = rel_to_abs(view, *r)
            return ('hourglass', x, y, '沙漏F3校准点(%.4f,%.4f)' % (r[0], r[1]))
        hg = detect_hourglass(img, w, h, view)
        if hg:
            return ('hourglass', hg[0], hg[1], '沙漏图形%.2f' % hg[2])
        return None

    def fastforward_option():
        if state['fastforward_rel']:
            r = state['fastforward_rel']
            x, y = rel_to_abs(view, *r)
            return ('fastforward', x, y, '快进F2校准点(%.4f,%.4f)' % (r[0], r[1]))
        ff = detect_fastforward(img, w, h, view)
        if ff:
            return ('fastforward', ff[0], ff[1], '快进图形%.2f' % ff[2])
        return None

    if prefer == 'fastforward':
        return fastforward_option() or hourglass_option()
    if prefer == 'hourglass':
        return hourglass_option() or fastforward_option()
    return hourglass_option() or fastforward_option()


def release_mouse_buttons():
    """确保没有残留的左键按下状态：连点器中途退出最容易留下左键卡住。
    注意：不要发 RIGHTUP/MIDDLEUP——右键没按下时收到「抬起」事件，
    Windows 会当成右键点击，鼠标在桌面时会弹出右键菜单。
    脚本只用左键，无需释放右键/中键。"""
    user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def click(x, y, min_gap=None):
    """点击。min_gap=本次点击前至少要距上次点击多久（None=用MIN_CLICK_INTERVAL）。
    沙漏/快进用 ACTION_CLICK_GAP=0.3s，红勾/红叉用默认0（能快就快）。"""
    global script_moving, mouse_baseline, _last_click_time
    script_moving = True
    if min_gap is None:
        min_gap = MIN_CLICK_INTERVAL
    try:
        if _last_click_time > 0 and min_gap > 0:
            gap = time.time() - _last_click_time
            if 0 < gap < min_gap:
                time.sleep(min_gap - gap)
        # 如果系统里还残留左键按下状态，先释放，否则物理点击可能只触发抬起
        if key_down(VK_LBUTTON):
            release_mouse_buttons()
        user32.SetCursorPos(int(x), int(y))
        user32.mouse_event(MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    finally:
        # 即使中途异常/F1退出，也保证左键抬起，不会留下“按住”状态
        user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)
        _last_click_time = time.time()
        mouse_baseline = get_cursor()
        script_moving = False


def apply_calibration(view):
    """把鼠标当前位置换算成内容区比例，保存为快进(F2)/沙漏(F3)。"""
    global calib_request
    if calib_request is None or not view:
        return
    mx, my = calib_pos
    rel = [(mx - view[0]) / (view[2] - view[0]),
           (my - view[1]) / (view[3] - view[1])]
    # 比例必须落在 0~1（鼠标要点在画面内）；超出说明内容区判定错了
    if not all(0.0 <= v <= 1.0 for v in rel):
        print("[校准] 鼠标不在游戏画面内或内容区判定异常，未保存。请重新判定后再试。")
        reset_view()
        calib_request = None
        return
    if calib_request == 'F2':
        state['fastforward_rel'] = rel
        print("[F2] 快进坐标已设为 (%.4f, %.4f) 并保存" % tuple(rel))
    elif calib_request == 'F3':
        state['hourglass_rel'] = rel
        print("[F3] 沙漏坐标已设为 (%.4f, %.4f) 并保存" % tuple(rel))
    else:  # F4
        state['close_rel'] = rel
        print("[F4] 红叉坐标已设为 (%.4f, %.4f) 并保存" % tuple(rel))
    save_config()
    sys.stdout.flush()
    calib_request = None


def main():
    global SW, SH, _cached_view, _cached_winkey
    global calib_request, calib_pos, stopped
    test_mode = '--test' in sys.argv
    if not test_mode:
        # 把控制台标题改成「44脚本」：既方便识别，也避免标题含「世界征服者」
        # 被 find_game_window 误当成游戏窗口
        try:
            ctypes.windll.kernel32.SetConsoleTitleW("44脚本")
        except Exception:
            pass
        move_console_away()   # 控制台挪到角落，别挡住游戏画面
        # 校准点持久化：启动时不再清除，F2/F3/F4 校准一次长期有效
        # 正常退出（关窗口）时恢复置顶；校准点保留
        atexit.register(restore_game_window)
    release_mouse_buttons()   # 清掉上次连点器可能残留的按键状态
    prepare_game_window()
    reset_view()              # 启动时强制重新判定内容区
    SW, SH = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    load_config()

    print("=" * 46)
    print(" 世界征服者4 自动脚本（内容区比例版）")
    print(" 鼠标移动=暂停  F1=恢复/退出  F2=校准快进  F3=校准沙漏  F4=校准红叉")
    print("=" * 46)
    print("[屏幕] %d x %d" % (SW, SH))
    img = grab(SW, SH)
    view = get_view(img, SW, SH)
    if view:
        print("[内容区] x=%d..%d y=%d..%d 宽%d 高%d 比例%.3f" % (
            view[0], view[2], view[1], view[3], view[2]-view[0], view[3]-view[1],
            (view[2]-view[0])/(view[3]-view[1])))
    else:
        print("[内容区] 未检测到")

    if test_mode:
        red = find_red(img, SW, SH, view)
        print("[检测] 红勾:", ("中心(%d,%d)" % (red[0], red[1])) if red else "无")
        hg = detect_hourglass(img, SW, SH, view, _box_around(state['hourglass_rel']))
        if hg:
            print("[检测] 沙漏: 中心(%d,%d) 图形相似度 %.3f 调试%s" %
                  (hg[0], hg[1], hg[2], hg[3]))
        elif state['hourglass_rel']:
            r = state['hourglass_rel']
            print("[检测] 沙漏: 图形未匹配，按F3校准点比例(%.4f, %.4f)" % (r[0], r[1]))
        else:
            print("[检测] 沙漏: 无（未校准且图形不匹配）")
        ff = detect_fastforward(img, SW, SH, view, _box_around(state['fastforward_rel']))
        if ff:
            print("[检测] 快进: 中心(%d,%d) 图形相似度 %.3f 调试%s" %
                  (ff[0], ff[1], ff[2], ff[3]))
        elif state['fastforward_rel']:
            r = state['fastforward_rel']
            print("[检测] 快进: 图形未匹配，F2校准点比例(%.4f, %.4f)" % (r[0], r[1]))
        else:
            print("[检测] 快进: 无（未校准且图形不匹配）")
        print("测试模式结束（未点击）")
        return

    t = threading.Thread(target=hotkey_listener, daemon=True)
    t.start()

    print("\n开始运行... 鼠标一动即暂停，F1 恢复。\n")
    red_count = 0
    was_paused = False
    # 快进/沙漏交替节奏：上次点了哪种，这次就优先找另一种。
    # 于是每两次 F2(快进) 之间必有一次 F3(沙漏)，每两次 F3 之间必有一次 F2。
    last_kind = None
    same_kind_count = 0   # 连续点同种类型的次数（到2触发点叉后清零）
    last_kind_time = 0.0  # 上次点沙漏/快进的时间，用于连点窗口判定
    # 图形/校准点都没有时，先等 10 秒重判一次，仍找不到才中止
    no_action_since = None
    NO_ACTION_GRACE = 10.0
    no_game_warned = False
    view_reported = False     # 每次启动只报告一次内容区长宽比和按钮位置
    last_topmost_time = 0.0   # 持续置顶节流
    # 点沙漏后紧盯红勾（确认框）
    expect_red_after_hg = False
    expect_red_since = 0.0
    # 外交面板检查：每轮都查「外交」二字（窗口极小仅0.87ms），一旦出现立刻点叉
    # 启动后先等红勾：点到第一个红勾之前，不点沙漏/快进；超时则直接点沙漏
    waiting_first_red = True
    first_red_wait_since = None

    while True:
        # 校准请求优先：校准时移动鼠标会暂停，所以必须在暂停判断之前处理
        if calib_request is not None:
            apply_calibration(get_view(grab(SW, SH), SW, SH))
            tick()
            continue

        if stopped:
            tick()
            continue
        if paused:
            if not was_paused:
                print("  [已暂停] 等待 F1 恢复...")
                was_paused = True
            time.sleep(0)   # 只让出调度，不做时间等待
            continue
        was_paused = False

        win = find_game_window()
        if not win:
            # 没找到真游戏窗口：不在全屏上瞎找红勾/沙漏，提示用户打开游戏
            if not no_game_warned:
                print("  [等待游戏] 没找到游戏窗口（标题应为「世界征服者4」或「World Conqueror 4」）。")
                print("             请先打开游戏；脚本会持续等待，打开后自动开始。")
                sys.stdout.flush()
                no_game_warned = True
            tick()
            continue
        no_game_warned = False
        if win:
            hwnd = win[0]
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
                reset_view()
                print("  [窗口] 检测到游戏最小化，已自动还原")
                tick()
                continue
            # 持续置顶：用户切换窗口后游戏可能失去顶层，被其它窗口遮挡
            # 会导致颜色检测采到遮挡物、识别不到按钮。每隔一段时间重新置顶。
            cur_fg = user32.GetForegroundWindow()
            if cur_fg != hwnd and time.time() - last_topmost_time >= 1.0:
                user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_TOPMOST
                last_topmost_time = time.time()

        img = grab(SW, SH)
        view = get_view(img, SW, SH)

        # 每次启动（含F1中断后重启）报告一次：内容区长宽比 + 各按钮实际点击位置。
        # 所有按钮按内容区比例定位，窗口尺寸变化时自动跟随。
        if view and not view_reported:
            view_reported = True
            vx0, vy0, vx1, vy1 = view
            cw2, ch2 = vx1 - vx0, vy1 - vy0
            print("  [内容区] %dx%d 长宽比%.3f" % (cw2, ch2, cw2 / max(1, ch2)))
            cx3, cy3 = rel_to_abs(view, 0.1799, 0.2532)
            print("  [红叉位置] 按三图重叠比例 -> (%d,%d)" % (cx3, cy3))
            for label, key in (("快进", "fastforward_rel"), ("沙漏", "hourglass_rel"), ("红叉F4", "close_rel")):
                if state[key]:
                    ax, ay = rel_to_abs(view, *state[key])
                    print("  [%s校准点] -> (%d,%d)" % (label, ax, ay))
            sys.stdout.flush()

        # 每轮最先检测红勾：即使刚点过沙漏、或本轮已点过快进，也照常检测并点击
        reds = find_all_red(img, SW, SH, view)
        # 确认框红勾可能落在内容区检测之外，或颜色更亮导致主检测漏掉，
        # 所以每轮都用屏幕坐标兜底一次，不再限制"点沙漏后5秒内"——
        # "是否结束当前回合"弹窗不一定是点沙漏弹的，错过就漏检。
        if not reds:
            mr = find_modal_red(img, SW, SH)
            if mr:
                reds = [(mr[0], mr[1], mr[3][0], 1.0)]
        if reds:
            expect_red_after_hg = False
            if not paused:
                cx, cy, cnt, fill = min(reds, key=lambda r: abs(r[0] - SW/2))
                print("  红勾 -> 点击 (%d,%d)" % (cx, cy))
                click(cx, cy)
                red_count += 1
                waiting_first_red = False   # 已点到首个红勾，开始沙漏/快进交替
            tick()
            continue

        if paused:
            tick()
            continue
        if view is None:
            tick()
            continue
        # 启动后先等红勾；但等不到就别干耗——超过 FIRST_RED_WAIT 秒直接点沙漏
        if waiting_first_red:
            if first_red_wait_since is None:
                first_red_wait_since = time.time()
            elif time.time() - first_red_wait_since >= FIRST_RED_WAIT:
                waiting_first_red = False   # 静默超时，直接进入沙漏/快进
            else:
                tick()
                continue
        # 上次点了快进就优先找沙漏，点了沙漏就优先找快进（交替节奏）
        prefer = None
        if last_kind == 'fastforward':
            prefer = 'hourglass'
        elif last_kind == 'hourglass':
            prefer = 'fastforward'
        action = find_action(img, SW, SH, view, prefer)
        if action is None:
            # 图形和校准点都没有：先等 10 秒，期间照常检测红勾和校准请求，
            # 10 秒内一旦出现就继续；满 10 秒仍找不到才中止。
            if no_action_since is None:
                no_action_since = time.time()
                last_wait_report = time.time()
                print("  [等待] 未识别到沙漏/快进且无校准点，10 秒内再判定…")
                sys.stdout.flush()
            elif time.time() - no_action_since >= NO_ACTION_GRACE:
                print("\n" + "!" * 50)
                print("  [中止] 10 秒内仍识别不到沙漏/快进，且没有校准点。")
                print("  可以把鼠标移到【快进】按 F2、或【沙漏】按 F3 校准；")
                print("  校准好或游戏画面恢复后，按 F1 继续运行。")
                print("!" * 50)
                sys.stdout.flush()
                release_mouse_buttons()
                stopped = True
                no_action_since = None
            else:
                # 每2秒报告一次仍在等待，避免长时间静默让用户以为卡死
                if time.time() - last_wait_report >= 2.0:
                    print("  [等待中] 仍未识别到，请按 F2/F3/F4 校准或检查游戏画面…")
                    sys.stdout.flush()
                    last_wait_report = time.time()
            tick()
            continue
        no_action_since = None   # 找到了，清除等待计时
        kind, x, y, note = action
        print("  %s -> 点(%d,%d)" % (note, x, y))
        click(x, y, min_gap=ACTION_CLICK_GAP)   # 沙漏/快进至少隔0.3秒
        # 连点计数：必须"同种 + 间隔<=0.4秒"才算连点；超时重新从1计。
        now_click = time.time()
        if kind == last_kind and now_click - last_kind_time <= SAME_KIND_WINDOW:
            same_kind_count += 1
        else:
            same_kind_count = 1
        last_kind = kind
        last_kind_time = now_click

        # ★ 红勾绝对优先：点击（尤其沙漏）后紧接着重新抓图检测红勾。
        # 点沙漏常弹出"是否结束当前回合"确认框，必须先把红勾点掉，
        # 绝不能在确认框还开着时又去点沙漏/快进或红叉。
        img2 = grab(SW, SH)
        # 复用本轮已算好的 view：同一轮内窗口尺寸没变，无需重算
        reds2 = find_all_red(img2, SW, SH, view)
        if not reds2:
            mr2 = find_modal_red(img2, SW, SH)
            if mr2:
                reds2 = [(mr2[0], mr2[1], mr2[3][0], 1.0)]
        if reds2:
            cx2, cy2, _, _ = min(reds2, key=lambda r: abs(r[0] - SW / 2))
            print("  红勾(点击后立即复查) -> 点 (%d,%d)" % (cx2, cy2))
            click(cx2, cy2)
            red_count += 1
            expect_red_after_hg = False
            waiting_first_red = False
            if kind == 'hourglass':
                expect_red_since = time.time()
            tick()
            continue   # 点完红勾直接进入下一轮，本轮不再点其它

        if kind == 'hourglass':
            expect_red_after_hg = True
            expect_red_since = time.time()
        # 连续两次点了同一类型（沙漏沙漏 或 快进快进）-> 点一下红叉。
        # 触发后计数清零：连续3次只触发1次、不会一直点。
        if same_kind_count == 2 and not paused:
            # 红叉：三张不同窗口截图(1920x1146/1202/1152)的红块梯形重叠区中心，
            # 相对内容区比例 (0.1799,0.2532)——三张图均命中该点。
            # F4校准点仍优先（用户手动指的最准）。
            vx0, vy0, vx1, vy1 = view
            if state['close_rel']:
                r = state['close_rel']
                cxx, cyy = rel_to_abs(view, *r)
                src = 'F4校准点'
            else:
                CLOSE_X_VIEW_REL = (0.1799, 0.2532)
                cxx = int(vx0 + CLOSE_X_VIEW_REL[0] * (vx1 - vx0))
                cyy = int(vy0 + CLOSE_X_VIEW_REL[1] * (vy1 - vy0))
                src = '固定比例'
            print("  [连点两次%s] 点红叉%s (%d,%d)" % (kind, src, cxx, cyy))
            click(cxx, cyy)
            same_kind_count = 0   # 触发后重置，避免连续3次+反复点叉
        tick()


if __name__ == '__main__':
    main()
