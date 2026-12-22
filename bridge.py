# -*- coding: utf-8 -*-
"""
PC Bridge (Gemini File IPC Bridge) v2
=====================================
외부 AI(Gemini 채팅)가 파일(inbox/cmd_latest.json)로 명령을 쓰면
로컬 PC에서 실행하고 결과를 outbox/res_latest.json 에 돌려주는
백그라운드 시스템 트레이 앱.  pythonw.exe(소스) 또는 PCBridge.exe(설치판)로 실행.

모든 경로는 실행 파일 위치 또는 환경변수 PC_BRIDGE_DIR 기준으로 계산한다.
CLI:  --gen-skill | --autostart on|off|status | --settings | --stop | --version
설정 파일: %APPDATA%/PCBridge/config.json (AI가 접근하는 브리지 폴더 밖, PC_BRIDGE_CONFIG_DIR 로 변경 가능)
프로토콜 설명은 PROTOCOL.md / README.md 참고.
"""
from __future__ import annotations

import base64
import collections
import ctypes
import datetime as dt
import hashlib
import json
import logging
import logging.handlers
import math
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import wave
from ctypes import wintypes
from pathlib import Path

VERSION = "2.0.0"

# ---------------------------------------------------------------- 경로 (하드코딩 없음)
FROZEN = bool(getattr(sys, "frozen", False))
APP_DIR = Path(sys.executable).resolve().parent if FROZEN else Path(__file__).resolve().parent
_env_dir = os.environ.get("PC_BRIDGE_DIR", "").strip()
BASE = Path(os.path.expandvars(_env_dir)).expanduser().resolve() if _env_dir else APP_DIR
RES_DIR = Path(getattr(sys, "_MEIPASS", APP_DIR))  # 번들 리소스(템플릿)
BASE.mkdir(parents=True, exist_ok=True)
INBOX = BASE / "inbox"
OUTBOX = BASE / "outbox"
RESULTS = OUTBOX / "results"
JOBS_DIR = BASE / "jobs"
MEDIA = BASE / "media"
SHOTS = MEDIA / "shots"
RECORDINGS = MEDIA / "recordings"
AUDIO = MEDIA / "audio"
LOGS = BASE / "logs"

CMD_FILE = INBOX / "cmd_latest.json"
RES_FILE = OUTBOX / "res_latest.json"
LIVE_LOG = OUTBOX / "live.log"
STATUS_FILE = OUTBOX / "status.json"
AUTOSHOT_FILE = OUTBOX / "autoshot_latest.json"
STATE_FILE = LOGS / "state.json"
RECOVERY_FILE = LOGS / "recovery.json"
PROTECTED_FILE = LOGS / "protected_apps.json"
BRIDGE_LOG = LOGS / "bridge.log"
# 설정·제어 요청은 AI가 접근하는 브리지 폴더 밖(%APPDATA%\PCBridge)에 둔다 → AI가 정책 파일을 직접 고칠 수 없음
CONFIG_DIR = Path(os.path.expandvars(os.environ.get("PC_BRIDGE_CONFIG_DIR", "").strip()
                                     or os.path.join(os.environ.get("APPDATA", str(BASE)), "PCBridge"))).resolve()
CONFIG_DIR.mkdir(parents=True, exist_ok=True)
CONFIG_FILE = CONFIG_DIR / "config.json"
STOP_REQUEST = CONFIG_DIR / "stop.request"
SETTINGS_REQUEST = CONFIG_DIR / "open_settings.request"
SKILL_FILE = BASE / "SKILL.md"
SKILL_COPY = BASE / "skills" / "pc-bridge" / "SKILL.md"
SKILL_TEMPLATE = RES_DIR / "templates" / "SKILL.template.md"
AUTOSTART_NAME = "PCBridge"
LEGACY_STARTUP_LNK = "Gemini File IPC Bridge.lnk"

for _d in (INBOX, OUTBOX, RESULTS, JOBS_DIR, SHOTS, RECORDINGS, AUDIO, LOGS):
    _d.mkdir(parents=True, exist_ok=True)

# pythonw 에서는 stdout/stderr 가 None → 일부 라이브러리 출력 시 오류 방지
if sys.stdout is None or sys.stderr is None:
    _sink = open(LOGS / "stderr.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _sink
    if sys.stderr is None:
        sys.stderr = _sink

# DPI 인식 (좌표 = 실제 물리 픽셀)
try:
    ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
except Exception:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass

# ---------------------------------------------------------------- 로깅
log = logging.getLogger("bridge")
log.setLevel(logging.INFO)
_h = logging.handlers.RotatingFileHandler(BRIDGE_LOG, maxBytes=5_000_000, backupCount=5, encoding="utf-8")
_h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s"))
log.addHandler(_h)  # config 로드 후 bridge_config.configure_logging 으로 교체됨


def _excepthook(exc_type, exc, tb):
    log.error("Unhandled exception:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))


sys.excepthook = _excepthook
threading.excepthook = lambda a: log.error(
    "Thread %s exception:\n%s", a.thread.name if a.thread else "?",
    "".join(traceback.format_exception(a.exc_type, a.exc_value, a.exc_traceback)))

# ---------------------------------------------------------------- 서드파티
import numpy as np  # noqa: E402
import psutil  # noqa: E402
import win32api  # noqa: E402
import win32clipboard  # noqa: E402
import win32con  # noqa: E402
import win32event  # noqa: E402
import win32gui  # noqa: E402
import win32process  # noqa: E402
import win32ui  # noqa: E402
from PIL import Image  # noqa: E402

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

CREATE_NO_WINDOW = 0x08000000
CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NEW_CONSOLE = 0x00000010

# ================================================================ 공통 유틸


class BridgeError(Exception):
    def __init__(self, code: str, message: str = "", data: dict | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.data = data or {}


BRIDGE = None  # 실행 중인 Bridge 인스턴스 (GuiGuard 등에서 참조)


def stop_message(reason: str | None) -> str:
    if reason == "mouse_move":
        return "사용자가 마우스를 크게 움직여 작업을 중단했습니다."
    if reason == "tray":
        return "사용자가 트레이 메뉴 '지금 강제 중지'로 작업을 중단했습니다."
    hk = BRIDGE.hotkey_text() if BRIDGE else "Ctrl+Alt+Shift+Backspace"
    return f"사용자가 강제 중지 키({hk})를 눌러 작업을 중단했습니다."


def stop_summary(reason: str | None) -> str:
    how = {"mouse_move": "마우스를 움직여", "tray": "트레이 메뉴로"}.get(reason or "", "강제 중지 키로")
    return f"[강제 중지됨] 사용자가 {how} 작업을 중단했습니다. 작업을 멈추고 사용자에게 확인하세요."


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def ts() -> str:
    return dt.datetime.now().strftime("%Y%m%d_%H%M%S")


def slug(s, maxlen: int = 40) -> str:
    s = re.sub(r"[^\w\-]+", "-", str(s or "")).strip("-_")
    return (s or "x")[:maxlen]


def short_id(cid: str) -> str:
    m = re.match(r"^\d{8}_\d{6}_(.+)$", str(cid))
    return slug(m.group(1) if m else cid, 40)


def trunc(s: str, n: int) -> str:
    s = str(s or "")
    return s if len(s) <= n else s[: n - 1] + "…"


_write_lock = threading.Lock()


def atomic_write_json(path: Path, obj) -> None:
    """.tmp 에 쓴 뒤 os.replace 로 원자적 교체 (OneDrive 잠금 대비 재시도)."""
    data = json.dumps(obj, ensure_ascii=False, indent=2, default=str)
    with _write_lock:
        tmp = path.with_name(path.name + ".tmp")
        last_err = None
        for _ in range(10):
            try:
                with open(tmp, "w", encoding="utf-8", newline="\n") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, path)
                return
            except OSError as e:  # PermissionError 등
                last_err = e
                time.sleep(0.1)
        log.error("atomic_write_json 실패 %s: %r", path, last_err)


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_bytes().decode("utf-8-sig"))
    except Exception:
        return default


def decode_line(raw: bytes) -> str:
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp949", errors="replace")


def tail_file(path: Path, n: int = 100) -> list[str]:
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            block = 65536
            data = b""
            pos = size
            while pos > 0 and data.count(b"\n") <= n:
                step = min(block, pos)
                pos -= step
                f.seek(pos)
                data = f.read(step) + data
        lines = data.decode("utf-8", errors="replace").splitlines()
        return lines[-n:]
    except FileNotFoundError:
        return []


def p_int(p, key, default, lo=None, hi=None):
    try:
        v = int(p.get(key, default)) if p.get(key) is not None else default
    except (TypeError, ValueError):
        raise BridgeError("bad_param", f"{key} 는 정수여야 합니다")
    if v is None:
        return None
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def p_float(p, key, default, lo=None, hi=None):
    try:
        v = float(p.get(key, default)) if p.get(key) is not None else default
    except (TypeError, ValueError):
        raise BridgeError("bad_param", f"{key} 는 숫자여야 합니다")
    if v is None:
        return None
    if lo is not None:
        v = max(lo, v)
    if hi is not None:
        v = min(hi, v)
    return v


def p_bool(p, key, default=False):
    v = p.get(key, default)
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "y", "on")
    return bool(v)


def kill_tree(pid: int) -> None:
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = parent.children(recursive=True) + [parent]
    for pr in procs:
        try:
            pr.kill()
        except Exception:
            pass
    psutil.wait_procs(procs, timeout=5)


# ================================================================ 실시간 로그


class LiveLog:
    def __init__(self, path: Path, max_bytes: int = 2_000_000):
        self.path = path
        self.max_bytes = max_bytes
        self.lock = threading.Lock()
        self.f = None

    def _open(self):
        if self.f is None:
            self.f = open(self.path, "a", encoding="utf-8", buffering=1, newline="\n")

    def write(self, line: str) -> None:
        with self.lock:
            try:
                self._open()
                if self.f.tell() > self.max_bytes:
                    self.f.close()
                    self.f = None
                    try:
                        os.replace(self.path, self.path.with_name("live.prev.log"))
                    except OSError:
                        pass
                    self._open()
                self.f.write(line.rstrip("\r\n") + "\n")
                self.f.flush()
            except Exception as e:  # 로그 실패로 작업이 멈추면 안 됨
                log.warning("live.log 쓰기 실패: %r", e)
                self.f = None

    def close(self):
        with self.lock:
            if self.f:
                self.f.close()
                self.f = None


# ================================================================ 창 / 화면


def is_cloaked(hwnd) -> bool:
    val = ctypes.c_int(0)
    try:
        dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 14, ctypes.byref(val), ctypes.sizeof(val))
        return val.value != 0
    except Exception:
        return False


def window_rect(hwnd):
    r = wintypes.RECT()
    try:
        if dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), 9, ctypes.byref(r), ctypes.sizeof(r)) == 0:
            return r.left, r.top, r.right, r.bottom
    except Exception:
        pass
    return win32gui.GetWindowRect(hwnd)


def proc_name(pid: int) -> str:
    try:
        return psutil.Process(pid).name()
    except Exception:
        return "?"


def window_info(hwnd, fg=None) -> dict:
    title = win32gui.GetWindowText(hwnd)
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    l, t, r, b = window_rect(hwnd)
    return {
        "hwnd": int(hwnd), "title": title, "process": proc_name(pid), "pid": pid,
        "class": win32gui.GetClassName(hwnd),
        "x": l, "y": t, "width": r - l, "height": b - t,
        "minimized": bool(win32gui.IsIconic(hwnd)),
        "maximized": bool(user32.IsZoomed(hwnd)),
        "foreground": fg is not None and int(hwnd) == int(fg),
    }


def enum_windows(include_untitled: bool = False) -> list[dict]:
    fg = win32gui.GetForegroundWindow()
    out: list[dict] = []

    def cb(hwnd, _):
        try:
            if not win32gui.IsWindowVisible(hwnd):
                return True
            title = win32gui.GetWindowText(hwnd)
            if not title and not include_untitled:
                return True
            if is_cloaked(hwnd):
                return True
            ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE)
            if ex & win32con.WS_EX_TOOLWINDOW:
                return True
            info = window_info(hwnd, fg)
            if not info["minimized"] and (info["width"] <= 1 or info["height"] <= 1):
                return True
            out.append(info)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return out


def active_window() -> dict:
    hwnd = win32gui.GetForegroundWindow()
    if not hwnd:
        return {"hwnd": 0, "title": "", "process": ""}
    try:
        return window_info(hwnd, hwnd)
    except Exception:
        return {"hwnd": int(hwnd), "title": "", "process": ""}


def find_window(p: dict, required: bool = True):
    if p.get("hwnd"):
        hwnd = int(p["hwnd"])
        if win32gui.IsWindow(hwnd):
            return hwnd
        raise BridgeError("window_not_found", f"hwnd {hwnd} 창이 없습니다")
    title = p.get("window_title")
    proc = p.get("process")
    if not title and not proc:
        if required:
            hwnd = win32gui.GetForegroundWindow()
            if not hwnd:
                raise BridgeError("window_not_found", "활성 창이 없습니다")
            return hwnd
        return None
    wins = enum_windows()
    cands = [w for w in wins
             if (not title or str(title).lower() in w["title"].lower())
             and (not proc or str(proc).lower() in w["process"].lower())]
    exact = [w for w in cands if title and w["title"].lower() == str(title).lower()]
    pick = exact or cands
    if not pick:
        raise BridgeError("window_not_found", f"조건에 맞는 창 없음 (window_title={title!r}, process={proc!r})")
    return pick[0]["hwnd"]


