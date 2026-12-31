"""华利弗的秘密花园：1P / 2P 客户端、小黑屋与对应脚本的总启动器。

界面：开启 1P、开启 2P、开启小黑屋、开启 1P 脚本、开启 2P 脚本、检查更新。
组件缺失时会从 GitHub 下载并校验；已安装时直接启动。
1P = 9223 客户端（CraveSaga 0.1.8）；2P = 9224 客户端（CraveSaga 0.1.6 改版）。
"""
import json
import math
import os
import queue
import re
import subprocess
import sys
import threading
import time
import uuid
import tkinter as tk
from tkinter import messagebox

import garden_updater as gu

LAUNCHER_VERSION = "2027.1.15"

# 每个版本的简要更新概要：更新后首次启动弹出一次，也可随时点右上角喇叭查看。
RELEASE_ANNOUNCEMENTS = {
    "2026.12.28.9": (
        "按钮的悬停说明改为弹出提示框，鼠标移开后自动消失，并收紧按钮间距\n"
        "新增更新公告：版本更新后首次启动仅弹出一次，右上角喇叭可随时查看"
    ),
    "2026.12.29.2": (
        "小黑屋 2026.12.29.1：修复刷邀请点代理池导入后不显示节点的问题，"
        "订阅/引擎导入的节点现在会正常展示，并显示节点名称、可用状态和数量统计\n"
        "秘密花园公告改为同步线上最新更新公告，每个版本首次启动仅弹出一次，"
        "右上角喇叭可随时查看"
    ),
    "2027.1.0": (
        "日服 1P/2P 脚本更新：\n"
        "1. 新增结算退出防叠加：旧结算层残留在列表或与编队页叠加时自动整页归位，"
        "结算按钮卡住不再空等或空转\n"
        "2. 新增白屏守护：在救援列表安全点按渲染内存主动重启对应客户端；"
        "渲染进程退出、连续读不到场景或页面无响应时自动重启对应客户端并回到救援列表，"
        "1P/2P 互不影响"
    ),
    "2027.1.1": (
        "修复启动器自更新后旧文件残留：更新完成后自动清理 .old / .new 文件，"
        "旧进程短暂占用时自动多次重试，不再留下旧启动器 EXE"
    ),
    "2027.1.6": (
        "今晚更新：\n"
        "1. 新增掉线等级：掉线记录标注轻度/重度/最高级，每次重连仍只记 1 条，界面同步显示等级\n"
        "2. 新增最高级掉线处理：白屏、渲染进程退出或长时间读不到场景时自动关闭并重开对应客户端，"
        "自动处理 EROLABS Web 入口与年龄确认弹窗，小黑屋和秘密小屋均适用\n"
        "3. 1P/2P 客户端重开加入跨进程错峰锁：默认间隔 30 秒，避免双开时同时重启顶爆内存；"
        "等待不会误升级掉线等级\n"
        "4. 修复关卡连战转 EX 后活动选择弹窗残留、主页带弹窗误判和点击过快问题；"
        "退界面与跳转救援列表分阶段限时\n"
        "5. 修复极速结算把「团体战参加者一览」误判成得分页、反复空点「前往下一页」的问题；"
        "标题匹配兼容空格/繁简/日文并优先识别参加者一览\n"
        "6. 秘密花园新增 1P/2P 状态灯：1P 绿色、2P 橙色；同组都未开双灰，"
        "只开一个时常亮一个闪烁，两个都开双常亮；灯只做提示不能点击"
    ),
}

if getattr(sys, "frozen", False):
    HERE = os.path.dirname(os.path.abspath(sys.executable))
    RESOURCE_DIR = getattr(sys, "_MEIPASS", HERE)
else:
    HERE = os.path.dirname(os.path.abspath(__file__))
    RESOURCE_DIR = HERE


# 1P / 2P 客户端：优先用环境变量指定，其次用已安装/自动下载的组件，最后回退默认位置
DEFAULT_CLIENTS = {
    1: r"F:\CraveSaga-0.1.8-win-x64\Crave Saga.exe",
    2: r"F:\CraveSaga-0.1.6-win-x64\Crave Saga.exe",
}
CLIENT_ENV_KEYS = {1: "HLF_CLIENT_1P_EXE", 2: "HLF_CLIENT_2P_EXE"}
CLIENT_COMPONENT_KEYS = {1: "client1", 2: "client2"}


def _client_exe(which):
    env = os.environ.get(CLIENT_ENV_KEYS[which], "").strip()
    if env:
        return env
    entry = gu.find_component_entry(CLIENT_COMPONENT_KEYS[which])
    if entry:
        return entry
    return DEFAULT_CLIENTS[which]
CLIENT_PORTS = {1: "9223", 2: "9224"}

SCRIPT_CANDIDATES = (
    "华利弗的秘密小屋{suffix}.exe",
    "run.py",
    "run_gui.py",
    "main.py",
)
MASTER_CANDIDATES = (
    "run_gui.py",
    "run.py",
    "华利弗的小黑屋.exe",
)


def _component_dir(key):
    if key == "master":
        env = os.environ.get("HLF_MASTER_HOME")
    elif key == "secret1":
        env = os.environ.get("HLF_SECRET1_DIR")
    else:
        env = os.environ.get("HLF_SECRET2_DIR")
    if env:
        return env
    return str(gu.component_dir(key))


def _master_dir():
    return _component_dir("master")


def _script_dir(which):
    return _component_dir("secret1" if which == 1 else "secret2")


def _python_exe(windowed=True):
    name = "pythonw.exe" if windowed else "python.exe"
    legs = [
        os.path.join(_master_dir(), "runtime", "python", name),
        os.path.join(r"G:\华利弗的小黑屋", "runtime", "python", name),
    ]
    for p in legs:
        if os.path.isfile(p):
            return p
    return ""


PYTHONW = _python_exe(True)
PYTHON = _python_exe(False)

# 通过秘密花园启动客户端时，给两个客户端窗口分别换任务栏图标并左右排列。
CLIENT_ICONS = {
    1: os.path.join(RESOURCE_DIR, "client_icon_1p.ico"),
    2: os.path.join(RESOURCE_DIR, "client_icon_2p.ico"),
}
# 客户端已被改为各自独立的 AppUserModelID / 提示快捷方式名；任务栏按钮实际读取这个快捷方式的图标
CLIENT_SHORTCUT_NAMES = {
    1: "CraveSaga1.lnk",
    2: "CraveSaga2.lnk",
}
_ICON_HANDLES = []   # 保持 HICON 句柄存活，避免被系统回收
_ICON_CACHE = {}     # ico_path -> (h_big, h_small)
_MANAGED_WINDOWS = {}   # hwnd -> which（只持续维护通过秘密花园启动的客户端窗口）
_MANAGED_LOCK = threading.Lock()
_WATCHDOG_STARTED = False
_TASK_LOCK = threading.Lock()
_TRACKED_SCRIPT_PIDS = {1: {}, 2: {}}
_TRACKED_SCRIPT_LOCK = threading.Lock()
_UI_QUEUE = queue.Queue()
_status_var = None
root = None

BG = "#1d272b"
BTN = "#2b3a40"
BTN_HOVER = "#36505a"
FG = "#e8eef1"
ACCENT = "#d8a64a"


def _find_script_target(which):
    folder = _script_dir(which)
    for name in SCRIPT_CANDIDATES:
        path = os.path.join(folder, name.format(suffix=which))
        if os.path.isfile(path):
            return path
    return None


def _find_master_target():
    folder = _master_dir()
    for name in MASTER_CANDIDATES:
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            return path
    return None


def _show_error(title, text):
    try:
        messagebox.showerror(title, text, parent=root)
    except Exception:
        pass


def _popen(args, cwd, env=None):
    kwargs = {"cwd": cwd}
    if env is not None:
        kwargs["env"] = env
    if os.name == "nt":
        # 独立窗口，不把启动器的控制台/生命周期绑在子进程上
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    return subprocess.Popen(args, **kwargs)


def _launch_client(which):
    exe = _client_exe(which)
    if not os.path.isfile(exe):
        _show_error(
            "找不到客户端",
            "找不到 %dP 客户端：\n%s" % (which, exe),
        )
        return
    try:
        proc = _popen([exe], os.path.dirname(exe))
        if os.name == "nt":
            threading.Thread(target=_post_launch, args=(which, proc.pid),
                             daemon=True).start()
    except Exception as e:
        _show_error("开启客户端失败", str(e))


def open_client(which):
    key = CLIENT_COMPONENT_KEYS[which]
    _ensure_components_and_launch([key], lambda: _launch_client(which))


# ---------------------------------------------------------------------------
# 客户端窗口：换 1P/2P 图标 + 两个都开着时左右不重叠
# 只作用于本启动器拉起的窗口；双击 exe 直接启动不受影响。
# ---------------------------------------------------------------------------
if os.name == "nt":
    import ctypes
    from ctypes import wintypes

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND,
                                          wintypes.LPARAM)
    _kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                      wintypes.DWORD]
    _kernel32.OpenProcess.restype = wintypes.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    _user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                                   wintypes.UINT, ctypes.c_int, ctypes.c_int,
                                   wintypes.UINT]
    _user32.LoadImageW.restype = wintypes.HANDLE
    _user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                     wintypes.WPARAM, wintypes.LPARAM]
    _user32.SendMessageW.restype = wintypes.LPARAM
    _user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND,
                                                 ctypes.POINTER(wintypes.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                      ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.IsWindowVisible.argtypes = [wintypes.HWND]
    _user32.IsWindowVisible.restype = wintypes.BOOL
    _user32.IsIconic.argtypes = [wintypes.HWND]
    _user32.IsIconic.restype = wintypes.BOOL
    _user32.IsZoomed.argtypes = [wintypes.HWND]
    _user32.IsZoomed.restype = wintypes.BOOL
    _user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.ShowWindow.restype = wintypes.BOOL
    _user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                       ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                     ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int,
                                     wintypes.UINT]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _user32.GetWindowRect.argtypes = [wintypes.HWND,
                                      ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.SystemParametersInfoW.argtypes = [wintypes.UINT, wintypes.UINT,
                                              ctypes.c_void_p,
                                              wintypes.UINT]
    _user32.SystemParametersInfoW.restype = wintypes.BOOL

    def _norm_exe(path):
        return os.path.normcase(os.path.normpath(path))

    def _window_pid(hwnd):
        pid = wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(pid.value)

    def _process_exe(pid):
        h = _kernel32.OpenProcess(0x1000, False, pid)   # QUERY_LIMITED_INFORMATION
        if not h:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(len(buf))
            if _kernel32.QueryFullProcessImageNameW(h, 0, buf,
                                                    ctypes.byref(n)):
                return _norm_exe(buf.value)
        finally:
            _kernel32.CloseHandle(h)
        return ""

    def _client_exe_norms():
        return {w: _norm_exe(_client_exe(w)) for w in (1, 2)}

    # --- 状态灯：检测 1P/2P 客户端与 1P/2P 脚本是否在运行 ---
    _TH32CS_SNAPPROCESS = 0x00000002

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    _kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD,
                                                    wintypes.DWORD]
    _kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    _kernel32.Process32FirstW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32FirstW.restype = wintypes.BOOL
    _kernel32.Process32NextW.argtypes = [
        wintypes.HANDLE, ctypes.POINTER(_PROCESSENTRY32W)]
    _kernel32.Process32NextW.restype = wintypes.BOOL

    def _relevant_process_exes():
        """返回 {pid: exe路径}，只保留客户端/脚本可能用到的进程名。"""
        out = {}
        try:
            snap = _kernel32.CreateToolhelp32Snapshot(_TH32CS_SNAPPROCESS, 0)
        except Exception:
            return out
        invalid = ctypes.c_void_p(-1).value
        if not snap or snap == invalid:
            return out
        try:
            pe = _PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(_PROCESSENTRY32W)
            ok = _kernel32.Process32FirstW(snap, ctypes.byref(pe))
            while ok:
                base = os.path.basename(str(pe.szExeFile or "")).lower()
                if (base == "crave saga.exe" or
                        base in ("python.exe", "pythonw.exe") or
                        "小屋" in base or "秘密" in base):
                    pid = int(pe.th32ProcessID)
                    exe = _process_exe(pid)
                    if exe:
                        out[pid] = exe
                ok = _kernel32.Process32NextW(snap, ctypes.byref(pe))
        finally:
            try:
                _kernel32.CloseHandle(snap)
            except Exception:
                pass
        return out

    def _window_titles_by_pid():
        out = {}

        def cb(hwnd, _lparam):
            try:
                n = _user32.GetWindowTextLengthW(hwnd)
                if n <= 0:
                    return True
                buf = ctypes.create_unicode_buffer(n + 1)
                if _user32.GetWindowTextW(hwnd, buf, n + 1) <= 0:
                    return True
                title = str(buf.value or "").strip()
                pid = _window_pid(hwnd)
                if title and pid:
                    out.setdefault(pid, []).append(title)
            except Exception:
                pass
            return True

        try:
            _user32.EnumWindows(_EnumWindowsProc(cb), 0)
        except Exception:
            pass
        return out

    def _secret_title_matches(title, which):
        t = str(title or "").replace(" ", "")
        if re.search(r"秘密小屋%d(?!\d)" % which, t):
            return True
        return bool(re.match(r"^小屋%d(?!\d)" % which, t))

    def _detect_running_components():
        exes = _relevant_process_exes()
        exe_set = set(exes.values())
        out = {}
        norm_client = _client_exe_norms()
        for which in (1, 2):
            out["client%d" % which] = bool(
                norm_client.get(which) in exe_set)

        titles = None
        for which in (1, 2):
            target = _find_script_target(which)
            target_norm = _norm_exe(target) if target else ""
            running = bool(
                target and not target.lower().endswith(".py")
                and target_norm in exe_set
            )
            if not running:
                with _TRACKED_SCRIPT_LOCK:
                    tracked = dict(_TRACKED_SCRIPT_PIDS.get(which, {}))
                stale = []
                for pid, expected in tracked.items():
                    got = exes.get(int(pid))
                    if got is None:
                        stale.append(pid)
                        continue
                    if expected and expected != got:
                        stale.append(pid)
                        continue
                    running = True
                if stale:
                    with _TRACKED_SCRIPT_LOCK:
                        bucket = _TRACKED_SCRIPT_PIDS.get(which, {})
                        for pid in stale:
                            bucket.pop(pid, None)
            if not running:
                if titles is None:
                    titles = _window_titles_by_pid()
                for pid, ws in titles.items():
                    exe = exes.get(pid, "")
                    base = os.path.basename(exe).lower()
                    if (base not in ("python.exe", "pythonw.exe")
                            and "小屋" not in base and "秘密" not in base):
                        continue
                    if any(_secret_title_matches(w, which) for w in ws):
                        running = True
                        break
            out["secret%d" % which] = bool(running)
        return out

    def _find_client_window(which):
        """按进程 exe 路径找该客户端的主窗口（即使当前最小化也能找到）。"""
        target = _norm_exe(_client_exe(which))
        found = []
        exe_cache = {}

        def cb(hwnd, _lparam):
            try:
                if not _user32.IsWindowVisible(hwnd):
                    return True
                # 跳过对话框/工具提示等有 owner 的附属窗口
                if _user32.GetWindow(hwnd, 4):   # GW_OWNER
                    return True
                pid = _window_pid(hwnd)
                if not pid:
                    return True
                exe = exe_cache.get(pid)
                if exe is None:
                    exe = _process_exe(pid)
                    exe_cache[pid] = exe
                if exe != target:
                    return True
                title_len = _user32.GetWindowTextLengthW(hwnd)
                if title_len <= 0 and not _user32.IsIconic(hwnd):
                    return True
                cls_buf = ctypes.create_unicode_buffer(256)
                _user32.GetClassNameW(hwnd, cls_buf, 256)
                cls = cls_buf.value
                score = 0
                if cls == "Chrome_WidgetWin_1":
                    score += 10
                elif cls.startswith("Chrome_WidgetWin"):
                    score += 2
                if title_len > 0:
                    score += 5
                found.append((score, hwnd))
                return True
            except Exception:
                return True

        try:
            _user32.EnumWindows(_EnumWindowsProc(cb), 0)
        except Exception:
            pass
        if not found:
            return 0
        found.sort(key=lambda x: (-x[0], x[1]))
        return found[0][1]

    def _wait_client_window(which, timeout=35.0):
        t0 = time.time()
        while time.time() - t0 < timeout:
            hwnd = _find_client_window(which)
            if hwnd:
                return hwnd
            time.sleep(0.3)
        return 0

    def _icon_pair(ico_path):
        pair = _ICON_CACHE.get(ico_path)
        if pair is not None:
            return pair
        h_big = _user32.LoadImageW(None, ico_path, 1, 256, 256, 0x10)
        h_small = _user32.LoadImageW(None, ico_path, 1, 32, 32, 0x10)
        if not h_big and not h_small:
            return (0, 0)
        if h_big:
            _ICON_HANDLES.append(h_big)
        if h_small:
            _ICON_HANDLES.append(h_small)
        pair = (h_big, h_small)
        _ICON_CACHE[ico_path] = pair
        return pair

    def _apply_window_icon(hwnd, ico_path):
        if not hwnd or not ico_path or not os.path.isfile(ico_path):
            return False
        try:
            h_big, h_small = _icon_pair(ico_path)
            if not h_big and not h_small:
                return False
            if h_big:
                _user32.SendMessageW(hwnd, 0x0080, 1, h_big)   # WM_SETICON, ICON_BIG
            if h_small:
                _user32.SendMessageW(hwnd, 0x0080, 0, h_small)  # WM_SETICON, ICON_SMALL
            return True
        except Exception:
            return False

    def _window_icon_matches(hwnd, ico_path):
        try:
            h_big, h_small = _icon_pair(ico_path)
            if h_big and _user32.SendMessageW(hwnd, 0x007F, 1, 0) != h_big:
                return False
            if h_small and _user32.SendMessageW(hwnd, 0x007F, 0, 0) != h_small:
                return False
            return True
        except Exception:
            return False

    # --- 更新开始菜单里的提示快捷方式图标（任务栏按钮会读取它） ---
    class _GUID(ctypes.Structure):
        _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8)]

    def _guid(s):
        u = uuid.UUID(s)
        return _GUID(u.time_low, u.time_mid, u.time_hi_version,
                     (ctypes.c_ubyte * 8)(*u.bytes[8:]))

    _CLSID_ShellLink = _guid("00021401-0000-0000-C000-000000000046")
    _IID_IPersistFile = _guid("0000010b-0000-0000-C000-000000000046")
    _IID_IShellLinkW = _guid("000214F9-0000-0000-C000-000000000046")
    _ole32 = ctypes.windll.ole32
    _ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    _ole32.CoInitialize.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID), ctypes.c_void_p, wintypes.DWORD,
        ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
    _ole32.CoCreateInstance.restype = ctypes.c_long

    def _vt_call(obj, idx, restype, argtypes, *args):
        vt = ctypes.cast(obj, ctypes.POINTER(
            ctypes.POINTER(ctypes.c_void_p)))[0]
        fn = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(vt[idx])
        return fn(obj, *args)

    def _update_shortcut_icon(which):
        ico = CLIENT_ICONS.get(which)
        name = CLIENT_SHORTCUT_NAMES.get(which)
        if not (ico and name and os.path.isfile(ico)):
            return False
        lnk = os.path.join(os.environ.get("APPDATA", ""),
                           r"Microsoft\Windows\Start Menu\Programs", name)
        if not os.path.isfile(lnk):
            return False
        pp = ctypes.c_void_p()
        try:
            _ole32.CoInitialize(None)
            hr = _ole32.CoCreateInstance(
                ctypes.byref(_CLSID_ShellLink), None, 1,
                ctypes.byref(_IID_IPersistFile), ctypes.byref(pp))
            if hr != 0 or not pp.value:
                return False
            hr = _vt_call(pp, 5, ctypes.c_long,
                          [wintypes.LPCWSTR, wintypes.DWORD], lnk, 2)
            if hr not in (0, 1):
                return False
            shell = ctypes.c_void_p()
            hr = _vt_call(pp, 0, ctypes.c_long,
                          [ctypes.POINTER(_GUID),
                           ctypes.POINTER(ctypes.c_void_p)],
                          ctypes.byref(_IID_IShellLinkW),
                          ctypes.byref(shell))
            if hr == 0 and shell.value:
                _vt_call(shell, 17, ctypes.c_long,
                         [wintypes.LPCWSTR, ctypes.c_int], ico, 0)
                _vt_call(shell, 2, ctypes.c_ulong, [])
            _vt_call(pp, 6, ctypes.c_long,
                     [wintypes.LPCWSTR, wintypes.BOOL], lnk, 1)
            try:
                ctypes.windll.shell32.SHChangeNotify(0x08000000, 0, None, None)
            except Exception:
                pass
            return True
        except Exception:
            return False
        finally:
            if pp.value:
                try:
                    _vt_call(pp, 2, ctypes.c_ulong, [])
                except Exception:
                    pass

    def _icon_watchdog():
        """常驻看门狗：Electron 页面加载完可能再次覆盖窗口图标，发现被改回去就补回来。"""
        while True:
            time.sleep(1.5)
            try:
                with _MANAGED_LOCK:
                    items = list(_MANAGED_WINDOWS.items())
                for hwnd, which in items:
                    if not _user32.IsWindow(hwnd):
                        with _MANAGED_LOCK:
                            _MANAGED_WINDOWS.pop(hwnd, None)
                        continue
                    ico = CLIENT_ICONS.get(which)
                    if ico and os.path.isfile(ico) and not _window_icon_matches(hwnd, ico):
                        _apply_window_icon(hwnd, ico)
            except Exception:
                pass

    def _ensure_icon_watchdog():
        global _WATCHDOG_STARTED
        if not _WATCHDOG_STARTED:
            _WATCHDOG_STARTED = True
            threading.Thread(target=_icon_watchdog, daemon=True).start()

    def _manage_window(hwnd, which):
        if hwnd:
            with _MANAGED_LOCK:
                _MANAGED_WINDOWS[int(hwnd)] = which
            _ensure_icon_watchdog()
            ico = CLIENT_ICONS.get(which)
            if ico and os.path.isfile(ico):
                _apply_window_icon(hwnd, ico)
            _update_shortcut_icon(which)

    def _work_area():
        r = wintypes.RECT()
        if _user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(r), 0):
            w, h = r.right - r.left, r.bottom - r.top
            if w > 200 and h > 200:
                return r.left, r.top, w, h
        return 0, 0, 1920, 1040

    def _place_window(hwnd, x, y, w, h):
        try:
            if _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
                _user32.ShowWindow(hwnd, 9)      # SW_RESTORE
                time.sleep(0.15)
            # SWP_NOZORDER | SWP_NOACTIVATE
            _user32.SetWindowPos(hwnd, None, int(x), int(y), int(w), int(h),
                                 0x0004 | 0x0010)
        except Exception:
            pass

    def _window_rect(hwnd):
        try:
            r = wintypes.RECT()
            if _user32.GetWindowRect(hwnd, ctypes.byref(r)):
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
        return None

    def _arrange_clients():
        """两个客户端窗口都存在时：1P 左半屏、2P 右半屏。"""
        w1 = _find_client_window(1)
        w2 = _find_client_window(2)
        if not (w1 and w2):
            return False
        l, t, w, h = _work_area()
        half = w // 2
        targets = (
            (w1, l, t, half, h),
            (w2, l + half, t, w - half, h),
        )
        for hwnd, x, y, ww, hh in targets:
            rect = _window_rect(hwnd)
            want = (x, y, x + ww, y + hh)
            if rect is None or any(abs(a - b) > 6 for a, b in zip(rect, want)):
                _place_window(hwnd, x, y, ww, hh)
        return True

    def _post_launch(which, launched_pid):
        """启动后持续校正窗口图标和左右位置，抵消 Electron 恢复旧窗口位置。"""
        ico = CLIENT_ICONS.get(which)
        t0 = time.time()
        deadline = t0 + 25.0
        last_icon = 0.0
        both_since = None
        stable_since = None
        registered = False
        while time.time() < deadline:
            now = time.time()
            hwnd = _find_client_window(which)
            if hwnd:
                if not registered:
                    _manage_window(hwnd, which)
                    registered = True
                if ico and os.path.isfile(ico) and (now - last_icon >= 1.0):
                    _apply_window_icon(hwnd, ico)
                    last_icon = now
                w1 = _find_client_window(1)
                w2 = _find_client_window(2)
                if w1 and w2:
                    if both_since is None:
                        both_since = now
                    _arrange_clients()
                    # 连续稳定一段时间再收手，期间 Electron 若再次改位置会被拉回
                    lx, ty, ww, hh = None, None, None, None
                    l, t, w, h = _work_area()
                    half = w // 2
                    r1, r2 = _window_rect(w1), _window_rect(w2)
                    ok = bool(r1 and r2)
                    if ok:
                        want1 = (l, t, l + half, t + h)
                        want2 = (l + half, t, l + w, t + h)
                        ok = (all(abs(a - b) <= 6 for a, b in zip(r1, want1))
                              and all(abs(a - b) <= 6 for a, b in zip(r2, want2)))
                    if ok and now - both_since >= 4.0:
                        if stable_since is None:
                            stable_since = now
                        elif now - stable_since >= 2.0:
                            break
                    else:
                        stable_since = None
                else:
                    stable_since = None
            time.sleep(0.35)
        hwnd = _find_client_window(which)
        if hwnd:
            _manage_window(hwnd, which)
            if ico and os.path.isfile(ico):
                _apply_window_icon(hwnd, ico)
            _update_shortcut_icon(which)