def activate_window(hwnd) -> bool:
    try:
        if win32gui.IsIconic(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
        if win32gui.GetForegroundWindow() == hwnd:
            return True
        fg = win32gui.GetForegroundWindow()
        cur_tid = kernel32.GetCurrentThreadId()
        fg_tid = win32process.GetWindowThreadProcessId(fg)[0] if fg else 0
        attached = False
        if fg_tid and fg_tid != cur_tid:
            attached = bool(user32.AttachThreadInput(cur_tid, fg_tid, True))
        try:
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
        finally:
            if attached:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        time.sleep(0.15)
        if win32gui.GetForegroundWindow() != hwnd:
            key_event(0x12, False)  # Alt 트릭
            key_event(0x12, True)
            user32.SetForegroundWindow(hwnd)
            time.sleep(0.15)
        return win32gui.GetForegroundWindow() == hwnd
    except Exception as e:
        log.warning("activate_window 실패: %r", e)
        return False


def _mss():
    import mss
    return mss.MSS() if hasattr(mss, "MSS") else mss.mss()


def grab_screen(region=None):
    """region=(l,t,r,b) 가상 화면 좌표. 반환 (PIL.Image, (left, top))."""
    with _mss() as sct:
        vs = sct.monitors[0]
        if region is None:
            mon = vs
        else:
            l, t, r, b = region
            l = max(l, vs["left"]); t = max(t, vs["top"])
            r = min(r, vs["left"] + vs["width"]); b = min(b, vs["top"] + vs["height"])
            if r <= l or b <= t:
                raise BridgeError("offscreen", "창이 화면 밖에 있습니다")
            mon = {"left": l, "top": t, "width": r - l, "height": b - t}
        raw = sct.grab(mon)
        img = Image.frombytes("RGB", raw.size, raw.rgb)
        return img, (mon["left"], mon["top"])


def capture_printwindow(hwnd):
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    w, h = r - l, b - t
    if w <= 0 or h <= 0:
        return None
    hwnd_dc = win32gui.GetWindowDC(hwnd)
    mfc_dc = win32ui.CreateDCFromHandle(hwnd_dc)
    save_dc = mfc_dc.CreateCompatibleDC()
    bmp = win32ui.CreateBitmap()
    try:
        bmp.CreateCompatibleBitmap(mfc_dc, w, h)
        save_dc.SelectObject(bmp)
        ok = user32.PrintWindow(hwnd, save_dc.GetSafeHdc(), 2)  # PW_RENDERFULLCONTENT
        info = bmp.GetInfo()
        bits = bmp.GetBitmapBits(True)
        img = Image.frombuffer("RGB", (info["bmWidth"], info["bmHeight"]), bits, "raw", "BGRX", 0, 1)
        return img if ok else None
    finally:
        try:
            win32gui.DeleteObject(bmp.GetHandle())
        except Exception:
            pass
        save_dc.DeleteDC()
        mfc_dc.DeleteDC()
        win32gui.ReleaseDC(hwnd, hwnd_dc)


def is_blank(img) -> bool:
    ext = img.convert("L").getextrema()
    return ext[1] - ext[0] < 3


# ================================================================ UI Automation

_uia_import_lock = threading.Lock()


def run_uia(fn, timeout: float = 15.0):
    """UIA 작업을 별도 스레드에서 COM 초기화 후 실행 (멈춤 방지 타임아웃)."""
    result: dict = {}

    def target():
        try:
            with _uia_import_lock:
                import uiautomation as auto
                try:
                    auto.Logger.SetLogFile(str(LOGS / "uia.log"))
                except Exception:
                    pass
            with auto.UIAutomationInitializerInThread(debug=False):
                result["v"] = fn(auto)
        except BaseException as e:  # noqa: BLE001
            result["e"] = e

    t = threading.Thread(target=target, daemon=True, name="uia")
    t.start()
    t.join(timeout)
    if t.is_alive():
        raise BridgeError("uia_timeout", f"UI Automation 응답이 {timeout:.0f}초 넘게 없음 (대상 앱이 응답 없음일 수 있음)")
    if "e" in result:
        e = result["e"]
        if isinstance(e, BridgeError):
            raise e
        raise BridgeError("uia_error", repr(e))
    return result.get("v")


UIA_TEXT_TYPES = {"Button", "Text", "Edit", "MenuItem", "TabItem", "Hyperlink", "ListItem",
                  "CheckBox", "RadioButton", "ComboBox", "TreeItem", "Document", "Header",
                  "HeaderItem", "DataItem", "SplitButton", "Group", "Window", "TitleBar", "StatusBar"}


def uia_texts(hwnd, max_items: int = 40, budget: float = 2.0) -> list[str]:
    def fn(auto):
        root = auto.ControlFromHandle(int(hwnd))
        out, seen = [], set()
        start = time.time()

        def walk(c, depth):
            if len(out) >= max_items or time.time() - start > budget or depth > 10:
                return
            try:
                kids = c.GetChildren()
            except Exception:
                return
            for ch in kids:
                if len(out) >= max_items or time.time() - start > budget:
                    return
                try:
                    name = (ch.Name or "").strip()
                    ct = ch.ControlTypeName.replace("Control", "")
                except Exception:
                    continue
                if name and ct in UIA_TEXT_TYPES:
                    key = (ct, name[:80])
                    if key not in seen:
                        seen.add(key)
                        out.append(f"[{ct}] {trunc(name.replace(chr(10), ' '), 80)}")
                walk(ch, depth + 1)

        walk(root, 0)
        return out

    try:
        return run_uia(fn, timeout=budget + 2.5)
    except BridgeError as e:
        return [f"(UI 텍스트 수집 실패: {e.code})"]


def screen_text_summary(target_hwnd=None, uia_budget: float = 2.0) -> tuple[str, dict]:
    act = active_window()
    wins = enum_windows()
    hwnd = target_hwnd or act.get("hwnd")
    texts = uia_texts(hwnd, budget=uia_budget) if hwnd else []
    open_list = [f"{trunc(w['title'], 40)} ({w['process']}{', 최소화' if w['minimized'] else ''})" for w in wins[:12]]
    lines = [
        f"활성 창: \"{act.get('title', '')}\" ({act.get('process', '')})",
        f"열린 창 {len(wins)}개: " + " | ".join(open_list),
    ]
    if texts:
        tgt = "대상 창" if target_hwnd else "활성 창"
        lines.append(f"{tgt} 주요 UI 텍스트: " + " · ".join(texts[:25]))
    return "\n".join(lines), {"active_window": act, "open_windows": [
        {k: w[k] for k in ("title", "process", "hwnd", "minimized")} for w in wins[:30]], "ui_texts": texts}


# ================================================================ 입력 (SendInput)


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [("uMsg", wintypes.DWORD), ("wParamL", wintypes.WORD), ("wParamH", wintypes.WORD)]


class _INPUTU(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTU)]


EXTENDED_VK = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2D, 0x2E, 0x5B, 0x5C, 0x5D,
               0xA3, 0xA5, 0x90, 0x2C, 0x6F}
VK = {"ctrl": 0x11, "control": 0x11, "lctrl": 0xA2, "rctrl": 0xA3, "alt": 0x12, "lalt": 0xA4,
      "ralt": 0xA5, "shift": 0x10, "lshift": 0xA0, "rshift": 0xA1, "win": 0x5B, "lwin": 0x5B,
      "rwin": 0x5C, "enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B,
      "space": 0x20, "backspace": 0x08, "bs": 0x08, "delete": 0x2E, "del": 0x2E, "insert": 0x2D,
      "ins": 0x2D, "home": 0x24, "end": 0x23, "pageup": 0x21, "pgup": 0x21, "pagedown": 0x22,
      "pgdn": 0x22, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "capslock": 0x14,
      "printscreen": 0x2C, "prtsc": 0x2C, "apps": 0x5D, "contextmenu": 0x5D, "hangul": 0x15,
      "hanja": 0x19, "volumeup": 0xAF, "volumedown": 0xAE, "volumemute": 0xAD, "mediaplay": 0xB3,
      "medianext": 0xB0, "mediaprev": 0xB1, "numlock": 0x90, "scrolllock": 0x91, "pause": 0x13,
      "plus": 0xBB, "minus": 0xBD}
for _i in range(1, 25):
    VK[f"f{_i}"] = 0x6F + _i


def vk_of(name: str) -> int:
    n = str(name).strip().lower()
    if n in VK:
        return VK[n]
    if len(n) == 1:
        if n.isalnum() and n.isascii():
            return ord(n.upper())
        r = user32.VkKeyScanW(ord(n))
        if r != -1:
            return r & 0xFF
    raise BridgeError("bad_key", f"알 수 없는 키: {name}")


def _send(inputs: list) -> None:
    arr = (INPUT * len(inputs))(*inputs)
    user32.SendInput(len(inputs), arr, ctypes.sizeof(INPUT))


def key_event(vk: int, up: bool) -> None:
    flags = (0x0002 if up else 0) | (0x0001 if vk in EXTENDED_VK else 0)
    i = INPUT(type=1)
    i.u.ki = KEYBDINPUT(vk, user32.MapVirtualKeyW(vk, 0), flags, 0, 0)
    _send([i])


def unicode_char(ch_code: int) -> None:
    down = INPUT(type=1)
    down.u.ki = KEYBDINPUT(0, ch_code, 0x0004, 0, 0)
    up = INPUT(type=1)
    up.u.ki = KEYBDINPUT(0, ch_code, 0x0004 | 0x0002, 0, 0)
    _send([down, up])


MOUSE_FLAGS = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}


def mouse_button(button: str, up: bool) -> None:
    i = INPUT(type=0)
    i.u.mi = MOUSEINPUT(0, 0, 0, MOUSE_FLAGS[button][1 if up else 0], 0, 0)
    _send([i])


def cursor_pos():
    pt = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def emergency_hotkey_pressed() -> bool:
    g = user32.GetAsyncKeyState
    return all(g(k) & 0x8000 for k in (0x11, 0x12, 0x10, 0x08))  # Ctrl+Alt+Shift+Backspace


class GuiGuard:
    """GUI 동작 중 사용자 개입 감지. 마우스 개입 → 전역 강제 중지(user_stop) 호출.
    비상 단축키는 HotkeyWatcher 가 전역으로 감지해 ctx.cancel 을 세운다."""

    def __init__(self, ctx):
        self.ctx = ctx
        self.reason = None
        self._stop = threading.Event()
        self._lock = threading.Lock()
        p = cursor_pos()
        self._allowed = [(p, float("inf"))]
        cfg = BRIDGE.cfg if BRIDGE else None
        self.MOVE_PX = int(cfg.get("stop", "mouse_threshold_px", default=100)) if cfg else 100
        self.mouse_detect = bool(cfg.get("stop", "mouse_detect", default=True)) if cfg else True

    def set_expected(self, x, y):
        with self._lock:
            old = self._allowed[0][0]
            self._allowed = [((x, y), float("inf")), (old, time.time() + 0.4)]

    def __enter__(self):
        self._t = threading.Thread(target=self._run, daemon=True, name="gui-guard")
        self._t.start()
        return self

    def __exit__(self, *a):
        self._stop.set()
        self._t.join(0.5)

    def _run(self):
        while not self._stop.is_set():
            if self.ctx.cancel.is_set():
                self.reason = "stopped" if getattr(self.ctx, "stopped_by_user", None) else "cancel"
                return
            if self.mouse_detect:
                cx, cy = cursor_pos()
                now = time.time()
                with self._lock:
                    allowed = [p for p, exp in self._allowed if exp > now]
                if allowed and min(math.hypot(cx - x, cy - y) for x, y in allowed) > self.MOVE_PX:
                    self.reason = "stopped"
                    detail = f"현재 {cx},{cy}; 예상 {allowed[0]}; 임계값 {self.MOVE_PX}px"
                    log.warning("GUI 동작 중 사용자 마우스 이동 감지: %s", detail)
                    if BRIDGE:
                        BRIDGE.user_stop("mouse_move", detail)
                    else:
                        self.ctx.stopped_by_user = "mouse_move"
                    return
            time.sleep(0.03)

    def check(self):
        if self.reason == "stopped" or getattr(self.ctx, "stopped_by_user", None):
            raise BridgeError("stopped_by_user", stop_message(getattr(self.ctx, "stopped_by_user", None) or "mouse_move"))
        if self.reason == "cancel":
            raise BridgeError("cancelled", "cancel 요청으로 GUI 동작 중단")


# ================================================================ 클립보드

CF_UNICODETEXT = 13
CF_HDROP = 15
_SKIP_CF = {1, 2, 3, 7, 9, 14, 16, 17, 0x0080, 0x0082, 0x0083, 0x008E}


def clip_open(retries: int = 40):
    for _ in range(retries):
        try:
            win32clipboard.OpenClipboard()
            return
        except Exception:
            time.sleep(0.05)
    raise BridgeError("clipboard_busy", "클립보드를 열 수 없습니다")


def _make_dropfiles(files) -> bytes:
    import struct
    header = struct.pack("<IiiII", 20, 0, 0, 0, 1)
    body = ("\0".join(files) + "\0\0").encode("utf-16-le")
    return header + body


def clip_backup() -> list:
    items = []
    clip_open()
    try:
        fmt = 0
        while True:
            fmt = win32clipboard.EnumClipboardFormats(fmt)
            if not fmt:
                break
            if fmt in _SKIP_CF:
                continue
            try:
                items.append((fmt, win32clipboard.GetClipboardData(fmt)))
            except Exception:
                pass
    finally:
        win32clipboard.CloseClipboard()
    return items


def clip_restore(items: list) -> None:
    clip_open()
    try:
        win32clipboard.EmptyClipboard()
        for fmt, data in items:
            try:
                if fmt == CF_HDROP and isinstance(data, tuple):
                    data = _make_dropfiles(data)
                win32clipboard.SetClipboardData(fmt, data)
            except Exception:
                pass
    finally:
        win32clipboard.CloseClipboard()


def clip_set_text(text: str) -> None:
    clip_open()
    try:
        win32clipboard.EmptyClipboard()
        win32clipboard.SetClipboardData(CF_UNICODETEXT, text)
        for name, val in (("ExcludeClipboardContentFromMonitorProcessing", b"\0\0\0\0"),
                          ("CanIncludeInClipboardHistory", b"\0\0\0\0"),
                          ("CanUploadToCloudClipboard", b"\0\0\0\0")):
            try:
                win32clipboard.SetClipboardData(win32clipboard.RegisterClipboardFormat(name), val)
            except Exception:
                pass
    finally:
        win32clipboard.CloseClipboard()


# ================================================================ 프로세스 실행


def build_cmdline(command: str, shell: str) -> str:
    shell = (shell or "powershell").lower()
    if shell in ("powershell", "pwsh"):
        exe = "powershell.exe" if shell == "powershell" else "pwsh.exe"
        script = (
            "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
            "$OutputEncoding=[System.Text.Encoding]::UTF8;"
            "$ProgressPreference='SilentlyContinue';\n"
            f"{command}\n"
            "$__ok=$?; if ($global:LASTEXITCODE) { exit $global:LASTEXITCODE } "
            "elseif (-not $__ok) { exit 1 } else { exit 0 }"
        )
        enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
        return f"{exe} -NoProfile -NonInteractive -ExecutionPolicy Bypass -EncodedCommand {enc}"
    if shell == "cmd":
        return f'cmd.exe /d /s /c "chcp 65001 >nul & {command}"'
    raise BridgeError("bad_param", "shell 은 powershell | pwsh | cmd 중 하나")


def child_env() -> dict:
    """자식 프로세스용 환경: PyInstaller/venv 런처가 넣은 변수를 제거해 시스템 환경 그대로 전달."""
    env = os.environ.copy()
    for k in list(env):
        if k.startswith(("_PYI", "_MEI", "__PYVENV")) or k in ("TCL_LIBRARY", "TK_LIBRARY", "VIRTUAL_ENV",
                                                               "PYTHONHOME", "PYTHONPATH"):
            env.pop(k, None)
    if FROZEN and getattr(sys, "_MEIPASS", None):
        mp = os.path.normcase(sys._MEIPASS)
        env["PATH"] = os.pathsep.join(x for x in env.get("PATH", "").split(os.pathsep)
                                      if not os.path.normcase(x).startswith(mp))
    return env


def spawn(command: str, shell: str, cwd: str | None, merge_stderr: bool):
    if not command or not str(command).strip():
        raise BridgeError("bad_param", "command 가 비어 있습니다")
    cwd = cwd or str(BASE)
    if not os.path.isdir(cwd):
        raise BridgeError("cwd_not_found", f"cwd 폴더 없음: {cwd}")
    if BRIDGE:
        BRIDGE.policy_shell(command)
    env = child_env()
    env.update({"PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"})
    return subprocess.Popen(
        build_cmdline(command, shell), cwd=cwd, env=env,
        stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        creationflags=CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP)


# ================================================================ 작업(Job)