else:
    def _post_launch(which, launched_pid):
        pass

    def _detect_running_components():
        return {"client1": False, "client2": False,
                "secret1": False, "secret2": False}


def _track_script_pid(which, pid):
    if not pid:
        return
    exe = ""
    fn = globals().get("_process_exe")
    if fn is not None:
        try:
            exe = fn(int(pid))
        except Exception:
            exe = ""
    with _TRACKED_SCRIPT_LOCK:
        _TRACKED_SCRIPT_PIDS.setdefault(which, {})[int(pid)] = exe


def _launch_script(which):
    target = _find_script_target(which)
    if not target:
        _show_error(
            "找不到 %dP 脚本" % which,
            "还没有找到「华利弗的秘密小屋%d」的启动文件。\n\n预期目录：\n%s"
            % (which, _script_dir(which)),
        )
        return
    env = os.environ.copy()
    env["HLF_CLIENT_PORT"] = CLIENT_PORTS[which]
    env["HLF_CLIENT_PROFILE"] = "%dP" % which
    env["HLF_MASTER_HOME"] = _master_dir()
    try:
        if target.lower().endswith(".py"):
            py = _python_exe(True)
            if not py:
                if getattr(sys, "frozen", False):
                    _show_error("找不到 Python", "缺少小黑屋运行时，请先下载小黑屋。")
                    return
                py = sys.executable
            proc = _popen([py, target], os.path.dirname(target), env)
            _track_script_pid(which, getattr(proc, "pid", 0))
        else:
            proc = _popen([target], os.path.dirname(target), env)
            _track_script_pid(which, getattr(proc, "pid", 0))
    except Exception as e:
        _show_error("开启脚本失败", str(e))


def _launch_master():
    target = _find_master_target()
    if not target:
        _show_error(
            "找不到小黑屋",
            "还没有找到「华利弗的小黑屋」的启动文件。\n\n预期目录：\n%s" % _master_dir(),
        )
        return
    try:
        if target.lower().endswith(".py"):
            py = _python_exe(True)
            if not py:
                if getattr(sys, "frozen", False):
                    _show_error("找不到 Python", "缺少小黑屋运行时，请重新下载小黑屋。")
                    return
                py = sys.executable
            _popen([py, target], os.path.dirname(target))
        else:
            _popen([target], os.path.dirname(target))
    except Exception as e:
        _show_error("开启小黑屋失败", str(e))


def _post_ui(fn):
    _UI_QUEUE.put(fn)


def _drain_ui_queue():
    try:
        while True:
            fn = _UI_QUEUE.get_nowait()
            try:
                fn()
            except Exception:
                pass
    except queue.Empty:
        pass
    try:
        if root is not None:
            root.after(100, _drain_ui_queue)
    except Exception:
        pass


def _set_status(text):
    def apply(_text=text):
        if _status_var is not None:
            _status_var.set(_text)

    try:
        if root is not None:
            _post_ui(apply)
    except Exception:
        pass


def _progress_status(done, total, message):
    if total:
        pct = int(done * 100 / total)
        text = "%s  %.1f / %.1f MB（%d%%）" % (
            message, done / 1048576.0, total / 1048576.0, pct
        )
    else:
        text = "%s  %.1f MB" % (message, done / 1048576.0)
    _set_status(text)


def _run_background(work, on_done=None, on_error=None):
    """后台跑下载/更新任务，避免卡住 Tk 界面。返回是否成功启动任务。"""
    if not _TASK_LOCK.acquire(blocking=False):
        _set_status("已有下载或更新任务正在进行，请稍候…")
        return False
    result_box = {}

    def worker():
        try:
            result_box["value"] = work()
        except Exception as e:
            result_box["error"] = e
        finally:
            _TASK_LOCK.release()

        def finish():
            if "error" in result_box:
                err = result_box["error"]
                _set_status("失败：%s" % str(err)[:120])
                if on_error:
                    on_error(err)
                else:
                    _show_error("操作失败", str(err))
            else:
                if on_done:
                    on_done(result_box.get("value"))

        try:
            _post_ui(finish)
        except Exception:
            pass

    threading.Thread(target=worker, daemon=True).start()
    return True