class Job:
    def __init__(self, job_id, command, shell, cwd, log_path, summary, session, auto_shot_sec):
        self.id = job_id
        self.command = command
        self.shell = shell
        self.cwd = cwd
        self.log_path = log_path
        self.summary = summary
        self.session = session
        self.auto_shot_sec = auto_shot_sec
        self.proc = None
        self.pid = None
        self.status = "starting"
        self.exit_code = None
        self.started_at = now_iso()
        self.t0 = time.time()
        self.ended_at = None
        self.elapsed = None
        self.last_line = ""
        self.line_count = 0
        self.last_shot_path = None
        self.last_shot_at = None
        self.last_shot_summary = None
        self.stop_reason = None

    def to_dict(self) -> dict:
        return {
            "job_id": self.id, "status": self.status, "exit_code": self.exit_code, "pid": self.pid,
            "command": self.command, "shell": self.shell, "cwd": self.cwd, "summary": self.summary,
            "started_at": self.started_at, "ended_at": self.ended_at,
            "elapsed_sec": round(self.elapsed if self.elapsed is not None else time.time() - self.t0, 2),
            "log_path": str(self.log_path), "line_count": self.line_count, "last_line": self.last_line,
            "auto_shot_sec": self.auto_shot_sec, "last_shot_path": self.last_shot_path,
            "last_shot_at": self.last_shot_at, "last_shot_summary": self.last_shot_summary,
            "stop_reason": self.stop_reason,
        }


# ================================================================ 컨텍스트

ACTION_KO = {
    "ping": "브리지 상태 확인", "run_shell": "명령 실행", "start_job": "백그라운드 작업 시작",
    "job_status": "작업 상태 확인", "stop_job": "작업 중지", "list_jobs": "작업 목록",
    "list_windows": "창 목록 조회", "screenshot": "스크린샷", "ui_tree": "UI 트리 조회",
    "ui_action": "UI 조작", "mouse_click": "마우스 클릭", "type_text": "텍스트 입력",
    "hotkey": "단축키 입력", "open_url": "URL 열기", "launch_app": "앱 실행", "close_app": "앱 종료",
    "restore_last_app": "종료한 앱 복구", "audio_capture": "시스템 소리 녹음·분석", "wait": "대기",
    "get_result": "이전 결과 조회", "cancel": "현재 작업 취소",
    "mouse_move": "마우스 이동", "mouse_drag": "드래그 앤 드롭", "mouse_scroll": "마우스 휠",
    "key_press": "키 누르기/떼기", "window_control": "창·모니터 제어", "clipboard": "클립보드",
    "file_ops": "파일 작업", "system_info": "시스템 정보", "system_control": "시스템 제어",
    "screen_record": "화면 녹화", "screen_ocr": "화면 OCR",
}
# 실행 중 상단 오버레이 배너를 띄우는 GUI 조작 액션
GUI_ACTIONS = {"mouse_click", "mouse_move", "mouse_drag", "mouse_scroll", "type_text", "hotkey", "key_press",
               "ui_action", "window_control"}
GUI_NO_OVERLAY_OPS = {"list_monitors", "list_explorer"}
FILE_LABEL = {"screenshot": "shot", "audio_capture": "audio"}


class Ctx:
    def __init__(self, cid, session, action, summary):
        self.id = cid
        self.session = slug(session or "default", 40)
        self.action = action
        self.summary = summary or ACTION_KO.get(action, action)
        self.short = short_id(cid)
        self.cancel = threading.Event()
        self.stopped_by_user: str | None = None
        self.t0 = time.time()

    def name(self, ext: str, label: str | None = None, extra: str | None = None) -> str:
        label = label or FILE_LABEL.get(self.action, self.action)
        tail = f"_{slug(extra)}" if extra else ""
        return f"{ts()}_{self.session}_{self.short}_{label}{tail}.{ext}"

    def tray_text(self) -> str:
        return trunc(f"[{self.action}] {self.summary}", 60)


# ================================================================ 브리지 본체

FAST_ACTIONS = {"ping", "job_status", "list_jobs", "stop_job", "list_windows", "get_result", "cancel"}
STALE_SEC = 300

DEFAULT_PROTECTED = {
    "_설명": "close_app 으로 종료를 막을 프로세스 목록입니다. 'user' 배열에 실행파일 이름(예: \"chrome.exe\")을 "
            "추가하세요. force:true 를 주면 우회할 수 있습니다(브리지 자신은 항상 보호).",
    "system": ["explorer.exe", "dwm.exe", "csrss.exe", "winlogon.exe", "wininit.exe", "services.exe",
               "lsass.exe", "smss.exe", "svchost.exe", "system", "registry", "fontdrvhost.exe",
               "sihost.exe", "ctfmon.exe", "taskhostw.exe", "startmenuexperiencehost.exe",
               "shellexperiencehost.exe", "searchhost.exe", "textinputhost.exe", "runtimebroker.exe",
               "audiodg.exe", "lsaiso.exe", "msmpeng.exe", "securityhealthservice.exe", "spoolsv.exe",
               "conhost.exe", "applicationframehost.exe"],
    "user": [],
}


class Bridge:
    version = VERSION

    def __init__(self):
        import bridge_config as bc
        self.bc = bc
        old_cfg = BASE / "config.json"
        if old_cfg.exists() and not CONFIG_FILE.exists():
            shutil.move(str(old_cfg), str(CONFIG_FILE))
        self.cfg = bc.Config(CONFIG_FILE, legacy_protected=PROTECTED_FILE)
        bc.configure_logging(log, self.cfg, BRIDGE_LOG)
        self.cfg.listeners.append(self.apply_config)
        self.ui = None
        self.held_keys: set[int] = set()
        self.held_buttons: set[str] = set()
        self.stop_lock = threading.Lock()
        self._last_stop_t = 0.0
        self.paths = {"base": str(BASE), "logs": str(LOGS), "log_file": str(BRIDGE_LOG), "config": str(CONFIG_FILE),
                      "skill": str(SKILL_FILE), "live_log": str(LIVE_LOG), "outbox": str(OUTBOX)}
        self.action_labels = ACTION_KO
        self.live = LiveLog(LIVE_LOG)
        self.state_lock = threading.RLock()
        self.state = read_json(STATE_FILE, {}) or {}
        self.state.setdefault("last_id", None)
        self.state.setdefault("recent_ids", [])
        self.state.setdefault("results_index", {})
        self.state.setdefault("jobs", {})
        # 이전 실행에서 돌던 작업은 브리지 종료 시 정리됨 → lost 표시
        for j in self.state["jobs"].values():
            if j.get("status") in ("running", "starting"):
                j["status"] = "lost"
                j["stop_reason"] = "브리지 재시작으로 추적 종료"
        self.paused = threading.Event()
        self.stop_event = threading.Event()
        self.q: queue.Queue = queue.Queue()
        self.current: Ctx | None = None
        self.last_done = self.state.get("last_completed") or "없음"
        self.jobs: dict[str, Job] = {}
        self.jobs_lock = threading.Lock()
        self.icon = None
        self.started = time.time()
        self.self_pids = {os.getpid()}
        try:
            par = psutil.Process(os.getpid()).parent()
            if par and par.name().lower().startswith("python"):
                self.self_pids.add(par.pid)
        except Exception:
            pass
        if not RECOVERY_FILE.exists():
            atomic_write_json(RECOVERY_FILE, {"entries": []})
        self.last_stop = self.state.get("last_stop")
        self.save_state()

    # ------------------------------------------------ v2: 설정·정책
    def apply_config(self, cfg=None):
        self.bc.configure_logging(log, self.cfg, BRIDGE_LOG)
        log.info("설정 적용 (mode=%s, log=%s, overlay=%s, hotkey=%s)", self.cfg.mode, self.cfg.get("log", "level"),
                 self.cfg.get("overlay", "enabled"), self.cfg.get("stop", "hotkey"))
        self.refresh_ui()

    def hotkey_text(self) -> str:
        return "+".join(x.strip().capitalize() for x in self.cfg.get("stop", "hotkey", default="").split("+"))

    def policy_app(self, process_name: str, purpose: str):
        try:
            self.cfg.check_app(process_name, purpose)
        except self.bc.PolicyError as e:
            raise BridgeError("blocked_by_policy", e.message, {"rule": e.rule, "process": process_name})

    def policy_window(self, hwnd, purpose: str = "control"):
        if hwnd:
            self.policy_app(proc_name(win32process.GetWindowThreadProcessId(hwnd)[1]), purpose)

    def policy_shell(self, command: str):
        try:
            self.cfg.check_shell(command)
        except self.bc.PolicyError as e:
            raise BridgeError("blocked_by_policy", e.message, {"rule": e.rule})

    def cfg_check_system_change(self, what: str):
        try:
            self.cfg.check_system_change(what)
        except self.bc.PolicyError as e:
            raise BridgeError("blocked_by_policy", e.message, {"rule": e.rule})

    def window_processes(self) -> set[str]:
        try:
            return {w["process"] for w in enum_windows() if w["process"] != "?"}
        except Exception:
            return set()

    def open_path(self, path):
        p = Path(path)
        if not p.exists() and p.name == "SKILL.md":
            gen_skill()
        if not p.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
            p.touch()
        os.startfile(str(p))

    def gen_skill(self):
        return gen_skill()

    def autostart_get(self) -> bool:
        return autostart_status()["enabled"]

    def autostart_set(self, on: bool):
        autostart_set(on)

    # ------------------------------------------------ v2: 사용자 강제 중지
    def user_stop(self, reason: str, detail: str = ""):
        """비상 단축키 / 마우스 개입 / 트레이 메뉴 → 진행 작업 중단 + 대기열 비우기 + 즉시 기록."""
        with self.stop_lock:
            if time.time() - self._last_stop_t < 1.0:
                return
            self._last_stop_t = time.time()
        ctx = self.current
        drained = []
        while True:
            try:
                drained.append(self.q.get_nowait())
            except queue.Empty:
                break
        if ctx:
            ctx.stopped_by_user = reason
            ctx.cancel.set()
        self.release_inputs()
        stopped_jobs = []
        if self.cfg.get("stop", "stop_jobs", default=False):
            for j in self.running_jobs():
                stop_job_obj(self, j, "사용자 강제 중지")
                stopped_jobs.append(j.id)
        auto_pause = bool(self.cfg.get("stop", "auto_pause", default=True))
        if auto_pause:
            self.paused.set()
        rec = {"stopped_by_user": True, "reason": reason, "detail": detail, "stopped_at": now_iso(),
               "stopped_id": ctx.id if ctx else None, "stopped_action": ctx.action if ctx else None,
               "stopped_summary": ctx.summary if ctx else None,
               "cleared_queue_ids": [c.id for c, _ in drained], "stopped_jobs": stopped_jobs,
               "auto_paused": auto_pause}
        self.last_stop = rec
        with self.state_lock:
            self.state["last_stop"] = rec
        rctx = ctx or Ctx(f"stop_{ts()}", "bridge", "stop", "사용자 강제 중지")
        res = self.base_res(rctx, "error", error="stopped_by_user", message=stop_message(reason),
                            text_summary=stop_summary(reason), finished_at=now_iso(), data={"last_stop": rec})
        res["bridge"] = {"paused": self.paused.is_set(), "queue": 0, "running_jobs": len(self.running_jobs())}
        self.write_res(res)
        for dctx, _ in drained:  # 비운 명령도 결과 보관
            r = self.base_res(dctx, "error", error="stopped_by_user", message=stop_message(reason) + " (대기열에서 취소됨)",
                              text_summary=stop_summary(reason), finished_at=now_iso(), data={"last_stop": rec})
            arch = RESULTS / dctx.name("json", label=dctx.action)
            r["result_path"] = str(arch)
            atomic_write_json(arch, r)
            with self.state_lock:
                self.state["results_index"][dctx.id] = str(arch)
        log.warning("사용자 강제 중지 (%s %s): 중단 id=%s action=%s, 대기열 %d개 취소, 작업 중지 %s, 자동 일시정지=%s",
                    reason, detail, rec["stopped_id"], rec["stopped_action"], len(drained), stopped_jobs, auto_pause)
        if self.ui:
            self.ui.flash_stop()
        self.save_state()
        self.refresh_ui()

    def release_inputs(self):
        for vk in list(self.held_keys) + [0x11, 0x12, 0x10, 0x5B]:
            if vk in self.held_keys or user32.GetAsyncKeyState(vk) & 0x8000:
                try:
                    key_event(vk, True)
                except Exception:
                    pass
        self.held_keys.clear()
        for btn in list(self.held_buttons):
            try:
                mouse_button(btn, True)
            except Exception:
                pass
        self.held_buttons.clear()

    def hotkey_loop(self):
        was = False
        while not self.stop_event.is_set():
            try:
                vks = self.bc.parse_hotkey(self.cfg.get("stop", "hotkey", default="ctrl+alt+shift+backspace"))
            except ValueError:
                vks = [0x11, 0x12, 0x10, 0x08]
            now = all(user32.GetAsyncKeyState(v) & 0x8000 for v in vks)
            if now and not was:
                log.warning("비상 강제 중지 단축키 감지 (%s)", self.hotkey_text())
                self.user_stop("hotkey", self.hotkey_text())
            was = now
            time.sleep(0.04)

    def control_loop(self):
        """1초마다: config.json 외부 수정 핫 리로드, --stop 요청 확인, 하루 1번 오래된 로그 정리."""
        last_clean = 0.0
        while not self.stop_event.wait(1.0):
            try:
                self.cfg.watch_once()
                if STOP_REQUEST.exists():
                    STOP_REQUEST.unlink(missing_ok=True)
                    self.shutdown("--stop 요청")
                    return
                if SETTINGS_REQUEST.exists():
                    SETTINGS_REQUEST.unlink(missing_ok=True)
                    self.open_settings()
                if time.time() - last_clean > 86400:
                    last_clean = time.time()
                    n = self.bc.cleanup_old_files(self.cfg, [(LOGS, "bridge.log.*"), (JOBS_DIR, "*.log"),
                                                             (RESULTS, "*.json")])
                    if n:
                        log.info("보관 기간이 지난 로그/결과 %d개 정리", n)
            except Exception:
                log.exception("control_loop 오류")

    # ------------------------------------------------ 상태 저장
    def save_state(self):
        with self.state_lock:
            self.state["updated_at"] = now_iso()
            self.state["last_completed"] = self.last_done
            atomic_write_json(STATE_FILE, self.state)

    def seen(self, cid) -> bool:
        with self.state_lock:
            return cid == self.state.get("last_id") or cid in self.state["recent_ids"]

    def mark_seen(self, cid):
        with self.state_lock:
            self.state["last_id"] = cid
            r = self.state["recent_ids"]
            r.append(cid)
            del r[:-300]
        self.save_state()

    def persist_job(self, job: Job):
        with self.state_lock:
            self.state["jobs"][job.id] = job.to_dict()
            if len(self.state["jobs"]) > 50:
                for k in list(self.state["jobs"])[:-50]:
                    del self.state["jobs"][k]
        self.save_state()

    # ------------------------------------------------ 표시
    def running_jobs(self) -> list[Job]:
        with self.jobs_lock:
            return [j for j in self.jobs.values() if j.status in ("starting", "running")]

    def status_text(self) -> str:
        if self.paused.is_set():
            return "일시정지"
        if self.current or self.running_jobs():
            return "실행 중"
        return "대기 중"

    def current_text(self) -> str:
        if self.current:
            return self.current.tray_text()
        rj = self.running_jobs()
        if rj:
            return trunc(f"[start_job] {rj[-1].summary} (백그라운드 {len(rj)}개)", 60)
        return "없음"

    def refresh_ui(self):
        st = self.status_text()
        if self.icon is not None:
            try:
                key = {"대기 중": "idle", "실행 중": "running", "일시정지": "paused"}[st]
                if getattr(self, "_icon_key", None) != key:
                    self.icon.icon = make_icon_image(key)
                    self._icon_key = key
                self.icon.title = trunc(f"PC Bridge - {st} | {self.current_text()}", 120)
                self.icon.update_menu()
            except Exception as e:
                log.debug("tray refresh 실패: %r", e)
        self.write_status()

    def write_status(self, alive: bool = True):
        atomic_write_json(STATUS_FILE, {
            "alive": alive, "version": VERSION, "pid": os.getpid(), "status": self.status_text() if alive else "종료됨",
            "paused": self.paused.is_set(), "current": self.current_text() if alive else "없음",
            "last_completed": self.last_done, "queue": self.q.qsize(),
            "running_jobs": [j.id for j in self.running_jobs()], "updated_at": now_iso(),
            "policy_mode": self.cfg.mode, "base_dir": str(BASE), "last_stop": self.last_stop,
        })

    # ------------------------------------------------ 결과 기록
    def write_res(self, res: dict):
        atomic_write_json(RES_FILE, res)

    def base_res(self, ctx: Ctx, status: str, **kw) -> dict:
        r = {"id": ctx.id, "session": ctx.session, "action": ctx.action, "summary": ctx.summary,
             "status": status, "error": None, "message": None, "started_at": now_iso(),
             "finished_at": None, "elapsed_sec": None, "text_summary": "", "shot_path": None,
             "audio_path": None, "log_path": None, "result_path": None, "data": {},
             "bridge_version": VERSION}
        r.update(kw)
        return r

    # ------------------------------------------------ 감시 루프
    def read_cmd(self):
        err = None
        for _ in range(6):  # 첫 시도 + 0.15초 간격 5회 재시도
            try:
                raw = CMD_FILE.read_bytes()
                obj = json.loads(raw.decode("utf-8-sig"))
                if not isinstance(obj, dict):
                    raise ValueError("JSON 최상위는 객체여야 함")
                return obj, raw, None
            except FileNotFoundError:
                return None, b"", None
            except (json.JSONDecodeError, UnicodeDecodeError, ValueError, PermissionError, OSError) as e:
                err = e
                time.sleep(0.15)
        return None, b"", err

    def watch_loop(self):
        last_sig = None
        first = True
        while not self.stop_event.is_set():
            try:
                try:
                    st = CMD_FILE.stat()
                    sig = (st.st_mtime_ns, st.st_size)
                except FileNotFoundError:
                    sig = None
                if sig and sig != last_sig:
                    cmd, raw, err = self.read_cmd()
                    last_sig = sig
                    if cmd is not None:
                        self.accept(cmd, raw, st.st_mtime, startup=first)
                    elif err is not None:
                        log.warning("cmd_latest.json 파싱 실패: %r", err)
                        ctx = Ctx(f"invalid_{ts()}", "bridge", "invalid", "잘못된 명령 파일")
                        self.write_res(self.base_res(ctx, "error", error="invalid_json", message=str(err),
                                                     finished_at=now_iso(),
                                                     text_summary=f"cmd_latest.json 을 JSON으로 읽지 못함: {err}"))
                first = False
            except Exception:
                log.exception("watch_loop 오류")
            self.stop_event.wait(0.2)

    def accept(self, cmd: dict, raw: bytes, mtime: float, startup: bool):
        cid = str(cmd.get("id") or "").strip() or ("auto_" + hashlib.sha1(raw).hexdigest()[:12])
        if self.seen(cid):
            return
        action = str(cmd.get("action") or "").strip()
        ctx = Ctx(cid, cmd.get("session"), action, cmd.get("summary"))
        self.mark_seen(cid)  # 수신 즉시 기록 → 재시작 시 재실행 방지
        if startup and time.time() - mtime > STALE_SEC:
            log.info("오래된 명령 건너뜀: %s", cid)
            self.write_res(self.base_res(ctx, "error", error="stale_command_skipped", finished_at=now_iso(),
                                         message=f"브리지가 꺼져 있던 동안 {int(time.time() - mtime)}초 전에 작성된 명령이라 실행하지 않음. 필요하면 새 id로 다시 보내세요.",
                                         text_summary="오래된 명령이라 실행 안 함 (새 id로 재전송 필요)"))
            return
        if action not in HANDLERS:
            self.write_res(self.base_res(ctx, "error", error="unknown_action", finished_at=now_iso(),
                                         message=f"지원 action: {', '.join(sorted(HANDLERS))}",
                                         text_summary=f"알 수 없는 action: {action!r}"))
            return
        params = cmd.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        log.info("명령 수신 id=%s action=%s summary=%s", cid, action, ctx.summary)
        if log.isEnabledFor(logging.DEBUG):
            log.debug("params id=%s: %s", cid, json.dumps(
                self.bc.mask_params(params, self.cfg.get("log", "mask_sensitive", default=True)), ensure_ascii=False)[:4000])
        if action in FAST_ACTIONS:
            threading.Thread(target=self.execute, args=(ctx, params, True), daemon=True,
                             name=f"fast-{action}").start()
            return
        if self.current is not None or not self.q.empty():
            self.write_res(self.base_res(ctx, "queued", text_summary=(
                f"대기열 등록 — 현재 실행 중: {self.current.tray_text() if self.current else '?'} "
                f"(대기 {self.q.qsize() + 1}개). 끝나면 이 id로 결과가 갱신됨"),
                data={"waiting_for": self.current.id if self.current else None}))
        self.q.put((ctx, params))

    def worker_loop(self):
        while not self.stop_event.is_set():
            try:
                ctx, params = self.q.get(timeout=0.3)
            except queue.Empty:
                continue
            if self.paused.is_set():
                self.write_res(self.base_res(ctx, "paused", text_summary="브리지 일시정지 중 — 트레이에서 '재개'하면 실행됩니다"))
                while self.paused.is_set() and not self.stop_event.is_set():
                    time.sleep(0.2)
                if self.stop_event.is_set():
                    break
            self.execute(ctx, params, False)

    # ------------------------------------------------ 실행
    def execute(self, ctx: Ctx, params: dict, fast: bool):
        res = self.base_res(ctx, "running", text_summary=f"[{ctx.action}] {ctx.summary} — 실행 중")
        self.write_res(res)
        if not fast:
            self.current = ctx
            self.refresh_ui()
        overlay = (ctx.action in GUI_ACTIONS and str(params.get("op", "")).lower() not in GUI_NO_OVERLAY_OPS
                   and self.ui is not None)
        try:
            try:
                self.cfg.check_action(ctx.action)
            except self.bc.PolicyError as e:
                raise BridgeError("blocked_by_policy", e.message, {"rule": e.rule})
            if overlay:
                self.ui.show_overlay(ctx.action, ctx.summary)
                time.sleep(0.05)
            out = HANDLERS[ctx.action](self, ctx, params) or {}
            res["status"] = out.pop("status", "ok")
            for k in ("text_summary", "shot_path", "audio_path", "log_path", "error", "message"):
                if k in out:
                    res[k] = out.pop(k)
            res["data"] = out.pop("data", {})
        except BridgeError as e:
            res.update(status="error", error=e.code, message=e.message, data=e.data)
        except Exception as e:  # noqa: BLE001
            log.exception("action %s 예외", ctx.action)
            res.update(status="error", error="exception", message=repr(e),
                       data={"traceback": traceback.format_exc()[-3000:]})
        finally:
            if overlay:
                self.ui.hide_overlay()
        if ctx.stopped_by_user:  # 강제 중지된 명령은 결과가 무엇이든 stopped_by_user 로 기록
            partial = res.get("data") or {}
            res.update(status="error", error="stopped_by_user", message=stop_message(ctx.stopped_by_user),
                       text_summary=stop_summary(ctx.stopped_by_user),
                       data={"last_stop": self.last_stop, "partial": partial,
                             "legacy_error": "interrupted_by_user"})
        if res["status"] == "error" and (not res["text_summary"] or res["text_summary"].endswith("실행 중")):
            res["text_summary"] = f"[{ctx.action}] 실패: {res['error']} — {res['message'] or ''}"
        res["finished_at"] = now_iso()
        res["elapsed_sec"] = round(time.time() - ctx.t0, 3)
        archive = RESULTS / ctx.name("json", label=ctx.action)
        res["result_path"] = str(archive)
        res["bridge"] = {"paused": self.paused.is_set(), "queue": self.q.qsize(),
                         "running_jobs": len(self.running_jobs())}
        self.write_res(res)
        atomic_write_json(archive, res)
        with self.state_lock:
            idx = self.state["results_index"]
            idx[ctx.id] = str(archive)
            for k in list(idx)[:-300]:
                del idx[k]
        mark = "✓" if res["status"] == "ok" else "✗"
        self.last_done = trunc(f"{mark} [{ctx.action}] {ctx.summary} ({res['elapsed_sec']:.1f}s)", 60)
        if not fast:
            self.current = None
        self.save_state()
        self.refresh_ui()
        log.info("명령 완료 id=%s status=%s err=%s %.2fs", ctx.id, res["status"], res["error"], res["elapsed_sec"])
        self._prune_results()

    def _prune_results(self, keep: int = 500):
        try:
            files = sorted(RESULTS.glob("*.json"))
            for f in files[:-keep]:
                f.unlink(missing_ok=True)
        except Exception:
            pass

    # ------------------------------------------------ 하트비트
    def heartbeat_loop(self):
        while not self.stop_event.wait(15):
            self.refresh_ui()

    # ------------------------------------------------ 트레이 콜백
    def toggle_pause(self, icon=None, item=None):
        if self.paused.is_set():
            self.paused.clear()
            log.info("재개")
        else:
            self.paused.set()
            log.info("일시정지")
        self.refresh_ui()

    def tray_restore(self, icon=None, item=None):
        def run():
            try:
                r = restore_entry(0)
                msg = f"다시 열었습니다: {r.get('name')}"
            except BridgeError as e:
                msg = f"복구 실패: {e.message or e.code}"
            except Exception as e:  # noqa: BLE001
                msg = f"복구 실패: {e!r}"
            log.info("트레이 복구: %s", msg)
            try:
                self.icon.notify(msg, "PC Bridge")
            except Exception:
                pass
        threading.Thread(target=run, daemon=True).start()

    def open_logs(self, icon=None, item=None):
        os.startfile(str(LOGS))

    def open_settings(self, icon=None, item=None):
        if self.ui:
            self.ui.open_settings()

    def tray_stop(self, icon=None, item=None):
        threading.Thread(target=self.user_stop, args=("tray", "트레이 메뉴"), daemon=True).start()

    def open_skill(self, icon=None, item=None):
        self.open_path(SKILL_FILE)

    def open_base(self, icon=None, item=None):
        os.startfile(str(BASE))

    def tray_exit(self, icon=None, item=None):
        threading.Thread(target=self.shutdown, args=("트레이 메뉴",), daemon=True).start()

    def shutdown(self, reason: str):
        if self.stop_event.is_set():
            return
        log.info("브리지 종료 시작 (%s)", reason)
        self.stop_event.set()
        if self.current:
            self.current.cancel.set()
        for j in self.running_jobs():
            stop_job_obj(self, j, "브리지 종료로 정리")
        time.sleep(0.3)
        self.save_state()
        self.write_status(alive=False)
        self.live.close()
        self.release_inputs()
        if self.ui:
            self.ui.stop()
        log.info("브리지 종료 완료")
        if self.icon is not None:
            try:
                self.icon.visible = False
                self.icon.stop()
            except Exception:
                pass

    # ------------------------------------------------ 시작
    def start_threads(self):
        for fn, name in ((self.watch_loop, "watcher"), (self.worker_loop, "worker"),
                         (self.heartbeat_loop, "heartbeat"), (self.hotkey_loop, "hotkey"),
                         (self.control_loop, "control")):
            threading.Thread(target=fn, daemon=True, name=name).start()


# ================================================================ action 구현


def act_ping(b: Bridge, ctx, p):
    act = active_window()
    rj = b.running_jobs()
    data = {"bridge": "alive", "version": VERSION, "pid": os.getpid(), "status": b.status_text(),
            "paused": b.paused.is_set(), "busy": b.current.tray_text() if b.current else None,
            "queue": b.q.qsize(), "running_jobs": len(rj), "running_job_ids": [j.id for j in rj],
            "active_window": {k: act.get(k) for k in ("title", "process", "hwnd")},
            "uptime_sec": round(time.time() - b.started, 1), "python": sys.version.split()[0],
            "base_dir": str(BASE), "live_log": str(LIVE_LOG), "policy_mode": b.cfg.mode,
            "last_stop": b.last_stop, "frozen": FROZEN}
    return {"data": data, "text_summary": (
        f"브리지 정상 ({b.status_text()}), 실행 중 작업 {len(rj)}개, 대기열 {b.q.qsize()}개, "
        f"활성 창: \"{act.get('title', '')}\" ({act.get('process', '')})")}


def act_run_shell(b: Bridge, ctx: Ctx, p):
    command = p.get("command")
    shell = p.get("shell", "powershell")
    timeout = p_float(p, "timeout", 60, 1, 600)
    log_path = JOBS_DIR / ctx.name("log")
    proc = spawn(command, shell, p.get("cwd"), merge_stderr=False)
    out_lines: collections.deque = collections.deque(maxlen=4000)
    err_lines: collections.deque = collections.deque(maxlen=4000)
    flock = threading.Lock()
    logf = open(log_path, "w", encoding="utf-8", buffering=1, newline="\n")
    header = f"===== {now_iso()} [run_shell] id={ctx.id} shell={shell} cwd={p.get('cwd') or BASE} ====="
    logf.write(header + "\n$ " + str(command) + "\n")
    b.live.write(header)
    b.live.write("$ " + str(command))

    def pump(stream, sink, tag):
        for raw in iter(stream.readline, b""):
            line = decode_line(raw).rstrip("\r\n")
            sink.append(line)
            with flock:
                logf.write(tag + line + "\n")
            b.live.write(tag + line)
        stream.close()

    t1 = threading.Thread(target=pump, args=(proc.stdout, out_lines, ""), daemon=True)
    t2 = threading.Thread(target=pump, args=(proc.stderr, err_lines, "[stderr] "), daemon=True)
    t1.start(); t2.start()
    deadline = time.time() + timeout
    timed_out = cancelled = False
    while proc.poll() is None:
        if time.time() > deadline:
            timed_out = True
            kill_tree(proc.pid)
            break
        if ctx.cancel.is_set() or b.stop_event.is_set():
            cancelled = True
            kill_tree(proc.pid)
            break
        time.sleep(0.05)
    try:
        proc.wait(5)
    except subprocess.TimeoutExpired:
        pass
    t1.join(3); t2.join(3)
    code = proc.returncode
    elapsed = time.time() - ctx.t0
    footer = f"===== exit_code={code} elapsed={elapsed:.2f}s{' TIMEOUT' if timed_out else ''}{' CANCELLED' if cancelled else ''} ====="
    with flock:
        logf.write(footer + "\n")
    logf.close()
    b.live.write(footer)
    stdout = "\n".join(out_lines)[-30000:]
    stderr = "\n".join(err_lines)[-15000:]
    last = next((l for l in reversed(out_lines) if l.strip()), "") or next(
        (l for l in reversed(err_lines) if l.strip()), "")
    data = {"exit_code": code, "stdout": stdout, "stderr": stderr, "timed_out": timed_out,
            "cancelled": cancelled, "shell": shell, "cwd": p.get("cwd") or str(BASE),
            "stdout_lines": len(out_lines), "stderr_lines": len(err_lines), "elapsed_sec": round(elapsed, 2)}
    summary = f"exit_code={code}, {elapsed:.1f}초, 출력 {len(out_lines)}줄/오류 {len(err_lines)}줄, 마지막 줄: {trunc(last, 200)}"
    r = {"data": data, "log_path": str(log_path), "text_summary": summary}
    if timed_out:
        r.update(status="error", error="timeout", message=f"{timeout:.0f}초 시간 초과로 강제 종료",
                 text_summary="시간 초과! " + summary)
    elif cancelled:
        r.update(status="error", error="cancelled", message="취소됨", text_summary="취소됨. " + summary)
    elif code != 0:
        r.update(status="error", error="nonzero_exit", message=f"exit_code={code}")
    return r