def _ensure_components_and_launch(keys, launcher):
    missing = [k for k in keys if gu.find_component_entry(k) is None]
    if not missing:
        _set_status("启动中…")
        launcher()
        return

    labels = "、".join(gu.COMPONENTS[k]["label"] for k in missing)
    _set_status("检测到缺少%s，正在读取更新清单…" % labels)

    def work():
        manifest = gu.fetch_manifest()
        for key in keys:
            if gu.find_component_entry(key) is None:
                _progress_status(0, 0, "准备下载%s" % gu.COMPONENTS[key]["label"])
                gu.install_component(key, manifest, _progress_status)
        return True

    def done(_):
        _set_status("下载完成，正在启动…")
        launcher()

    _run_background(work, done)


def open_script(which):
    key = "secret1" if which == 1 else "secret2"
    _ensure_components_and_launch(["master", key], lambda: _launch_script(which))


def open_master():
    _ensure_components_and_launch(["master"], _launch_master)


def _start_component_update(key, label, manifest):
    _set_status("正在更新%s…" % label)

    def work():
        return gu.install_component(key, manifest, _progress_status)

    def done(result):
        version = result.get("version") if isinstance(result, dict) else ""
        _set_status("%s已更新到 %s" % (label, version or "最新版本"))
        messagebox.showinfo(
            "更新完成",
            "%s 已更新到 %s。" % (label, version or "最新版本"),
            parent=root,
        )

    _run_background(work, done)


def check_component_update(key, label, icon=None):
    """按钮右侧圆形箭头：只检查/更新该按钮对应的组件。"""
    if icon is not None:
        icon.set_busy(True)
    _set_status("正在检查%s更新…" % label)

    def work():
        manifest = gu.fetch_manifest()
        return gu.get_component_status(key, manifest), manifest

    def done(result):
        if icon is not None:
            icon.set_busy(False)
        st, manifest = result
        if not st.get("installed"):
            _set_status("还没有安装%s，点左侧按钮会自动下载" % label)
            if messagebox.askyesno(
                "尚未安装",
                "还没有检测到 %s。\n\n现在下载并安装吗？" % label,
                parent=root,
            ):
                _start_component_update(key, label, manifest)
            return
        local = st.get("local_version") or "未登记"
        if not st.get("update_available"):
            _set_status("%s已是最新版本（%s）" % (label, local))
            messagebox.showinfo(
                "检查更新",
                "%s 已是最新版本。\n\n当前版本：%s" % (label, local),
                parent=root,
            )
            return
        remote = st.get("remote_version")
        _set_status("%s发现新版本：%s → %s" % (label, local, remote))
        if not messagebox.askyesno(
            "发现新版本",
            "%s 发现新版本：\n\n%s → %s\n\n现在下载并更新吗？"
            % (label, local, remote),
            parent=root,
        ):
            return
        _start_component_update(key, label, manifest)

    def err(e):
        if icon is not None:
            icon.set_busy(False)
        _show_error("检查更新失败", str(e))

    if not _run_background(work, done, err) and icon is not None:
        icon.set_busy(False)


def _start_launcher_update(manifest):
    _set_status("正在准备更新秘密花园…")

    def work():
        return gu.download_launcher_update(manifest, _progress_status)

    def done(downloaded):
        if not getattr(sys, "frozen", False):
            target = os.path.join(HERE, "华利弗的秘密花园.exe")
            try:
                gu.apply_launcher_update(downloaded, target)
            except Exception as e:
                _show_error("更新启动器失败", str(e))
                return
            _set_status("新版启动器已保存：%s" % target)
            messagebox.showinfo(
                "更新完成",
                "新版启动器已保存到：\n%s\n\n当前是源码方式运行，请关闭后手动打开它。"
                % target,
                parent=root,
            )
            return

        target = os.path.abspath(sys.executable)
        try:
            backup = gu.apply_launcher_update(downloaded, target)
        except Exception as e:
            _show_error("更新启动器失败", str(e))
            return
        try:
            _popen([target], os.path.dirname(target))
        except Exception as e:
            gu.restore_launcher_backup(backup, target)
            _show_error(
                "重启新启动器失败",
                "新版本已写入，但启动失败，已恢复旧版本：\n%s" % e,
            )
            return
        _set_status("更新完成，正在重启…")
        try:
            root.after(180, root.destroy)
        except Exception:
            pass

    _run_background(work, done)


def check_launcher_update(silent=False):
    """只检查秘密花园启动器本身，不检查任何组件。"""
    if not silent:
        _set_status("正在检查启动器更新…")

    def work():
        manifest = gu.fetch_manifest()
        return gu.get_launcher_status(LAUNCHER_VERSION, manifest), manifest

    def done(result):
        st, manifest = result
        remote = st.get("remote_version")
        local = st.get("local_version") or "未登记"
        if not remote:
            _set_status("就绪")
            if not silent:
                messagebox.showinfo(
                    "检查更新",
                    "更新清单中没有启动器版本信息。",
                    parent=root,
                )
            return
        if not st.get("update_available"):
            _set_status("秘密花园已是最新版本（%s）" % local)
            if not silent:
                messagebox.showinfo(
                    "检查更新",
                    "秘密花园已是最新版本。\n\n当前版本：%s" % local,
                    parent=root,
                )
            return
        _set_status("发现秘密花园新版本：%s → %s" % (local, remote))
        if not messagebox.askyesno(
            "发现新版本",
            "发现秘密花园新版本：\n\n%s → %s\n\n现在下载并更新吗？\n"
            "更新完成后会自动重启启动器。" % (local, remote),
            parent=root,
        ):
            return
        _start_launcher_update(manifest)

    def err(e):
        if silent:
            _set_status("启动器更新检查失败（不影响使用）")
        else:
            _show_error("检查更新失败", str(e))

    _run_background(work, done, err)


def _show_update_error(err):
    _show_error("更新失败", str(err))


def _launcher_state_path():
    return gu.app_dir() / ".launcher_state.json"