def _job_reader(b: Bridge, job: Job, logf):
    try:
        for raw in iter(job.proc.stdout.readline, b""):
            line = decode_line(raw).rstrip("\r\n")
            job.line_count += 1
            if line.strip():
                job.last_line = line
            logf.write(line + "\n")
            b.live.write(f"[{job.id}] {line}")
    finally:
        try:
            job.proc.stdout.close()
        except Exception:
            pass


def _job_waiter(b: Bridge, job: Job, logf, timeout):
    reader = threading.Thread(target=_job_reader, args=(b, job, logf), daemon=True, name=f"{job.id}-reader")
    reader.start()
    deadline = time.time() + timeout if timeout else None
    while job.proc.poll() is None:
        if deadline and time.time() > deadline:
            job.stop_reason = f"timeout {timeout}s"
            job.status = "timeout"
            kill_tree(job.proc.pid)
            break
        time.sleep(0.2)
    try:
        job.proc.wait(5)
    except subprocess.TimeoutExpired:
        pass
    reader.join(5)
    job.exit_code = job.proc.returncode
    job.ended_at = now_iso()
    job.elapsed = time.time() - job.t0
    if job.status in ("running", "starting"):
        job.status = "finished" if job.exit_code == 0 else "failed"
    footer = f"===== [{job.id}] {job.status} exit_code={job.exit_code} elapsed={job.elapsed:.2f}s ====="
    try:
        logf.write(footer + "\n")
        logf.close()
    except Exception:
        pass
    b.live.write(footer)
    b.persist_job(job)
    b.refresh_ui()


def _job_autoshot(b: Bridge, job: Job):
    interval = job.auto_shot_sec
    path = SHOTS / f"{Path(job.log_path).stem}_autoshot.png"
    while job.status in ("starting", "running") and not b.stop_event.is_set():
        if b.stop_event.wait(interval):
            break
        if job.status not in ("starting", "running"):
            break
        try:
            img, _ = grab_screen()
            img.save(path)
            text, _d = screen_text_summary(None, uia_budget=1.5)
            job.last_shot_path = str(path)
            job.last_shot_at = now_iso()
            job.last_shot_summary = text
            atomic_write_json(AUTOSHOT_FILE, {"job_id": job.id, "shot_path": str(path), "updated_at": job.last_shot_at,
                                              "job_status": job.status, "job_last_line": job.last_line,
                                              "text_summary": text})
        except Exception as e:
            log.warning("auto_shot 실패: %r", e)


def act_start_job(b: Bridge, ctx: Ctx, p):
    command = p.get("command")
    shell = p.get("shell", "powershell")
    auto_shot = p_float(p, "auto_shot_sec", None, 3, 3600)
    timeout = p_float(p, "timeout", None, 1, 7 * 24 * 3600)
    job_id = slug(p.get("job_id") or f"job_{ts()}", 40)
    with b.jobs_lock:
        n = 2
        base_id = job_id
        while job_id in b.jobs or job_id in b.state["jobs"]:
            job_id = f"{base_id}_{n}"
            n += 1
    log_path = JOBS_DIR / ctx.name("log", extra=job_id)
    job = Job(job_id, command, shell, p.get("cwd") or str(BASE), log_path, ctx.summary, ctx.session, auto_shot)
    proc = spawn(command, shell, p.get("cwd"), merge_stderr=True)
    job.proc = proc
    job.pid = proc.pid
    job.status = "running"
    logf = open(log_path, "w", encoding="utf-8", buffering=1, newline="\n")
    header = f"===== {now_iso()} [{job_id}] start shell={shell} cwd={job.cwd} ====="
    logf.write(header + "\n$ " + str(command) + "\n")
    b.live.write(header)
    b.live.write(f"[{job_id}] $ {command}")
    with b.jobs_lock:
        b.jobs[job_id] = job
    b.persist_job(job)
    threading.Thread(target=_job_waiter, args=(b, job, logf, timeout), daemon=True, name=f"{job_id}-wait").start()
    if auto_shot:
        threading.Thread(target=_job_autoshot, args=(b, job), daemon=True, name=f"{job_id}-shot").start()
    return {"data": job.to_dict(), "log_path": str(log_path),
            "text_summary": f"백그라운드 작업 {job_id} 시작 (pid {proc.pid}). job_status 로 확인하세요. 로그: {log_path}"}


def _get_job(b: Bridge, p) -> tuple[Job | None, dict | None]:
    jid = p.get("job_id")
    with b.jobs_lock:
        if not jid:
            if b.jobs:
                return list(b.jobs.values())[-1], None
            if b.state["jobs"]:
                return None, list(b.state["jobs"].values())[-1]
            raise BridgeError("job_not_found", "작업이 없습니다")
        if jid in b.jobs:
            return b.jobs[jid], None
    if jid in b.state["jobs"]:
        return None, b.state["jobs"][jid]
    raise BridgeError("job_not_found", f"job_id {jid} 없음")


def act_job_status(b: Bridge, ctx, p):
    n = p_int(p, "tail_lines", 100, 1, 2000)
    job, old = _get_job(b, p)
    d = job.to_dict() if job else dict(old)
    tail = tail_file(Path(d["log_path"]), n)
    d["tail_lines"] = tail
    last = d.get("last_line") or (tail[-1] if tail else "")
    text = (f"작업 {d['job_id']}: {d['status']}, exit_code={d.get('exit_code')}, 경과 {d.get('elapsed_sec')}초, "
            f"마지막 줄: {trunc(last, 200)}")
    if d.get("last_shot_summary"):
        text += f"\n[자동 스크린샷 {d.get('last_shot_at')}] {d['last_shot_summary']}"
    return {"data": d, "log_path": d["log_path"], "shot_path": d.get("last_shot_path"), "text_summary": text}


def stop_job_obj(b: Bridge, job: Job, reason: str):
    if job.status in ("starting", "running"):
        job.status = "stopped"
        job.stop_reason = reason
        try:
            kill_tree(job.proc.pid)
        except Exception:
            pass


def act_stop_job(b: Bridge, ctx, p):
    job, old = _get_job(b, p)
    if not job:
        return {"data": old, "text_summary": f"작업 {old['job_id']} 은 이미 {old['status']} 상태"}
    was = job.status
    stop_job_obj(b, job, "stop_job 요청")
    for _ in range(50):
        if job.ended_at:
            break
        time.sleep(0.1)
    return {"data": job.to_dict(), "log_path": str(job.log_path),
            "text_summary": f"작업 {job.id}: {was} → {job.status}"}


def act_list_jobs(b: Bridge, ctx, p):
    with b.jobs_lock:
        cur = {k: j.to_dict() for k, j in b.jobs.items()}
    allj = dict(b.state["jobs"])
    allj.update(cur)
    items = list(allj.values())[-50:]
    running = [j for j in items if j["status"] == "running"]
    text = f"작업 {len(items)}개 (실행 중 {len(running)}): " + " | ".join(
        f"{j['job_id']}={j['status']}" for j in items[-10:])
    return {"data": {"jobs": items}, "text_summary": text}


def act_list_windows(b: Bridge, ctx, p):
    wins = enum_windows(p_bool(p, "include_untitled", False))
    act = active_window()
    lines = [f"{'[활성] ' if w['foreground'] else ''}{trunc(w['title'], 50)} ({w['process']}, hwnd={w['hwnd']}, "
             f"{w['x']},{w['y']} {w['width']}x{w['height']}{', 최소화' if w['minimized'] else ''})" for w in wins]
    return {"data": {"windows": wins, "count": len(wins), "active_window": act},
            "text_summary": f"열린 창 {len(wins)}개, 활성: \"{act.get('title', '')}\"\n" + "\n".join(lines[:40])}


def act_screenshot(b: Bridge, ctx, p):
    targeted = any(p.get(k) for k in ("window_title", "hwnd", "process"))
    hwnd = find_window(p) if targeted else None
    warnings = []
    method = "screen"
    origin = None
    winfo = None
    if hwnd:
        winfo = window_info(hwnd, win32gui.GetForegroundWindow())
        img = None
        if p_bool(p, "background", False):
            method = "printwindow"
            try:
                img = capture_printwindow(hwnd)
            except Exception as e:
                warnings.append(f"PrintWindow 실패: {e!r}")
            if img is None or is_blank(img):
                warnings.append("PrintWindow 결과가 비어 있어 화면 캡처로 대체")
                img = None
        if img is None:
            if winfo["minimized"]:
                raise BridgeError("window_minimized", "최소화된 창입니다. background:true 로 시도하거나 먼저 창을 복원하세요")
            method = "screen_crop"
            img, origin = grab_screen((winfo["x"], winfo["y"], winfo["x"] + winfo["width"], winfo["y"] + winfo["height"]))
            if not winfo["foreground"]:
                warnings.append("대상 창이 활성 창이 아니어서 다른 창에 가려졌을 수 있음 (background:true 권장)")
    else:
        img, origin = grab_screen()
    full_size = img.size
    mw = p_int(p, "max_width", None, 200, 10000)
    if mw and img.width > mw:
        img = img.resize((mw, int(img.height * mw / img.width)), Image.LANCZOS)
    path = SHOTS / ctx.name("png")
    img.save(path)
    text, sdata = screen_text_summary(hwnd, uia_budget=p_float(p, "ui_text_budget", 2.0, 0.5, 10))
    head = f"스크린샷 저장 ({method}, {full_size[0]}x{full_size[1]}"
    head += f", 저장 크기 {img.width}x{img.height})" if img.size != full_size else ")"
    if winfo:
        head += f" 대상 창: \"{winfo['title']}\" ({winfo['process']})"
    if warnings:
        head += " ⚠ " + "; ".join(warnings)
    data = {"method": method, "size": list(full_size), "saved_size": list(img.size), "origin": origin,
            "target_window": winfo, "warnings": warnings, **sdata}
    return {"shot_path": str(path), "data": data, "text_summary": head + "\n" + text}


UIA_PATTERNS = [("invoke", "InvokePattern"), ("value", "ValuePattern"), ("toggle", "TogglePattern"),
                ("select", "SelectionItemPattern"), ("expand", "ExpandCollapsePattern"), ("text", "TextPattern")]


def act_ui_tree(b: Bridge, ctx, p):
    hwnd = find_window(p)
    max_depth = p_int(p, "max_depth", 4, 1, 15)
    max_nodes = p_int(p, "max_nodes", 400, 10, 3000)
    with_patterns = p_bool(p, "patterns", True)
    winfo = window_info(hwnd, win32gui.GetForegroundWindow())

    def fn(auto):
        root = auto.ControlFromHandle(int(hwnd))
        count = [0]
        lines: list[str] = []
        pats = [(n, getattr(auto.PatternId, pid)) for n, pid in UIA_PATTERNS]

        def node(c, path, depth):
            count[0] += 1
            try:
                r = c.BoundingRectangle
                rect = [r.left, r.top, r.right, r.bottom]
            except Exception:
                rect = None
            d = {"path": path, "type": c.ControlTypeName.replace("Control", ""), "name": trunc(c.Name or "", 200),
                 "automation_id": c.AutomationId, "class": c.ClassName, "rect": rect}
            try:
                d["enabled"] = bool(c.IsEnabled)
            except Exception:
                pass
            if with_patterns:
                ps = []
                for n, pid in pats:
                    try:
                        if c.GetPattern(pid):
                            ps.append(n)
                    except Exception:
                        pass
                d["patterns"] = ps
            lines.append("  " * depth + f"{path or '(root)'} [{d['type']}] \"{trunc(d['name'], 60)}\""
                         + (f" id={d['automation_id']}" if d['automation_id'] else "")
                         + (f" {{{','.join(d.get('patterns', []))}}}" if d.get("patterns") else ""))
            if depth < max_depth and count[0] < max_nodes:
                kids = []
                try:
                    children = c.GetChildren()
                except Exception:
                    children = []
                for i, k in enumerate(children):
                    if count[0] >= max_nodes:
                        d["truncated"] = True
                        break
                    kids.append(node(k, f"{path}.{i}" if path else str(i), depth + 1))
                if kids:
                    d["children"] = kids
            return d

        tree = node(root, "", 0)
        return tree, lines, count[0]

    tree, lines, n = run_uia(fn, timeout=p_float(p, "timeout", 20, 3, 120))
    text = (f"UI 트리: \"{winfo['title']}\" ({winfo['process']}) 노드 {n}개 (max_depth={max_depth}). "
            f"ui_action 의 path 로 path 값을 쓰세요.\n" + "\n".join(lines[:150]))
    return {"data": {"window": winfo, "node_count": n, "tree": tree}, "text_summary": text}


def _uia_resolve(auto, root, p):
    path = p.get("path")
    if path not in (None, ""):
        c = root
        for part in str(path).split("."):
            kids = c.GetChildren()
            i = int(part)
            if i >= len(kids):
                raise BridgeError("element_not_found", f"path {path} 에서 인덱스 {i} 없음 (자식 {len(kids)}개)")
            c = kids[i]
        return c
    name = p.get("name")
    aid = p.get("automation_id")
    ctype = p.get("control_type")
    if not (name or aid or ctype):
        raise BridgeError("bad_param", "path 또는 name/automation_id/control_type 중 하나 필요")
    exact = p_bool(p, "exact", False)
    want_index = int(p.get("index", 0))
    max_depth = int(p.get("search_depth", 15))
    found = 0
    stack = [(root, 0)]
    start = time.time()
    while stack:
        c, d = stack.pop(0)
        if c is not root:
            try:
                ok = True
                if name:
                    cn = c.Name or ""
                    ok = (cn == name) if exact else (str(name).lower() in cn.lower())
                if ok and aid:
                    ok = c.AutomationId == aid
                if ok and ctype:
                    ok = c.ControlTypeName.replace("Control", "").lower() == str(ctype).replace("Control", "").lower()
                if ok:
                    if found == want_index:
                        return c
                    found += 1
            except Exception:
                pass
        if d < max_depth and time.time() - start < 15:
            try:
                stack.extend((k, d + 1) for k in c.GetChildren())
            except Exception:
                pass
    raise BridgeError("element_not_found", f"요소 없음 (name={name!r}, automation_id={aid!r}, control_type={ctype!r})")


def _click_at(ctx, x, y, button="left", clicks=1, restore=True):
    with GuiGuard(ctx) as g:
        g.check()
        ox, oy = cursor_pos()
        g.set_expected(x, y)
        user32.SetCursorPos(int(x), int(y))
        time.sleep(0.05)
        g.check()
        for _ in range(clicks):
            mouse_button(button, False)
            mouse_button(button, True)
            time.sleep(0.06)
        time.sleep(0.05)
        g.check()
        if restore:
            g.set_expected(ox, oy)
            user32.SetCursorPos(ox, oy)


def act_ui_action(b: Bridge, ctx, p):
    hwnd = find_window(p)
    b.policy_window(hwnd)
    op = str(p.get("op") or p.get("action") or "invoke").lower()
    text = p.get("text", "")
    allow_click = p_bool(p, "allow_click", False)

    def fn(auto):
        root = auto.ControlFromHandle(int(hwnd))
        c = _uia_resolve(auto, root, p)
        P = auto.PatternId
        info = {"type": c.ControlTypeName.replace("Control", ""), "name": c.Name, "automation_id": c.AutomationId}
        r = c.BoundingRectangle
        info["rect"] = [r.left, r.top, r.right, r.bottom]
        method = None
        value = None
        if op == "invoke":
            for pid, label, call in ((P.InvokePattern, "InvokePattern", lambda x: x.Invoke(waitTime=0.1)),
                                     (P.TogglePattern, "TogglePattern", lambda x: x.Toggle(waitTime=0.1)),
                                     (P.SelectionItemPattern, "SelectionItemPattern", lambda x: x.Select(waitTime=0.1)),
                                     (P.ExpandCollapsePattern, "ExpandCollapsePattern", lambda x: x.Expand(waitTime=0.1)),
                                     (P.LegacyIAccessiblePattern, "LegacyIAccessible.DoDefaultAction",
                                      lambda x: x.DoDefaultAction(waitTime=0.1))):
                pat = c.GetPattern(pid)
                if pat:
                    call(pat)
                    method = label
                    break
        elif op == "set_text":
            pat = c.GetPattern(P.ValuePattern)
            if pat:
                pat.SetValue(str(text), waitTime=0.1)
                method = "ValuePattern.SetValue"
            else:
                pat = c.GetPattern(P.LegacyIAccessiblePattern)
                if pat:
                    pat.SetValue(str(text), waitTime=0.1)
                    method = "LegacyIAccessible.SetValue"
        elif op == "focus":
            c.SetFocus()
            method = "SetFocus"
        elif op == "toggle":
            pat = c.GetPattern(P.TogglePattern)
            if pat:
                pat.Toggle(waitTime=0.1)
                method = "TogglePattern"
        elif op == "select":
            pat = c.GetPattern(P.SelectionItemPattern)
            if pat:
                pat.Select(waitTime=0.1)
                method = "SelectionItemPattern"
        elif op in ("expand", "collapse"):
            pat = c.GetPattern(P.ExpandCollapsePattern)
            if pat:
                (pat.Expand if op == "expand" else pat.Collapse)(waitTime=0.1)
                method = "ExpandCollapsePattern"
        elif op == "get":
            pat = c.GetPattern(P.ValuePattern)
            if pat:
                value = pat.Value
                method = "ValuePattern.Value"
            else:
                tp = c.GetPattern(P.TextPattern)
                if tp:
                    value = tp.DocumentRange.GetText(20000)
                    method = "TextPattern"
                else:
                    value = c.Name
                    method = "Name"
        else:
            raise BridgeError("bad_param", "op 은 invoke|set_text|focus|toggle|select|expand|collapse|get")
        return info, method, value

    with GuiGuard(ctx) as g:
        g.check()
        info, method, value = run_uia(fn, timeout=p_float(p, "timeout", 20, 3, 120))
        g.check()
    if method is None:
        if op == "invoke" and allow_click and info.get("rect"):
            l, t, r_, b_ = info["rect"]
            _click_at(ctx, (l + r_) // 2, (t + b_) // 2)
            method = "mouse_click(fallback)"
        elif op == "set_text" and allow_click:
            run_uia(lambda auto: _uia_resolve(auto, auto.ControlFromHandle(int(hwnd)), p).SetFocus())
            _type_text(ctx, str(text), "paste", None)
            method = "focus+paste(fallback)"
        else:
            raise BridgeError("pattern_unsupported", f"요소가 '{op}' 를 지원하지 않음. allow_click:true 로 마우스/키보드 대체 가능",
                              {"element": info})
    data = {"element": info, "op": op, "method": method}
    if value is not None:
        data["value"] = value[:20000] if isinstance(value, str) else value
    txt = f"{op} 완료 ({method}) → [{info['type']}] \"{trunc(info['name'], 60)}\""
    if value is not None:
        txt += f"\n값: {trunc(str(value), 500)}"
    return {"data": data, "text_summary": txt}


def act_mouse_click(b: Bridge, ctx, p):
    if p.get("x") is None or p.get("y") is None:
        raise BridgeError("bad_param", "x, y 필요")
    x, y = int(p["x"]), int(p["y"])
    button = str(p.get("button", "left")).lower()
    if button not in MOUSE_FLAGS:
        raise BridgeError("bad_param", "button 은 left|right|middle")
    clicks = 2 if p_bool(p, "double", False) else p_int(p, "clicks", 1, 1, 3)
    hwnd = None
    if p.get("window_title") or p.get("hwnd") or p.get("process"):
        hwnd = find_window(p)
        if p_bool(p, "relative", False):
            l, t, _, _ = window_rect(hwnd)
            x, y = l + x, t + y
    method = str(p.get("method", "real")).lower()
    b.policy_window(hwnd or win32gui.WindowFromPoint((x, y)))
    if method == "post":
        target = hwnd or win32gui.WindowFromPoint((x, y))
        cx, cy = win32gui.ScreenToClient(target, (x, y))
        child = user32.ChildWindowFromPointEx(target, wintypes.POINT(cx, cy), 0x0001 | 0x0002) or target
        if child != target:
            cx, cy = win32gui.ScreenToClient(child, (x, y))
        lp = win32api.MAKELONG(cx & 0xFFFF, cy & 0xFFFF)
        msgs = {"left": (0x0201, 0x0202, 0x0001), "right": (0x0204, 0x0205, 0x0002), "middle": (0x0207, 0x0208, 0x0010)}
        dn, up, mk = msgs[button]
        for _ in range(clicks):
            win32gui.PostMessage(child, dn, mk, lp)
            win32gui.PostMessage(child, up, 0, lp)
            time.sleep(0.05)
    else:
        if hwnd and p_bool(p, "activate", True):
            activate_window(hwnd)
        _click_at(ctx, x, y, button, clicks, p_bool(p, "restore_cursor", True))
    time.sleep(0.2)
    act = active_window()
    return {"data": {"x": x, "y": y, "button": button, "clicks": clicks, "method": method, "active_window": act},
            "text_summary": f"{button} 클릭 x{clicks} @({x},{y}) [{method}]. 현재 활성 창: \"{act.get('title', '')}\""}


def _type_text(ctx, text: str, method: str, hwnd, interval: float = 0.005, restore_delay: float = 0.4):
    if hwnd:
        if not activate_window(hwnd):
            raise BridgeError("focus_failed", "대상 창을 앞으로 가져오지 못했습니다")
    if method == "auto":
        method = "paste" if (len(text) > 40 or any(ord(ch) > 127 for ch in text)) else "unicode"
    with GuiGuard(ctx) as g:
        g.check()
        if method == "paste":
            backup = []
            try:
                backup = clip_backup()
            except Exception as e:
                log.warning("클립보드 백업 실패: %r", e)
            try:
                clip_set_text(text)
                g.check()
                key_event(0x11, False)
                key_event(0x56, False)
                key_event(0x56, True)
                key_event(0x11, True)
                time.sleep(restore_delay)
            finally:
                try:
                    clip_restore(backup)
                except Exception as e:
                    log.warning("클립보드 복원 실패: %r", e)
            g.check()
        elif method == "unicode":
            units = text.encode("utf-16-le")
            codes = [int.from_bytes(units[i:i + 2], "little") for i in range(0, len(units), 2)]
            for i, code in enumerate(codes):
                if i % 10 == 0:
                    g.check()
                if code == 10:
                    key_event(0x0D, False)
                    key_event(0x0D, True)
                elif code == 13:
                    continue
                else:
                    unicode_char(code)
                if interval:
                    time.sleep(interval)
            g.check()
        else:
            raise BridgeError("bad_param", "method 는 auto|paste|unicode")
    return method


def act_type_text(b: Bridge, ctx, p):
    text = p.get("text")
    if text is None:
        raise BridgeError("bad_param", "text 필요")
    hwnd = find_window(p) if (p.get("window_title") or p.get("hwnd") or p.get("process")) else None
    b.policy_window(hwnd or win32gui.GetForegroundWindow())
    method = _type_text(ctx, str(text), str(p.get("method", "auto")).lower(), hwnd,
                        p_float(p, "interval", 0.005, 0, 0.5), p_float(p, "restore_delay", 0.4, 0.1, 3))
    if p_bool(p, "press_enter", False):
        key_event(0x0D, False)
        key_event(0x0D, True)
    act = active_window()
    return {"data": {"chars": len(str(text)), "method": method, "active_window": act},
            "text_summary": f"{len(str(text))}자 입력 완료 ({method}{', 클립보드 백업/복원' if method == 'paste' else ''}) → \"{act.get('title', '')}\""}


def act_hotkey(b: Bridge, ctx, p):
    keys = p.get("keys")
    if not keys:
        raise BridgeError("bad_param", "keys 필요 (예: \"ctrl+s\" 또는 [\"ctrl\",\"s\"])")
    combo = keys if isinstance(keys, list) else re.split(r"\s*\+\s*", str(keys))
    vks = [vk_of(k) for k in combo if str(k)]
    repeat = p_int(p, "repeat", 1, 1, 50)
    hwnd = find_window(p) if (p.get("window_title") or p.get("hwnd") or p.get("process")) else None
    b.policy_window(hwnd or win32gui.GetForegroundWindow())
    if hwnd and not activate_window(hwnd):
        raise BridgeError("focus_failed", "대상 창을 앞으로 가져오지 못했습니다")
    with GuiGuard(ctx) as g:
        for _ in range(repeat):
            g.check()
            for vk in vks:
                key_event(vk, False)
                time.sleep(0.01)
            for vk in reversed(vks):
                key_event(vk, True)
                time.sleep(0.01)
            time.sleep(0.05)
        g.check()
    time.sleep(0.2)
    act = active_window()
    return {"data": {"keys": combo, "repeat": repeat, "active_window": act},
            "text_summary": f"단축키 {'+'.join(map(str, combo))} x{repeat} 입력. 현재 활성 창: \"{act.get('title', '')}\""}


def act_open_url(b: Bridge, ctx, p):
    url = str(p.get("url") or "").strip()
    if not url:
        raise BridgeError("bad_param", "url 필요")
    if not re.match(r"^[a-zA-Z][a-zA-Z0-9+.\-]*:", url):
        url = "https://" + url
    os.startfile(url)
    time.sleep(p_float(p, "wait", 1.5, 0, 10))
    act = active_window()
    return {"data": {"url": url, "active_window": act},
            "text_summary": f"URL 열기: {url} → 활성 창 \"{act.get('title', '')}\""}


def _launch(cmd: list[str], cwd):
    return subprocess.Popen(cmd, cwd=cwd, env=child_env(),
                            creationflags=CREATE_NEW_CONSOLE | CREATE_NEW_PROCESS_GROUP, close_fds=True)


def act_launch_app(b: Bridge, ctx, p):
    path = str(p.get("path") or p.get("app") or "").strip()
    if not path:
        raise BridgeError("bad_param", "path 필요 (예: \"notepad\", \"C:\\\\...\\\\app.exe\")")
    args = p.get("args") or []
    if isinstance(args, str):
        import shlex
        args = shlex.split(args, posix=False)
    cwd = p.get("cwd")
    if cwd and not os.path.isdir(cwd):
        raise BridgeError("cwd_not_found", cwd)
    before = {w["hwnd"] for w in enum_windows()}
    exe = path if os.path.isfile(path) else shutil.which(path)
    _nm = Path(exe or path).name
    b.policy_app(_nm if _nm.lower().endswith(".exe") or "." in _nm else _nm + ".exe", "launch")
    pid = None
    how = "Popen"
    if exe:
        pid = _launch([exe] + [str(a) for a in args], cwd).pid
    else:
        how = "ShellExecute"
        os.startfile(path, "open", " ".join(subprocess.list2cmdline([str(a)]) for a in args), cwd) if args or cwd \
            else os.startfile(path)
    new = []
    end = time.time() + p_float(p, "wait_window", 3, 0, 30)
    while time.time() < end:
        new = [w for w in enum_windows() if w["hwnd"] not in before]
        if new:
            break
        time.sleep(0.25)
    return {"data": {"path": path, "resolved": exe, "pid": pid, "method": how, "new_windows": new},
            "text_summary": f"앱 실행: {path} (pid {pid}, {how}). 새 창: " +
                            (", ".join(f"\"{w['title']}\" ({w['process']})" for w in new) or "아직 없음")}


def load_protected() -> set[str]:
    """시스템 핵심 프로세스 + 환경설정의 차단(보호) 앱 + (v1 호환) logs/protected_apps.json 의 user 목록."""
    import bridge_config as bc
    names = list(bc.SYSTEM_PROTECTED)
    if BRIDGE:
        names += BRIDGE.cfg.get("policy", "blocked_apps", default=[])
    legacy = read_json(PROTECTED_FILE, {}) or {}
    names += legacy.get("user", []) if isinstance(legacy, dict) else []
    return {bc.Config._norm(n) for n in names}


def _snapshot(pr: psutil.Process, titles: list[str]) -> dict:
    e = {"closed_at": now_iso(), "pid": pr.pid, "name": None, "exe": None, "cmdline": [], "cwd": None,
         "window_titles": titles, "restored_at": None}
    for k, fn in (("name", pr.name), ("exe", pr.exe), ("cmdline", pr.cmdline), ("cwd", pr.cwd)):
        try:
            e[k] = fn()
        except Exception:
            pass
    return e


def _windows_of(pid: int) -> list[int]:
    out = []

    def cb(h, _):
        try:
            if win32process.GetWindowThreadProcessId(h)[1] == pid and win32gui.IsWindowVisible(h):
                out.append(h)
        except Exception:
            pass
        return True

    win32gui.EnumWindows(cb, None)
    return out


def act_close_app(b: Bridge, ctx, p):
    force = p_bool(p, "force", False)
    kill = p_bool(p, "kill", False)
    wait_sec = p_float(p, "wait_sec", 5, 0, 60)
    targets: list[tuple[psutil.Process, list[int]]] = []
    if p.get("window_title") or p.get("hwnd"):
        hwnd = find_window(p)
        pid = win32process.GetWindowThreadProcessId(hwnd)[1]
        targets.append((psutil.Process(pid), [hwnd]))
    elif p.get("pid"):
        pr = psutil.Process(int(p["pid"]))
        targets.append((pr, _windows_of(pr.pid)))
    elif p.get("name") or p.get("process"):
        nm = str(p.get("name") or p.get("process")).lower()
        nm2 = nm if nm.endswith(".exe") else nm + ".exe"
        for pr in psutil.process_iter(["name"]):
            if (pr.info["name"] or "").lower() in (nm, nm2):
                targets.append((pr, _windows_of(pr.pid)))
        if not p_bool(p, "all", False):
            with_win = [t for t in targets if t[1]]
            targets = (with_win or targets)[:1]
    else:
        raise BridgeError("bad_param", "window_title | hwnd | pid | name 중 하나 필요")
    if not targets:
        raise BridgeError("process_not_found", "대상 프로세스를 찾지 못했습니다")
    protected = load_protected()
    for pr, _ in targets:
        if pr.pid in b.self_pids:
            raise BridgeError("protected_self", "브리지 자신은 close_app 으로 종료할 수 없습니다 (트레이 '브리지 종료' 사용)")
        if pr.name().lower() in protected and not force:
            raise BridgeError("protected_app", f"{pr.name()} 은 보호 목록(시스템 핵심 또는 환경설정 차단 앱)에 있습니다. "
                                               "사용자 동의 후 force:true 필요")
        if b.cfg.mode == "whitelist" and not b.cfg.app_in(pr.name(), "allowed_apps"):
            raise BridgeError("blocked_by_policy", f"화이트리스트 모드: {pr.name()} 은 허용 앱 목록에 없어 종료할 수 없습니다",
                              {"rule": "allowed_apps"})
    # 종료 전 복구 기록
    snaps = [_snapshot(pr, [win32gui.GetWindowText(h) for h in hws]) for pr, hws in targets]
    rec = read_json(RECOVERY_FILE, {"entries": []}) or {"entries": []}
    rec["entries"] = (snaps + rec.get("entries", []))[:30]
    rec["updated_at"] = now_iso()
    atomic_write_json(RECOVERY_FILE, rec)
    by_window = bool(p.get("window_title") or p.get("hwnd"))
    for pr, hws in targets:
        for h in hws:
            try:
                win32gui.PostMessage(h, win32con.WM_CLOSE, 0, 0)
            except Exception:
                pass
        if not hws and kill:
            try:
                pr.terminate()
            except Exception:
                pass
    end = time.time() + wait_sec
    results = []
    while time.time() < end:
        if by_window:
            if all(not win32gui.IsWindow(h) for _, hws in targets for h in hws):
                break
        elif all(not pr.is_running() for pr, _ in targets):
            break
        time.sleep(0.2)
    for pr, hws in targets:
        alive = pr.is_running() and (not by_window or any(win32gui.IsWindow(h) for h in hws))
        killed = False
        if alive and kill:
            try:
                pr.terminate()
                pr.wait(3)
            except Exception:
                try:
                    pr.kill()
                except Exception:
                    pass
            killed = True
            alive = pr.is_running()
        results.append({"pid": pr.pid, "name": snaps[0]["name"] if len(snaps) == 1 else None,
                        "closed": not alive, "killed": killed,
                        "note": None if not alive else "아직 실행 중 (저장 확인 창이 떠 있을 수 있음; kill:true 로 강제 종료 가능)"})
    for r_, s in zip(results, snaps):
        r_["name"] = s["name"]
    ok = all(r_["closed"] for r_ in results)
    text = "; ".join(f"{r_['name']}(pid {r_['pid']}): {'종료됨' if r_['closed'] else '실행 중'}" for r_ in results)
    out = {"data": {"results": results, "recovery_saved": snaps},
           "text_summary": f"close_app: {text}. 복구 정보 logs/recovery.json 에 저장 (restore_last_app 로 재실행 가능)"}
    if not ok:
        out.update(status="error", error="still_running", message="일부 프로세스가 아직 종료되지 않음")
    return out


def restore_entry(index: int = 0) -> dict:
    rec = read_json(RECOVERY_FILE, {"entries": []}) or {"entries": []}
    entries = rec.get("entries", [])
    if not entries:
        raise BridgeError("nothing_to_restore", "recovery.json 에 기록된 종료 앱이 없습니다")
    if index >= len(entries):
        raise BridgeError("bad_param", f"index 범위 초과 (기록 {len(entries)}개)")
    e = entries[index]
    cmd = [c for c in (e.get("cmdline") or []) if c] or ([e["exe"]] if e.get("exe") else [])
    cwd = e.get("cwd") if e.get("cwd") and os.path.isdir(e["cwd"]) else None
    pid, how = None, "Popen"
    try:
        if not cmd:
            raise OSError("cmdline 없음")
        pid = _launch(cmd, cwd).pid
    except OSError:
        how = "ShellExecute"
        target = e.get("exe") if e.get("exe") and os.path.isfile(e["exe"]) else e.get("name")
        if not target:
            raise BridgeError("restore_failed", "실행 경로 정보가 없습니다")
        try:
            os.startfile(target)
        except OSError as ex:
            raise BridgeError("restore_failed", f"재실행 실패: {ex}")
    e["restored_at"] = now_iso()
    atomic_write_json(RECOVERY_FILE, rec)
    return {"name": e.get("name"), "pid": pid, "method": how, "cmdline": cmd, "cwd": cwd,
            "window_titles": e.get("window_titles"), "closed_at": e.get("closed_at")}


def act_restore_last_app(b: Bridge, ctx, p):
    _rec = (read_json(RECOVERY_FILE, {}) or {}).get("entries", [])
    _i = p_int(p, "index", 0, 0, 29)
    if _i < len(_rec) and _rec[_i].get("name"):
        b.policy_app(_rec[_i]["name"], "launch")
    r = restore_entry(_i)
    time.sleep(p_float(p, "wait", 2, 0, 15))
    act = active_window()
    return {"data": {**r, "active_window": act},
            "text_summary": f"복구 실행: {r['name']} (pid {r['pid']}, {r['method']}), 종료 당시 창: "
                            f"{', '.join(r.get('window_titles') or []) or '-'}. 현재 활성 창: \"{act.get('title', '')}\""}


def act_wait(b: Bridge, ctx, p):
    timeout = p_float(p, "timeout", 60, 0.1, 600)
    t0 = time.time()

    def sleep_ok(sec):
        return not (ctx.cancel.wait(sec) or b.stop_event.is_set())

    if p.get("job_id"):
        jid = p["job_id"]
        while True:
            with b.jobs_lock:
                job = b.jobs.get(jid)
            if job is None:
                raise BridgeError("job_not_found", jid)
            if job.status not in ("starting", "running"):
                return {"data": job.to_dict(), "log_path": str(job.log_path),
                        "text_summary": f"작업 {jid} 완료 대기 끝: {job.status}, exit_code={job.exit_code}, {time.time() - t0:.1f}초"}
            if time.time() - t0 > timeout:
                return {"status": "error", "error": "wait_timeout", "data": job.to_dict(),
                        "text_summary": f"{timeout:.0f}초 동안 작업 {jid} 이 끝나지 않음 (계속 실행 중)"}
            if not sleep_ok(0.3):
                raise BridgeError("cancelled", "대기 취소")
    if p.get("window_title") or p.get("process"):
        until = str(p.get("until", "appear")).lower()
        while True:
            try:
                hwnd = find_window(p)
            except BridgeError:
                hwnd = None
            if (until == "appear" and hwnd) or (until == "disappear" and not hwnd):
                info = window_info(hwnd) if hwnd else None
                return {"data": {"window": info, "until": until, "waited_sec": round(time.time() - t0, 2)},
                        "text_summary": f"창 {until} 확인 ({time.time() - t0:.1f}초): {info['title'] if info else p.get('window_title')}"}
            if time.time() - t0 > timeout:
                return {"status": "error", "error": "wait_timeout",
                        "text_summary": f"{timeout:.0f}초 동안 창 '{p.get('window_title')}' {until} 조건 미충족"}
            if not sleep_ok(0.3):
                raise BridgeError("cancelled", "대기 취소")
    sec = p_float(p, "seconds", 1, 0, 600)
    if not sleep_ok(sec):
        raise BridgeError("cancelled", "대기 취소")
    return {"data": {"waited_sec": round(time.time() - t0, 2)}, "text_summary": f"{sec}초 대기 완료"}


def act_get_result(b: Bridge, ctx, p):
    rid = p.get("result_id") or p.get("target_id")
    if not rid:
        raise BridgeError("bad_param", "result_id 필요")
    path = b.state["results_index"].get(rid)
    if not path or not os.path.exists(path):
        raise BridgeError("result_not_found", f"{rid} 결과 없음")
    r = read_json(Path(path), {})
    return {"data": {"result": r}, "text_summary": f"{rid} 결과: {r.get('status')} — {trunc(r.get('text_summary', ''), 300)}"}


def act_cancel(b: Bridge, ctx, p):
    cur = b.current
    if not cur:
        return {"text_summary": "취소할 실행 중 명령이 없습니다", "data": {"cancelled": None}}
    cur.cancel.set()
    return {"text_summary": f"취소 요청: {cur.tray_text()} (id {cur.id})", "data": {"cancelled": cur.id}}


# ---------------------------------------------------------------- 오디오

BARS = "▁▂▃▄▅▆▇█"


def db_bar(db: float) -> str:
    if db <= -60:
        return "·"
    return BARS[min(7, max(0, int((db + 60) / 60 * 8)))]


def analyze_audio(samples: np.ndarray, rate: int, win_sec: float = 0.5) -> dict:
    x = samples.astype(np.float32) / 32768.0
    mono = x.mean(axis=1) if x.ndim == 2 else x
    n = len(mono)
    dur = n / rate if rate else 0
    w = max(1, int(rate * win_sec))
    timeline = []
    for i in range(0, n, w):
        seg = mono[i:i + w]
        if len(seg) == 0:
            break
        rms = float(np.sqrt(np.mean(seg ** 2)))
        db = max(-90.0, 20 * math.log10(max(rms, 1e-9)))
        pk = float(np.max(np.abs(seg)))
        pdb = max(-90.0, 20 * math.log10(max(pk, 1e-9)))
        timeline.append({"t": round(i / rate, 2), "rms_db": round(db, 1), "peak_db": round(pdb, 1), "bar": db_bar(db)})
    rms_all = float(np.sqrt(np.mean(mono ** 2))) if n else 0.0
    rms_db = max(-90.0, 20 * math.log10(max(rms_all, 1e-9)))
    peak_db = max(-90.0, 20 * math.log10(max(float(np.max(np.abs(mono))) if n else 0.0, 1e-9)))
    active = [t for t in timeline if t["rms_db"] > -50]
    active_ratio = len(active) / len(timeline) if timeline else 0
    act_std = float(np.std([t["rms_db"] for t in active])) if len(active) > 1 else 0.0

    # 스펙트럼 (Welch 평균)
    nfft = 8192 if rate >= 32000 else 4096
    sig = mono if n >= nfft else np.pad(mono, (0, nfft - n))
    hop = nfft // 2
    win = np.hanning(nfft).astype(np.float32)
    starts = range(0, len(sig) - nfft + 1, hop)
    psd = np.zeros(nfft // 2 + 1, dtype=np.float64)
    cnt = 0
    for s in starts:
        psd += np.abs(np.fft.rfft(sig[s:s + nfft] * win)) ** 2
        cnt += 1
    psd /= max(cnt, 1)
    freqs = np.fft.rfftfreq(nfft, 1 / rate)
    nyq = rate / 2

    def band(lo, hi):
        m = (freqs >= lo) & (freqs < hi)
        return float(psd[m].sum())

    total = band(20, nyq) or 1e-30
    bands = {"low_20_250": band(20, 250) / total, "mid_250_2000": band(250, 2000) / total,
             "high_2000_8000": band(2000, 8000) / total, "air_8000_plus": band(8000, nyq) / total}
    m = (freqs >= 20) & (freqs <= min(nyq, 16000))
    idx = np.where(m)[0]
    peaks = []
    tonal_ratio = 0.0
    flatness = 1.0
    centroid = 0.0
    if len(idx) > 3 and psd[idx].sum() > 0:
        pp = psd[idx]
        ff = freqs[idx]
        pdb_ = 10 * np.log10(pp + 1e-30)
        loc = np.where((pdb_[1:-1] > pdb_[:-2]) & (pdb_[1:-1] >= pdb_[2:]))[0] + 1
        order = loc[np.argsort(pdb_[loc])[::-1]] if len(loc) else []
        top = float(pdb_.max())
        picks: list[int] = []
        for i in order:
            if pdb_[i] < top - 35:
                break
            if all(abs(ff[i] - ff[j]) > max(30.0, ff[i] * 0.03) for j in picks):
                picks.append(int(i))
            if len(picks) >= 5:
                break
        peaks = [{"hz": round(float(ff[i]), 1), "rel_db": round(float(pdb_[i] - top), 1)} for i in picks]
        k = int(np.argmax(pp))
        tonal_ratio = float(pp[max(0, k - 3):k + 4].sum() / pp.sum())
        flatness = float(np.exp(np.mean(np.log(pp + 1e-30))) / (np.mean(pp) + 1e-30))
        centroid = float((ff * pp).sum() / pp.sum())

    # 상태 추정
    reasons = []
    if rms_db < -60 and peak_db < -50:
        cat, label = "silence", "무음"
        reasons.append(f"평균 {rms_db:.1f}dBFS, 최대 {peak_db:.1f}dBFS 로 매우 작음")
    elif tonal_ratio > 0.35 and flatness < 0.05 and peaks:
        cat, label = "beep", f"알림·비프음 추정 (약 {peaks[0]['hz']:.0f}Hz 단일 톤)"
        reasons.append(f"최대 피크 주변에 에너지 {tonal_ratio * 100:.0f}% 집중 (톤성)")
    elif active_ratio <= 0.35:
        cat, label = "short_sfx", "알림·비프음 추정 (짧은 효과음)"
        reasons.append(f"소리 있는 구간이 전체의 {active_ratio * 100:.0f}% 로 짧음")
    elif bands["mid_250_2000"] >= 0.4 and act_std >= 3.5:
        cat, label = "speech", "음성·영상 재생 추정 (말소리 비중 높음)"
        reasons.append(f"중음(음성) 대역 {bands['mid_250_2000'] * 100:.0f}%, 음량 변동 σ={act_std:.1f}dB (말소리 특유의 강약)")
    else:
        cat, label = "media", "음성·영상 재생 추정 (음악/배경음 등 지속 재생)"
        reasons.append(f"소리 지속 {active_ratio * 100:.0f}%, 음량 변동 σ={act_std:.1f}dB, 넓은 대역 분포")
    return {"duration_sec": round(dur, 2), "sample_rate": rate, "rms_dbfs": round(rms_db, 1),
            "peak_dbfs": round(peak_db, 1), "active_ratio": round(active_ratio, 3),
            "loudness_std_db": round(act_std, 2), "timeline": timeline,
            "waveform": "".join(t["bar"] for t in timeline),
            "bands_ratio": {k: round(v, 4) for k, v in bands.items()}, "peaks": peaks,
            "tonal_ratio": round(tonal_ratio, 3), "spectral_flatness": round(flatness, 4),
            "spectral_centroid_hz": round(centroid, 1), "category": cat, "label": label, "reasons": reasons}


def audio_text(a: dict, device: str, ch: int) -> tuple[str, str]:
    b_ = a["bands_ratio"]
    band_line = (f"저음(20~250Hz) {b_['low_20_250'] * 100:.0f}% | 중음·음성(250~2000Hz) {b_['mid_250_2000'] * 100:.0f}% | "
                 f"고음(2000~8000Hz) {b_['high_2000_8000'] * 100:.0f}% | 초고음(8000Hz+) {b_['air_8000_plus'] * 100:.0f}%")
    peak_line = ", ".join(f"{pk['hz']:.0f}Hz({pk['rel_db']:+.0f}dB)" for pk in a["peaks"]) or "없음"
    lines = [
        f"[오디오 텍스트화] 장치: {device} | {a['duration_sec']}초, {a['sample_rate']}Hz, {ch}ch",
        f"상태 추정: {a['label']} — 근거: {'; '.join(a['reasons'])}",
        f"음량: 평균 {a['rms_dbfs']} dBFS, 최대 피크 {a['peak_dbfs']} dBFS, 소리 있는 구간 {a['active_ratio'] * 100:.0f}%",
        f"파형(0.5초 단위, ·=무음 ▁~█=-60~0dB): {a['waveform']}",
        "타임라인:",
    ]
    for t in a["timeline"]:
        lines.append(f"  {t['t']:5.1f}~{t['t'] + 0.5:5.1f}s {t['bar']} {t['rms_db']:6.1f} dB (peak {t['peak_db']:.1f})")
    if a["category"] == "silence":
        lines.append("주파수 분석: 해당 없음 (무음)")
        short = f"{a['label']} | 평균 {a['rms_dbfs']}dB 최대 {a['peak_dbfs']}dB | 파형 {a['waveform']}"
        return "\n".join(lines), short
    lines += [f"주파수 대역 에너지: {band_line}",
              f"주요 피크 주파수: {peak_line}",
              f"스펙트럼 중심 {a['spectral_centroid_hz']:.0f}Hz, 평탄도 {a['spectral_flatness']:.3f} (0에 가까울수록 톤성, 1에 가까울수록 잡음성)"]
    short = (f"{a['label']} | 평균 {a['rms_dbfs']}dB 최대 {a['peak_dbfs']}dB | 파형 {a['waveform']} | "
             f"저 {b_['low_20_250'] * 100:.0f}% 중 {b_['mid_250_2000'] * 100:.0f}% 고 {b_['high_2000_8000'] * 100:.0f}% "
             f"초고 {b_['air_8000_plus'] * 100:.0f}% | 피크 {peak_line}")
    return "\n".join(lines), short


def act_audio_capture(b: Bridge, ctx, p):
    import pyaudiowpatch as pyaudio
    duration = p_float(p, "duration", 4, 0.5, 60)
    warnings = []
    pa = pyaudio.PyAudio()
    chunks: list[bytes] = []
    try:
        try:
            wasapi = pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        except OSError:
            raise BridgeError("no_wasapi", "WASAPI 를 사용할 수 없습니다")
        out_dev = pa.get_device_info_by_index(wasapi["defaultOutputDevice"])
        loop_dev = out_dev if out_dev.get("isLoopbackDevice") else None
        if loop_dev is None:
            for d in pa.get_loopback_device_info_generator():
                if out_dev["name"] in d["name"]:
                    loop_dev = d
                    break
        if loop_dev is None:
            raise BridgeError("no_loopback_device", f"기본 출력장치({out_dev['name']})의 루프백 장치를 찾지 못함")
        rate = int(loop_dev["defaultSampleRate"])
        ch = max(1, int(loop_dev["maxInputChannels"]))

        def cb(in_data, frame_count, time_info, status):
            chunks.append(in_data)
            return (None, pyaudio.paContinue)

        keep = None
        try:  # 무음일 때도 루프백 패킷이 끊기지 않도록 무음 재생 스트림 유지
            out_ch = max(1, int(out_dev["maxOutputChannels"]))

            def ocb(in_data, frame_count, time_info, status):
                return (bytes(frame_count * out_ch * 2), pyaudio.paContinue)

            keep = pa.open(format=pyaudio.paInt16, channels=out_ch, rate=int(out_dev["defaultSampleRate"]),
                           output=True, output_device_index=out_dev["index"], frames_per_buffer=1024,
                           stream_callback=ocb)
            keep.start_stream()
        except Exception as e:
            warnings.append(f"무음 유지 스트림 실패({e!r}) — 무음 구간은 패딩으로 처리")
            keep = None
        stream = pa.open(format=pyaudio.paInt16, channels=ch, rate=rate, input=True,
                         input_device_index=loop_dev["index"], frames_per_buffer=1024, stream_callback=cb)
        stream.start_stream()
        end = time.time() + duration
        while time.time() < end:
            if ctx.cancel.is_set() or b.stop_event.is_set():
                warnings.append("취소로 조기 종료")
                break
            time.sleep(0.05)
        stream.stop_stream()
        stream.close()
        if keep:
            keep.stop_stream()
            keep.close()
        device_name = loop_dev["name"]
    finally:
        pa.terminate()
    raw = b"".join(chunks)
    arr = np.frombuffer(raw, dtype=np.int16)
    arr = arr[: len(arr) - len(arr) % ch].reshape(-1, ch)
    expected = int(rate * duration)
    if len(arr) < expected:
        if len(arr) < expected * 0.9:
            warnings.append(f"수신 프레임 부족({len(arr)}/{expected}) → 뒤쪽을 무음으로 채움")
        arr = np.vstack([arr, np.zeros((expected - len(arr), ch), dtype=np.int16)])
    elif len(arr) > expected:
        arr = arr[:expected]
    path = AUDIO / ctx.name("wav")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(arr.tobytes())
    a = analyze_audio(arr, rate)
    full, short = audio_text(a, device_name, ch)
    if warnings:
        full += "\n경고: " + "; ".join(warnings)
    return {"audio_path": str(path),
            "data": {"audio_text": full, "analysis": a, "device": device_name, "channels": ch, "warnings": warnings},
            "text_summary": f"[오디오 {a['duration_sec']}초] " + short}


HANDLERS = {
    "ping": act_ping, "run_shell": act_run_shell, "start_job": act_start_job, "job_status": act_job_status,
    "stop_job": act_stop_job, "list_jobs": act_list_jobs, "list_windows": act_list_windows,
    "screenshot": act_screenshot, "ui_tree": act_ui_tree, "ui_action": act_ui_action,
    "mouse_click": act_mouse_click, "type_text": act_type_text, "hotkey": act_hotkey, "open_url": act_open_url,
    "launch_app": act_launch_app, "close_app": act_close_app, "restore_last_app": act_restore_last_app,
    "audio_capture": act_audio_capture, "wait": act_wait, "get_result": act_get_result, "cancel": act_cancel,
}
import bridge_ext  # noqa: E402  (v2 확장 액션)

HANDLERS.update(bridge_ext.register(sys.modules[__name__]))

# ================================================================ 트레이

from bridge_icon import make_icon_image  # noqa: E402


def run_tray(b: Bridge):
    import pystray
    from pystray import Menu, MenuItem as Item
    menu = Menu(
        Item(lambda i: f"상태: {b.status_text()}", None, enabled=False),
        Item(lambda i: f"현재 작업: {b.current_text()}", None, enabled=False),
        Item(lambda i: f"최근 완료: {b.last_done}", None, enabled=False),
        Item(lambda i: f"최근 강제 중지: {(b.last_stop or {}).get('stopped_at', '')[11:]} "
                       f"({(b.last_stop or {}).get('reason', '')})", None, enabled=False,
             visible=lambda i: bool(b.last_stop)),
        Menu.SEPARATOR,
        Item(lambda i: "재개" if b.paused.is_set() else "일시정지", b.toggle_pause),
        Item(lambda i: f"지금 강제 중지 ({b.hotkey_text()})", b.tray_stop),
        Item("방금 종료한 앱 다시 열기", b.tray_restore),
        Menu.SEPARATOR,
        Item("환경설정...", b.open_settings),
        Item("SKILL.md 열기 (Gemini용)", b.open_skill),
        Item("설치 폴더 열기", b.open_base),
        Item("로그 폴더 열기", b.open_logs),
        Menu.SEPARATOR,
        Item("브리지 종료", b.tray_exit),
    )
    icon = pystray.Icon("PCBridge", make_icon_image("idle"), "PC Bridge - 대기 중", menu)
    b.icon = icon

    def setup(ic):
        ic.visible = True
        b._icon_key = "idle"
        b.start_threads()
        b.refresh_ui()
        log.info("트레이 아이콘 표시 완료")

    icon.run(setup=setup)


# ================================================================ 설치 보조 (SKILL.md / 자동 실행 / 정리 파일)

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    if FROZEN:
        return f'"{sys.executable}"'
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe") if exe.name.lower() == "python.exe" else exe
    return f'"{pyw}" "{APP_DIR / "bridge.py"}"'


def _legacy_lnk() -> Path:
    return Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / LEGACY_STARTUP_LNK


def autostart_status() -> dict:
    import winreg
    val = None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            val = winreg.QueryValueEx(k, AUTOSTART_NAME)[0]
    except OSError:
        pass
    legacy = _legacy_lnk().exists()  # v1 시작프로그램 바로가기도 자동 실행으로 인정 (같은 대상)
    return {"enabled": val is not None or legacy, "registered_command": val, "expected_command": autostart_command(),
            "matches": val == autostart_command(), "legacy_shortcut": legacy}


def _lnk_target(path: Path) -> str:
    try:
        import pythoncom
        import win32com.client
        pythoncom.CoInitialize()
        sc = win32com.client.Dispatch("WScript.Shell").CreateShortcut(str(path))
        return f'"{sc.TargetPath}" {sc.Arguments}'.strip()
    except Exception:
        return ""


def _is_own(cmd: str | None) -> bool:
    if not cmd:
        return False
    own = autostart_command().lower().replace('"', "")
    return own in cmd.lower().replace('"', "")


def autostart_set(on: bool, only_own: bool = False):
    """on: HKCU Run 등록(+v1 바로가기 정리). off: 해제.
    only_own=True(제거 프로그램용): 이 설치본을 가리키는 항목만 지운다 → 다른 사본의 자동 실행은 건드리지 않음."""
    import winreg
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE) as k:
        if on:
            winreg.SetValueEx(k, AUTOSTART_NAME, 0, winreg.REG_SZ, autostart_command())
        else:
            try:
                cur = winreg.QueryValueEx(k, AUTOSTART_NAME)[0]
                if not only_own or _is_own(cur):
                    winreg.DeleteValue(k, AUTOSTART_NAME)
            except FileNotFoundError:
                pass
    lnk = _legacy_lnk()
    if lnk.exists() and (not only_own or _is_own(_lnk_target(lnk))):
        try:  # v1 시작프로그램 바로가기는 레지스트리 방식으로 대체/정리
            lnk.unlink()
        except OSError:
            pass
    log.info("자동 실행 %s%s: %s", "등록" if on else "해제", " (이 설치본만)" if only_own else "",
             autostart_command() if on else "")


def gen_skill() -> str:
    if not SKILL_TEMPLATE.exists():
        raise FileNotFoundError(f"SKILL 템플릿 없음: {SKILL_TEMPLATE}")
    text = SKILL_TEMPLATE.read_text(encoding="utf-8")
    start_hint = (str(APP_DIR / "PCBridge.exe") if FROZEN else str(APP_DIR / "start_bridge.bat"))
    hk = ((read_json(CONFIG_FILE, {}) or {}).get("stop", {}) or {}).get("hotkey") or "ctrl+alt+shift+backspace"
    hk = "+".join(x.strip().capitalize() for x in hk.split("+"))
    for k, v in {"{{HOTKEY}}": hk, "{{BRIDGE_DIR}}": str(BASE), "{{BRIDGE_DIR_JSON}}": str(BASE).replace("\\", "\\\\"),
                 "{{VERSION}}": VERSION, "{{GENERATED_AT}}": now_iso(), "{{START_HINT}}": start_hint}.items():
        text = text.replace(k, v)
    for path in (SKILL_FILE, SKILL_COPY):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    log.info("SKILL.md 생성: %s", SKILL_FILE)
    return str(SKILL_FILE)


def ensure_layout(skill: bool = True):
    """설치 폴더에 필요한 하위 폴더·정리 배치파일·SKILL.md 가 없으면 만든다."""
    for d in (INBOX, OUTBOX, RESULTS, JOBS_DIR, SHOTS, RECORDINGS, AUDIO, LOGS):
        d.mkdir(parents=True, exist_ok=True)
    for rel in ("cleanup_media.bat", "tools/cleanup_media.ps1"):
        dst, src = BASE / rel, RES_DIR / rel
        if not dst.exists() and src.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
    if skill and not SKILL_FILE.exists():
        try:
            gen_skill()
        except Exception as e:
            log.warning("SKILL.md 자동 생성 실패: %r", e)


def cli_stop(timeout: float = 8.0) -> int:
    try:
        pid = int((LOGS / "bridge.pid").read_text().strip())
    except Exception:
        pid = None
    if not pid or not psutil.pid_exists(pid):
        print("실행 중인 PC Bridge 가 없습니다.")
        return 0
    STOP_REQUEST.write_text(now_iso(), encoding="utf-8")
    end = time.time() + timeout
    while time.time() < end and psutil.pid_exists(pid):
        time.sleep(0.2)
    if psutil.pid_exists(pid):
        try:
            pr = psutil.Process(pid)
            if "bridge" in " ".join(pr.cmdline()).lower() or pr.name().lower() == "pcbridge.exe":
                kill_tree(pid)
                print(f"응답이 없어 강제 종료했습니다 (pid {pid}).")
        except psutil.NoSuchProcess:
            pass
    STOP_REQUEST.unlink(missing_ok=True)
    print("PC Bridge 를 종료했습니다.")
    return 0


def cli(argv: list[str]) -> int:
    cmd = argv[0].lower()
    if cmd == "--version":
        print(f"PC Bridge {VERSION} ({'frozen' if FROZEN else 'source'}) base={BASE}")
        return 0
    if cmd == "--gen-skill":
        ensure_layout(skill=False)
        print(gen_skill())
        return 0
    if cmd == "--autostart":
        sub = (argv[1] if len(argv) > 1 else "status").lower()
        if sub in ("on", "off"):
            autostart_set(sub == "on", only_own=(sub == "off"))
        st = autostart_status()
        print(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    if cmd == "--stop":
        return cli_stop()
    if cmd == "--settings":
        SETTINGS_REQUEST.write_text(now_iso(), encoding="utf-8")
        print("실행 중인 PC Bridge 에 환경설정 창을 열도록 요청했습니다.")
        return 0
    print("사용법: bridge.py [--gen-skill | --autostart on|off|status | --settings | --stop | --version]")
    return 2


# ================================================================ main


def main(argv=None):
    global BRIDGE
    argv = sys.argv[1:] if argv is None else argv
    if argv:
        sys.exit(cli(argv))
    mutex = win32event.CreateMutex(None, False, "Local\\GeminiFileIPCBridge_v1")
    if win32api.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        log.info("이미 실행 중인 브리지가 있어 종료합니다 (pid %s)", os.getpid())
        return
    STOP_REQUEST.unlink(missing_ok=True)
    SETTINGS_REQUEST.unlink(missing_ok=True)
    ensure_layout()
    log.info("=== PC Bridge v%s 시작 (pid %s, %s, base=%s) ===", VERSION, os.getpid(), sys.executable, BASE)
    (LOGS / "bridge.pid").write_text(str(os.getpid()), encoding="utf-8")
    b = Bridge()
    BRIDGE = b
    try:
        import bridge_ui
        b.ui = bridge_ui.UIThread(b)
        if b.ui.error:
            log.error("UI(오버레이/환경설정) 초기화 오류: %r", b.ui.error)
    except Exception:
        log.exception("UI 스레드 시작 실패 — 오버레이/환경설정 없이 실행")
        b.ui = None
    if FROZEN:  # Tk 초기화 후에는 자식 프로세스가 번들 Tcl 경로를 물려받지 않게
        for k in ("TCL_LIBRARY", "TK_LIBRARY"):
            os.environ.pop(k, None)
    try:
        run_tray(b)
    except Exception:
        log.exception("트레이 실행 실패 — 트레이 없이 계속 실행")
        b.icon = None
        b.start_threads()
        while not b.stop_event.wait(1):
            pass
    finally:
        if not b.stop_event.is_set():
            b.shutdown("메인 루프 종료")
        del mutex


if __name__ == "__main__":
    main()