def _load_launcher_state():
    try:
        data = json.loads(_launcher_state_path().read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_launcher_state(data):
    try:
        path = _launcher_state_path()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(
            json.dumps(data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        os.replace(tmp, path)
    except Exception:
        pass


def latest_manifest_announcement(manifest):
    """从线上更新清单里挑选版本号最新的公告。"""
    if not isinstance(manifest, dict):
        return None
    entries = []

    def add(item, fallback_version=""):
        if not isinstance(item, dict):
            return
        version = str(item.get("version") or fallback_version or "").strip()
        notes = str(item.get("notes") or "").strip()
        if version and notes:
            entries.append({
                "version": version,
                "notes": notes,
                "publishedAt": str(item.get("publishedAt") or ""),
            })

    add(manifest.get("announcement"))
    anns = manifest.get("announcements")
    if isinstance(anns, dict):
        for key, item in anns.items():
            add(item, key)
    if not entries:
        return None
    return max(entries, key=lambda x: (gu.version_key(x["version"]), x["publishedAt"]))


def current_release_announcement(version=None):
    if version is None and _latest_announcement:
        notes = str(_latest_announcement.get("notes") or "").strip()
        if notes:
            return notes
    version = str(version or LAUNCHER_VERSION)
    return str(RELEASE_ANNOUNCEMENTS.get(version) or "").strip()


_announcement_dialog = None
_announcement_popup_shown = False
_latest_announcement = None


def show_announcement_dialog(notes=None, auto=False, version=None):
    """显示当前版本的更新公告弹窗。auto=True 表示首次启动自动弹出。"""
    global _announcement_dialog
    if root is None:
        return
    if _announcement_dialog is not None:
        try:
            if _announcement_dialog.winfo_exists():
                _announcement_dialog.lift()
                _announcement_dialog.focus_force()
                return
        except Exception:
            pass
        _announcement_dialog = None

    ann_version = str(version or "").strip()
    if notes is None:
        if not ann_version and _latest_announcement:
            ann_version = str(_latest_announcement.get("version") or "").strip()
        text = (current_release_announcement(ann_version) if ann_version
                else current_release_announcement()).strip()
    else:
        text = str(notes).strip()
    if not text:
        text = "当前版本暂无更新公告。"
    ann_version = ann_version or LAUNCHER_VERSION

    dlg = tk.Toplevel(root)
    dlg.title("更新公告")
    dlg.configure(bg=BG)
    dlg.resizable(False, False)
    try:
        dlg.transient(root)
    except Exception:
        pass

    card = tk.Frame(dlg, bg=BG)
    card.pack(fill="both", expand=True, padx=18, pady=16)

    tk.Label(
        card,
        text="更新公告",
        bg=BG,
        fg=ACCENT,
        font=("Microsoft YaHei", 13, "bold"),
        anchor="w",
    ).pack(fill="x")
    tk.Label(
        card,
        text="公告版本  v%s" % ann_version,
        bg=BG,
        fg="#8fa3a9",
        font=("Microsoft YaHei", 9),
        anchor="w",
    ).pack(fill="x", pady=(2, 10))

    body_box = tk.Frame(card, bg="#172227", highlightthickness=1,
                        highlightbackground="#3e5158", bd=0)
    body_box.pack(fill="x")
    lines = []
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("•-· ").strip()
        if line:
            lines.append(line)
    if not lines:
        lines = ["当前版本暂无更新公告。"]
    for idx, line in enumerate(lines):
        row = tk.Frame(body_box, bg="#172227")
        row.pack(fill="x", padx=12, pady=(9 if idx == 0 else 4, 9 if idx == len(lines) - 1 else 0))
        tk.Label(
            row,
            text="•",
            bg="#172227",
            fg=ACCENT,
            font=("Microsoft YaHei", 10, "bold"),
        ).pack(side="left", anchor="n", padx=(0, 6))
        tk.Label(
            row,
            text=line,
            bg="#172227",
            fg=FG,
            font=("Microsoft YaHei", 10),
            justify="left",
            anchor="w",
            wraplength=270,
        ).pack(side="left", fill="x", expand=True)

    def close_dialog():
        global _announcement_dialog
        try:
            dlg.grab_release()
        except Exception:
            pass
        try:
            dlg.destroy()
        except Exception:
            pass
        if _announcement_dialog is dlg:
            _announcement_dialog = None

    ok_btn = tk.Button(
        card,
        text="知道了",
        command=close_dialog,
        relief="flat",
        bd=0,
        cursor="hand2",
        bg=BTN,
        fg=ACCENT,
        activebackground=BTN_HOVER,
        activeforeground=ACCENT,
        font=("Microsoft YaHei", 10, "bold"),
        height=1,
        highlightthickness=1,
        highlightbackground="#3e5158",
        highlightcolor=ACCENT,
    )
    ok_btn.pack(fill="x", pady=(12, 0))
    dlg.protocol("WM_DELETE_WINDOW", close_dialog)
    dlg.bind("<Escape>", lambda _e: close_dialog())
    _announcement_dialog = dlg

    try:
        dlg.update_idletasks()
        w = max(320, dlg.winfo_reqwidth())
        h = max(140, dlg.winfo_reqheight())
        rx, ry = root.winfo_rootx(), root.winfo_rooty()
        rw, rh = root.winfo_width(), root.winfo_height()
        x = rx + max(0, (rw - w) // 2)
        y = ry + max(0, (rh - h) // 2)
        dlg.geometry("%dx%d+%d+%d" % (w, h, x, y))
        dlg.deiconify()
        dlg.lift()
        dlg.focus_force()
        try:
            dlg.grab_set()
        except Exception:
            pass
    except Exception:
        pass
    return dlg


def _finish_startup_announcement(manifest):
    """收到线上清单（或读取失败）后，决定是否弹出一次公告。"""
    global _announcement_popup_shown, _latest_announcement
    if _announcement_popup_shown:
        return
    _announcement_popup_shown = True

    ann = latest_manifest_announcement(manifest)
    if ann:
        _latest_announcement = ann
        version = str(ann["version"])
        notes = str(ann["notes"])
    else:
        version = LAUNCHER_VERSION
        notes = current_release_announcement(version)

    state = _load_launcher_state()
    last = str(state.get("last_announced_version") or "").strip()
    if last and gu.version_key(version) <= gu.version_key(last):
        return
    state["last_announced_version"] = version
    state["last_announced_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
    _save_launcher_state(state)
    if notes:
        show_announcement_dialog(notes=notes, auto=True, version=version)


def _maybe_show_startup_announcement():
    """每个版本只在更新后首次启动自动弹出一次公告；优先读取线上最新公告。"""
    if _announcement_popup_shown:
        return

    def work():
        manifest = None
        try:
            manifest = gu.fetch_manifest(timeout=5.0)
        except Exception:
            pass
        _post_ui(lambda _m=manifest: _finish_startup_announcement(_m))

    threading.Thread(target=work, daemon=True).start()


class UpdateIcon(tk.Canvas):
    """嵌在大按钮内部的圆形箭头更新按钮；悬停该按钮时才显示。"""

    def __init__(self, parent, command=None, hint="", size=36):
        super().__init__(
            parent,
            width=size,
            height=size,
            bg=BTN_HOVER,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=0,
        )
        self._size = size
        self.command = command
        self.hint = hint
        self._hover = False
        self._busy = False
        self._angle = 0
        self._after_id = None
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _on_enter(self, _event=None):
        self._hover = True
        self._draw()

    def _on_leave(self, _event=None):
        self._hover = False
        self._draw()

    def _on_click(self, _event=None):
        if self._busy:
            return
        if callable(self.command):
            self.command()

    def set_busy(self, busy):
        busy = bool(busy)
        if busy == self._busy:
            return
        self._busy = busy
        if busy:
            self._angle = 0
            self._tick()
        else:
            if self._after_id is not None:
                try:
                    self.after_cancel(self._after_id)
                except Exception:
                    pass
                self._after_id = None
            self._angle = 0
            self._draw()

    def _tick(self):
        if not self._busy:
            self._after_id = None
            return
        self._angle = (self._angle - 28) % 360
        self._draw()
        self._after_id = self.after(70, self._tick)

    def _draw(self):
        self.delete("all")
        size = self._size
        fill = "#30474f" if self._hover else "#223138"
        border = ACCENT if self._hover else "#4a626c"
        color = "#f0c36a" if self._hover else ACCENT
        self.create_oval(
            1, 1, size - 1, size - 1,
            fill=fill, outline=border, width=1.2,
        )
        cx = cy = size / 2.0
        r = size * 0.25
        self.create_arc(
            cx - r, cy - r, cx + r, cy + r,
            start=self._angle, extent=265,
            style="arc", outline=color, width=2.0,
        )
        theta = math.radians(self._angle + 265)
        px = cx + r * math.cos(theta)
        py = cy - r * math.sin(theta)
        # 沿圆弧方向画箭头尖
        tx = -math.sin(theta)
        ty = -math.cos(theta)
        nx = -ty
        ny = tx
        tip = (px + tx * 4.3, py + ty * 4.3)
        base1 = (px - tx * 1.0 + nx * 3.3, py - ty * 1.0 + ny * 3.3)
        base2 = (px - tx * 1.0 - nx * 3.3, py - ty * 1.0 - ny * 3.3)
        self.create_polygon(*tip, *base1, *base2, fill=color, outline="")


class HoverGroup:
    """鼠标停在容器区域内时触发显示，离开后收起。"""

    def __init__(self, container, widgets, on_show, on_hide):
        self.container = container
        self.widgets = list(widgets)
        self.on_show = on_show
        self.on_hide = on_hide
        self._shown = False
        self._hide_job = None
        for widget in self.widgets:
            widget.bind("<Enter>", self._on_enter, add="+")
            widget.bind("<Leave>", self._on_leave, add="+")

    def _cancel_job(self):
        if self._hide_job is not None:
            try:
                self.container.after_cancel(self._hide_job)
            except Exception:
                pass
            self._hide_job = None

    def _on_enter(self, _event=None):
        self._cancel_job()
        if not self._shown:
            self._shown = True
            self.on_show()

    def _on_leave(self, _event=None):
        self._cancel_job()
        self._hide_job = self.container.after(70, self._maybe_hide)

    def _pointer_inside(self):
        try:
            x, y = self.container.winfo_pointerxy()
            widget = self.container.winfo_containing(x, y)
        except Exception:
            return False
        while widget is not None:
            if widget is self.container:
                return True
            widget = getattr(widget, "master", None)
        return False

    def _maybe_hide(self):
        self._hide_job = None
        if self._pointer_inside():
            return
        if self._shown:
            self._shown = False
            self.on_hide()


class HoverTip:
    """鼠标悬停在按钮上时出现的弹出说明框，不占用布局空间。"""

    def __init__(self, owner):
        self.owner = owner
        self.width = 330
        self.frame = tk.Frame(
            owner,
            bg="#10181b",
            bd=0,
            highlightthickness=1,
            highlightbackground=ACCENT,
        )
        self.label = tk.Label(
            self.frame,
            text="",
            bg="#10181b",
            fg=FG,
            font=("Microsoft YaHei", 9),
            justify="left",
            anchor="w",
            wraplength=292,
            padx=12,
            pady=8,
        )
        self.label.pack(fill="both", expand=True)
        self.frame.place_forget()

    def show(self, anchor, text):
        self.label.configure(text=text)
        self.owner.update_idletasks()
        tip_h = max(34, self.label.winfo_reqheight() + 2)
        ax = anchor.winfo_rootx() - self.owner.winfo_rootx()
        ay = anchor.winfo_rooty() - self.owner.winfo_rooty()
        aw = anchor.winfo_width()
        ah = anchor.winfo_height()
        owner_w = max(self.owner.winfo_width(), self.width + 8)
        owner_h = max(self.owner.winfo_height(), 1)
        x = ax + (aw - self.width) // 2
        x = max(4, min(owner_w - self.width - 4, x))
        below_y = ay + ah + 6
        above_y = ay - tip_h - 6
        if below_y + tip_h <= owner_h - 4:
            y = below_y
        elif above_y >= 4:
            y = above_y
        else:
            y = max(4, min(owner_h - tip_h - 4, below_y))
        self.frame.place(x=x, y=y, width=self.width, height=tip_h)
        self.frame.lift()

    def hide(self):
        self.frame.place_forget()


class SpeakerIcon(tk.Canvas):
    """右上角的更新公告入口（喇叭图标）。"""

    def __init__(self, parent, command=None):
        super().__init__(
            parent,
            width=32,
            height=30,
            bg=BG,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
            takefocus=0,
        )
        self.command = command
        self._hover = False
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _on_enter(self, _event=None):
        self._hover = True
        self._draw()

    def _on_leave(self, _event=None):
        self._hover = False
        self._draw()

    def _on_click(self, _event=None):
        if callable(self.command):
            self.command()

    def _draw(self):
        self.delete("all")
        fill = BTN_HOVER if self._hover else BTN
        border = ACCENT if self._hover else "#3e5158"
        color = "#f0c36a" if self._hover else ACCENT
        self.create_rectangle(2, 2, 30, 28, fill=fill, outline=border, width=1)
        # 喇叭本体
        self.create_rectangle(8, 12, 13, 18, fill=color, outline="")
        self.create_polygon(13, 12, 21, 7, 21, 23, 13, 18,
                            fill=color, outline="")
        # 声波
        self.create_arc(18, 10, 29, 20, start=-55, extent=110,
                        style="arc", outline=color, width=1.6)
        self.create_arc(15, 12, 25, 18, start=-55, extent=110,
                        style="arc", outline=color, width=1.4)


class StatusLight(tk.Canvas):
    """运行状态灯：灰=同组都未开启，1P 绿，2P 橙；支持闪烁提示另一个未开。"""

    _COLORS = {
        "green": {
            "on": ("#1f5a44", "#45e39a", "#2f8c66"),
            "dim": ("#1a2b28", "#2b6b54", "#235142"),
        },
        "orange": {
            "on": ("#6b431f", "#ffa447", "#b06a2b"),
            "dim": ("#2d251c", "#7a4f25", "#5c3c1e"),
        },
        "off": {
            "on": ("#2a3438", "#5a666b", "#3a464b"),
            "dim": ("#2a3438", "#5a666b", "#3a464b"),
        },
    }

    def __init__(self, parent):
        super().__init__(
            parent,
            width=16,
            height=16,
            bg=BG,
            bd=0,
            highlightthickness=0,
            takefocus=0,
        )
        self._color = "off"
        self._blink = False
        self._phase = True
        self._draw()

    def set_state(self, color, blink=False):
        color = color if color in ("off", "green", "orange") else "off"
        blink = bool(blink and color != "off")
        if color == self._color and blink == self._blink:
            return
        self._color = color
        self._blink = blink
        if not blink or color == "off":
            self._phase = True
        self._draw()

    def tick(self):
        if self._blink and self._color != "off":
            self._phase = not self._phase
            self._draw()

    def _draw(self):
        self.delete("all")
        shade = "on"
        if self._color != "off" and self._blink and not self._phase:
            shade = "dim"
        halo, core, ring = self._COLORS[self._color][shade]
        self.create_oval(2, 2, 14, 14, fill=halo, outline="")
        self.create_oval(4, 4, 12, 12, fill=core, outline=ring)
        if shade == "on" and self._color != "off":
            self.create_oval(6, 5, 8, 7, fill="#ffffff", outline="")


def make_button(parent, text, command):
    return tk.Button(
        parent,
        text=text,
        command=command,
        relief="flat",
        bd=0,
        cursor="hand2",
        bg=BTN,
        fg=FG,
        activebackground=BTN_HOVER,
        activeforeground=FG,
        font=("Microsoft YaHei", 14, "bold"),
        height=2,
        highlightthickness=1,
        highlightbackground="#3e5158",
        highlightcolor=ACCENT,
    )


def make_small_button(parent, text, command):
    return tk.Button(
        parent,
        text=text,
        command=command,
        relief="flat",
        bd=0,
        cursor="hand2",
        bg=BTN,
        fg=ACCENT,
        activebackground=BTN_HOVER,
        activeforeground=ACCENT,
        font=("Microsoft YaHei", 11, "bold"),
        height=1,
        highlightthickness=1,
        highlightbackground="#3e5158",
        highlightcolor=ACCENT,
    )


def make_caption(parent, text="", height=1):
    lbl = tk.Label(
        parent,
        text=text,
        bg=BG,
        fg="#8fa3a9",
        font=("Microsoft YaHei", 8),
        anchor="w",
        justify="left",
        wraplength=332,
        height=height,
    )
    lbl.pack(fill="x", pady=(2, 0))
    return lbl


def _cleanup_launcher_leftovers_async():
    frozen = getattr(sys, "frozen", False)
    target = os.path.abspath(sys.executable) if frozen else ""

    def work():
        time.sleep(1.5)
        try:
            gu.cleanup_update_cache(1.0)
        except Exception:
            pass
        if frozen:
            try:
                gu.cleanup_own_mei_leftovers(3600.0)
            except Exception:
                pass
            # 旧进程退出、杀毒扫描可能短暂占用 .old；多次重试，清掉即停
            for delay in (0, 1.5, 2.5, 4, 6, 9, 13, 18, 25):
                if delay:
                    time.sleep(delay)
                try:
                    if not gu.cleanup_launcher_leftovers(target):
                        break
                except Exception:
                    pass

    threading.Thread(target=work, daemon=True).start()


def _component_light_states(running):
    """返回每盏灯的目标状态：(颜色, 是否闪烁)。

    1P/2P 各自成组：
    - 客户端和脚本都没开：两盏都灰；
    - 只开一个：开着的常亮，没开的闪烁；
    - 两个都开：两盏都常亮。
    """
    out = {}
    for which in (1, 2):
        client_on = bool(running.get("client%d" % which))
        script_on = bool(running.get("secret%d" % which))
        color = "green" if which == 1 else "orange"
        if not client_on and not script_on:
            out["client%d" % which] = ("off", False)
            out["secret%d" % which] = ("off", False)
        else:
            out["client%d" % which] = (color, not client_on)
            out["secret%d" % which] = (color, not script_on)
    return out


def _tick_status_lights(lights):
    for light in lights.values():
        try:
            light.tick()
        except Exception:
            pass
    if root is not None:
        try:
            root.after(450, lambda: _tick_status_lights(lights))
        except Exception:
            pass


def _refresh_component_lights(lights):
    """定时刷新 1P/2P 客户端与脚本的状态灯。"""
    try:
        running = _detect_running_components()
    except Exception:
        running = {}
    for key, (color, blink) in _component_light_states(running).items():
        light = lights.get(key)
        if light is not None:
            light.set_state(color, blink)
    if root is not None:
        try:
            root.after(1000, lambda: _refresh_component_lights(lights))
        except Exception:
            pass


def main():
    global root, _status_var
    root = tk.Tk()
    root.title("华利弗的秘密花园")
    root.geometry("390x520")
    root.resizable(False, False)
    root.configure(bg=BG)
    try:
        root.iconbitmap(os.path.join(RESOURCE_DIR, "secret_garden.ico"))
    except Exception:
        pass
    try:
        logo_path = os.path.join(RESOURCE_DIR, "garden_icon_256.png")
        if os.path.isfile(logo_path):
            # 保留引用，防止被 Tk 回收
            root._logo_img = tk.PhotoImage(file=logo_path)
            root.iconphoto(True, root._logo_img)
    except Exception:
        pass

    _cleanup_launcher_leftovers_async()

    tip = HoverTip(root)
    body = tk.Frame(root, bg=BG)
    body.pack(fill="both", expand=True, padx=24, pady=(10, 14))

    header = tk.Frame(body, bg=BG)
    header.pack(fill="x", pady=(0, 6))
    tk.Label(
        header,
        text="当前版本  v%s" % LAUNCHER_VERSION,
        bg=BG,
        fg="#8fa3a9",
        font=("Microsoft YaHei", 9),
        anchor="w",
    ).pack(side="left")
    speaker = SpeakerIcon(header, command=lambda: show_announcement_dialog())
    speaker.pack(side="right")
    HoverGroup(
        speaker,
        [speaker],
        lambda: tip.show(speaker, "查看当前版本更新公告"),
        tip.hide,
    )

    _status_var = tk.StringVar(value="就绪")
    download_hint = "若没有所需程式，则会在该程序目录自动下载。"
    rows = [
        ("开启 1P", lambda: open_client(1), "client1", "1P 客户端",
         "开启第一个游戏窗口，该窗口仅可使用 1P 脚本和小黑屋脚本。"
         "左侧绿灯常亮=1P 客户端运行中，闪烁=1P 脚本已开但客户端未开，灰色=两者都未开。"
         + download_hint),
        ("开启 2P", lambda: open_client(2), "client2", "2P 客户端",
         "开启第二个游戏窗口，该窗口仅可使用 2P 脚本和小黑屋脚本。"
         "左侧橙灯常亮=2P 客户端运行中，闪烁=2P 脚本已开但客户端未开，灰色=两者都未开。"
         + download_hint),
        ("开启小黑屋", open_master, "master", "小黑屋",
         "功能更完全，同时支持 1P 和 2P，但只建议单号时使用。双开请使用 1P 和 2P 脚本。"
         + download_hint),
        ("开启 1P 脚本", lambda: open_script(1), "secret1", "1P 脚本",
         "仅支持 1P 游戏窗口。左侧绿灯常亮=脚本运行中，闪烁=1P 客户端已开但脚本未开，"
         "灰色=两者都未开。" + download_hint),
        ("开启 2P 脚本", lambda: open_script(2), "secret2", "2P 脚本",
         "仅支持 2P 游戏窗口。左侧橙灯常亮=脚本运行中，闪烁=2P 客户端已开但脚本未开，"
         "灰色=两者都未开。" + download_hint),
    ]
    _status_lights = {}
    for text, command, key, label, hint_text in rows:
        area = tk.Frame(body, bg=BG)
        area.pack(fill="x", pady=(0, 6))
        light = None
        if key in ("client1", "client2", "secret1", "secret2"):
            light = StatusLight(area)
            light.pack(side="left", padx=(0, 6))
            _status_lights[key] = light
        else:
            # 小黑屋没有状态灯，用同宽占位让五个按钮保持对齐。
            tk.Frame(area, width=16, height=16, bg=BG).pack(
                side="left", padx=(0, 6))
        btn = make_button(area, text, command)
        btn.pack(side="left", fill="both", expand=True)
        icon = UpdateIcon(area, hint=label, size=36)
        icon.command = (
            lambda k=key, l=label, ic=icon: check_component_update(k, l, ic)
        )

        def show_row(b=btn, i=icon, a=area, h=hint_text):
            b.configure(bg=BTN_HOVER)
            i.place(relx=1.0, x=-10, rely=0.5, anchor="e")
            tip.show(a, h)

        def hide_row(b=btn, i=icon):
            b.configure(bg=BTN)
            i.place_forget()
            tip.hide()

        hover_widgets = [btn, icon]
        if light is not None:
            hover_widgets.insert(0, light)
        HoverGroup(area, hover_widgets, show_row, hide_row)

    bottom_wrap = tk.Frame(body, bg=BG)
    bottom_wrap.pack(fill="x", pady=(4, 0))
    launcher_btn = make_small_button(
        bottom_wrap, "检查秘密花园更新", check_launcher_update
    )
    launcher_btn.pack(fill="x")

    def show_launcher():
        launcher_btn.configure(bg=BTN_HOVER)
        tip.show(launcher_btn, "只检查秘密花园启动器本身，不检查内部脚本和客户端。")

    def hide_launcher():
        launcher_btn.configure(bg=BTN)
        tip.hide()

    HoverGroup(launcher_btn, [launcher_btn], show_launcher, hide_launcher)

    status = tk.Label(
        body,
        textvariable=_status_var,
        bg=BG,
        fg="#b8c7cc",
        font=("Microsoft YaHei", 10),
        justify="left",
        anchor="w",
        wraplength=332,
    )
    status.pack(fill="x", pady=(8, 0))

    root.update_idletasks()
    content_h = body.winfo_reqheight() + 24
    root.geometry("390x%d" % max(430, content_h))

    root.after(100, _drain_ui_queue)
    root.after(300, lambda: _refresh_component_lights(_status_lights))
    root.after(450, lambda: _tick_status_lights(_status_lights))
    root.after(500, _maybe_show_startup_announcement)
    root.after(1600, lambda: check_launcher_update(silent=True))

    root.mainloop()


if __name__ == "__main__":
    main()