# -*- coding: utf-8 -*-
"""PC Bridge v2 — 확장 액션.

register(core) 로 bridge 코어 모듈을 받아 공통 헬퍼(C.BridgeError, C.GuiGuard ...)를 사용한다.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import json
import os
import shutil
import subprocess
import threading
import time
import winreg
import zipfile
from pathlib import Path

import psutil
import win32api
import win32con
import win32gui
import win32process

C = None  # bridge 코어 모듈 (register 에서 설정)
user32 = ctypes.windll.user32
CREATE_NO_WINDOW = 0x08000000


def _err(code, msg="", data=None):
    return C.BridgeError(code, msg, data)


def _target_hwnd(p, required=False):
    if any(p.get(k) for k in ("window_title", "hwnd", "process")):
        return C.find_window(p)
    return C.win32gui.GetForegroundWindow() if required else None


def _check_window(b, hwnd, purpose="control"):
    if hwnd:
        _, pid = win32process.GetWindowThreadProcessId(hwnd)
        b.policy_app(C.proc_name(pid), purpose)


def _xy(p, kx="x", ky="y"):
    if p.get(kx) is None or p.get(ky) is None:
        raise _err("bad_param", f"{kx}, {ky} 필요")
    x, y = int(p[kx]), int(p[ky])
    if p_rel(p):
        hwnd = C.find_window(p)
        l, t, _, _ = C.window_rect(hwnd)
        x, y = l + x, t + y
    return x, y


def p_rel(p):
    return C.p_bool(p, "relative", False) and any(p.get(k) for k in ("window_title", "hwnd", "process"))


# ====================================================================== 확장 입력


def _smooth_move(g, x0, y0, x1, y1, duration):
    steps = max(1, int(duration * 60))
    for i in range(1, steps + 1):
        g.check()
        x = round(x0 + (x1 - x0) * i / steps)
        y = round(y0 + (y1 - y0) * i / steps)
        g.set_expected(x, y)
        user32.SetCursorPos(x, y)
        if duration:
            time.sleep(duration / steps)
    g.check()


def act_mouse_move(b, ctx, p):
    x, y = _xy(p)
    _check_window(b, win32gui.WindowFromPoint((x, y)))
    dur = C.p_float(p, "duration", 0.2, 0, 10)
    with C.GuiGuard(ctx) as g:
        x0, y0 = C.cursor_pos()
        _smooth_move(g, x0, y0, x, y, dur)
    return {"data": {"x": x, "y": y, "from": [x0, y0], "duration": dur},
            "text_summary": f"마우스 이동 ({x0},{y0}) → ({x},{y}), {dur}초"}


def act_mouse_drag(b, ctx, p):
    fx = p.get("from_x", p.get("x1"))
    fy = p.get("from_y", p.get("y1"))
    tx = p.get("to_x", p.get("x2"))
    ty = p.get("to_y", p.get("y2"))
    if None in (fx, fy, tx, ty):
        raise _err("bad_param", "from_x, from_y, to_x, to_y 필요")
    x1, y1 = _xy({**p, "x": fx, "y": fy})
    x2, y2 = _xy({**p, "x": tx, "y": ty})
    _check_window(b, win32gui.WindowFromPoint((x1, y1)))
    button = str(p.get("button", "left")).lower()
    if button not in C.MOUSE_FLAGS:
        raise _err("bad_param", "button 은 left|right|middle")
    dur = C.p_float(p, "duration", 0.6, 0.05, 10)
    hold = C.p_float(p, "hold_sec", 0.15, 0, 3)
    with C.GuiGuard(ctx) as g:
        ox, oy = C.cursor_pos()
        _smooth_move(g, ox, oy, x1, y1, 0.1)
        C.mouse_button(button, False)
        b.held_buttons.add(button)
        try:
            time.sleep(hold)
            _smooth_move(g, x1, y1, x2, y2, dur)
            time.sleep(hold)
        finally:
            C.mouse_button(button, True)
            b.held_buttons.discard(button)
    return {"data": {"from": [x1, y1], "to": [x2, y2], "button": button, "duration": dur},
            "text_summary": f"드래그 ({x1},{y1}) → ({x2},{y2}) [{button}], {dur}초. 현재 활성 창: "
                            f"\"{C.active_window().get('title', '')}\""}


def act_mouse_scroll(b, ctx, p):
    amount = C.p_float(p, "amount", -3, -100, 100)
    horizontal = str(p.get("direction", "vertical")).lower() in ("horizontal", "h", "x")
    restore = C.p_bool(p, "restore_cursor", True)
    with C.GuiGuard(ctx) as g:
        ox, oy = C.cursor_pos()
        moved = False
        if p.get("x") is not None and p.get("y") is not None:
            x, y = _xy(p)
            _check_window(b, win32gui.WindowFromPoint((x, y)))
            g.set_expected(x, y)
            user32.SetCursorPos(x, y)
            moved = True
            time.sleep(0.05)
        else:
            _check_window(b, win32gui.WindowFromPoint((ox, oy)))
        notches = int(round(abs(amount)))
        sign = 1 if amount > 0 else -1
        flag = 0x01000 if horizontal else 0x0800
        for _ in range(max(1, notches)):
            g.check()
            i = C.INPUT(type=0)
            i.u.mi = C.MOUSEINPUT(0, 0, (sign * 120) & 0xFFFFFFFF, flag, 0, 0)
            C._send([i])
            time.sleep(0.03)
        g.check()
        if moved and restore:
            g.set_expected(ox, oy)
            user32.SetCursorPos(ox, oy)
    way = ("오른쪽" if amount > 0 else "왼쪽") if horizontal else ("위" if amount > 0 else "아래")
    return {"data": {"amount": amount, "horizontal": horizontal},
            "text_summary": f"{'가로' if horizontal else '세로'} 스크롤 {way}로 {abs(amount):g}칸"}


def act_key_press(b, ctx, p):
    key = p.get("key")
    if not key:
        raise _err("bad_param", "key 필요 (예: \"enter\", \"a\", \"shift\")")
    vk = C.vk_of(key)
    mode = str(p.get("mode", "press")).lower()
    if mode not in ("press", "down", "up"):
        raise _err("bad_param", "mode 는 press|down|up")
    repeat = C.p_int(p, "repeat", 1, 1, 200)
    interval = C.p_float(p, "interval", 0.05, 0, 5)
    hwnd = _target_hwnd(p)
    _check_window(b, hwnd or win32gui.GetForegroundWindow())
    if hwnd and not C.activate_window(hwnd):
        raise _err("focus_failed", "대상 창을 앞으로 가져오지 못했습니다")
    with C.GuiGuard(ctx) as g:
        for _ in range(repeat):
            g.check()
            if mode in ("press", "down"):
                C.key_event(vk, False)
                b.held_keys.add(vk)
            if mode in ("press", "up"):
                C.key_event(vk, True)
                b.held_keys.discard(vk)
            if interval:
                time.sleep(interval)
        g.check()
    note = " (떼기 전까지 눌린 상태 유지 — mode:'up' 으로 떼세요)" if mode == "down" else ""
    return {"data": {"key": key, "vk": vk, "mode": mode, "repeat": repeat},
            "text_summary": f"키 {key} {mode} x{repeat}{note}"}


# ====================================================================== 창·모니터


def list_monitors():
    out = []
    shcore = ctypes.windll.shcore
    for i, (hmon, _hdc, rect) in enumerate(win32api.EnumDisplayMonitors()):
        info = win32api.GetMonitorInfo(hmon)
        dx, dy = ctypes.c_uint(), ctypes.c_uint()
        try:
            shcore.GetDpiForMonitor(int(hmon), 0, ctypes.byref(dx), ctypes.byref(dy))
            dpi = dx.value
        except Exception:
            dpi = 96
        l, t, r, b_ = info["Monitor"]
        wl, wt, wr, wb = info["Work"]
        out.append({"index": i + 1, "device": info.get("Device"), "primary": bool(info.get("Flags", 0) & 1),
                    "x": l, "y": t, "width": r - l, "height": b_ - t,
                    "work_area": {"x": wl, "y": wt, "width": wr - wl, "height": wb - wt},
                    "dpi": dpi, "scale_percent": round(dpi / 96 * 100)})
    return out


def _shell_windows():
    import pythoncom
    import win32com.client
    pythoncom.CoInitialize()
    sh = win32com.client.Dispatch("Shell.Application")
    res = []
    for w in sh.Windows():
        try:
            if not str(w.FullName).lower().endswith("explorer.exe"):
                continue
            try:
                path = w.Document.Folder.Self.Path
            except Exception:
                path = None
            res.append({"obj": w, "hwnd": int(w.HWND), "title": str(w.LocationName), "path": path,
                        "url": str(w.LocationURL)})
        except Exception:
            continue
    return res


def act_window_control(b, ctx, p):
    op = str(p.get("op") or "").lower()
    if op == "list_monitors":
        mons = list_monitors()
        txt = " | ".join(f"#{m['index']}{'(주)' if m['primary'] else ''} {m['width']}x{m['height']} @({m['x']},{m['y']}) "
                         f"배율 {m['scale_percent']}%" for m in mons)
        return {"data": {"monitors": mons}, "text_summary": f"모니터 {len(mons)}개: {txt}"}
    if op in ("list_explorer", "close_explorer_window"):
        wins = _shell_windows()
        if op == "list_explorer":
            items = [{k: w[k] for k in ("hwnd", "title", "path")} for w in wins]
            return {"data": {"explorer_windows": items},
                    "text_summary": f"파일 탐색기 창 {len(items)}개: " + " | ".join(f"{w['title']} ({w['path']})" for w in items)}
        want_path = os.path.normcase(os.path.abspath(os.path.expandvars(p["path"]))) if p.get("path") else None
        want_title = str(p.get("window_title") or "").lower()
        want_hwnd = int(p["hwnd"]) if p.get("hwnd") else None
        if not (want_path or want_title or want_hwnd):
            raise _err("bad_param", "path, window_title, hwnd 중 하나 필요")
        hits = [w for w in wins if (want_hwnd and w["hwnd"] == want_hwnd)
                or (want_path and w["path"] and os.path.normcase(os.path.abspath(w["path"])) == want_path)
                or (want_title and want_title in w["title"].lower())]
        if not hits:
            raise _err("window_not_found", "조건에 맞는 파일 탐색기 창이 없습니다 (op:'list_explorer' 로 확인)")
        if not C.p_bool(p, "all", False):
            hits = hits[:1]
        for w in hits:
            w["obj"].Quit()
        time.sleep(0.4)
        return {"data": {"closed": [{k: w[k] for k in ("hwnd", "title", "path")} for w in hits]},
                "text_summary": f"파일 탐색기 창 {len(hits)}개 닫음 (explorer.exe 프로세스는 유지): "
                                + ", ".join(w["title"] for w in hits)}

    hwnd = C.find_window(p)
    _check_window(b, hwnd)
    info0 = C.window_info(hwnd)
    if op == "minimize":
        win32gui.ShowWindow(hwnd, win32con.SW_MINIMIZE)
    elif op == "maximize":
        win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    elif op == "restore":
        win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    elif op == "focus":
        if not C.activate_window(hwnd):
            raise _err("focus_failed", "창을 앞으로 가져오지 못했습니다 (Windows 포커스 제한)")
    elif op == "move_resize":
        if win32gui.IsIconic(hwnd) or user32.IsZoomed(hwnd):
            win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
            time.sleep(0.15)
        wl, wt, wr, wb = win32gui.GetWindowRect(hwnd)        # 보이지 않는 테두리 포함
        vl, vt, vr, vb = C.window_rect(hwnd)                 # 실제 보이는 영역
        bl, bt, br, bb = vl - wl, vt - wt, wr - vr, wb - vb
        x = int(p.get("x", vl)); y = int(p.get("y", vt))
        w = int(p.get("width", vr - vl)); h = int(p.get("height", vb - vt))
        win32gui.SetWindowPos(hwnd, 0, x - bl, y - bt, w + bl + br, h + bt + bb, 0x0004 | 0x0010)  # NOZORDER|NOACTIVATE
    elif op == "set_topmost":
        on = C.p_bool(p, "on", True)
        win32gui.SetWindowPos(hwnd, win32con.HWND_TOPMOST if on else win32con.HWND_NOTOPMOST, 0, 0, 0, 0, 0x1 | 0x2 | 0x10)
    else:
        raise _err("bad_param", "op: minimize|maximize|restore|focus|move_resize|set_topmost|list_monitors|"
                                "list_explorer|close_explorer_window")
    time.sleep(0.2)
    info = C.window_info(hwnd, win32gui.GetForegroundWindow()) if win32gui.IsWindow(hwnd) else None
    ex = win32gui.GetWindowLong(hwnd, win32con.GWL_EXSTYLE) if info else 0
    if info:
        info["topmost"] = bool(ex & 0x8)
    st = (f"{info['x']},{info['y']} {info['width']}x{info['height']}"
          f"{', 최소화' if info['minimized'] else ''}{', 최대화' if info['maximized'] else ''}"
          f"{', 항상 위' if info['topmost'] else ''}") if info else "창 없음"
    return {"data": {"op": op, "before": info0, "after": info},
            "text_summary": f"window_control {op}: \"{info0['title']}\" ({info0['process']}) → {st}"}


# ====================================================================== 클립보드


def act_clipboard(b, ctx, p):
    import win32clipboard as wc
    op = str(p.get("op", "get")).lower()
    if op in ("get", "get_text"):
        C.clip_open()
        try:
            fmts = []
            f = 0
            while True:
                f = wc.EnumClipboardFormats(f)
                if not f:
                    break
                fmts.append(f)
            text = wc.GetClipboardData(13) if 13 in fmts else None
            files = list(wc.GetClipboardData(15)) if 15 in fmts else []
        finally:
            wc.CloseClipboard()
        mx = C.p_int(p, "max_chars", 20000, 100, 1_000_000)
        has_img = 8 in fmts or 2 in fmts
        data = {"text": text[:mx] if text else None, "text_length": len(text) if text else 0,
                "files": files, "has_image": has_img, "format_ids": fmts}
        if text:
            s = f"클립보드 텍스트 {len(text)}자: {C.trunc(text.replace(chr(10), ' '), 300)}"
        elif files:
            s = f"클립보드 파일 {len(files)}개: " + ", ".join(files[:10])
        else:
            s = "클립보드에 텍스트/파일 없음" + (" (이미지 있음)" if has_img else "")
        return {"data": data, "text_summary": s}
    if op in ("get_files",):
        return act_clipboard(b, ctx, {**p, "op": "get"})
    if op in ("set", "set_text"):
        text = p.get("text")
        if text is None:
            raise _err("bad_param", "text 필요")
        C.clip_open()
        try:
            wc.EmptyClipboard()
            wc.SetClipboardData(13, str(text))
        finally:
            wc.CloseClipboard()
        return {"data": {"text_length": len(str(text))}, "text_summary": f"클립보드에 텍스트 {len(str(text))}자 복사함"}
    if op == "set_files":
        files = p.get("files") or p.get("paths")
        if isinstance(files, str):
            files = [files]
        if not files:
            raise _err("bad_param", "files(경로 목록) 필요")
        files = [os.path.abspath(os.path.expandvars(f)) for f in files]
        missing = [f for f in files if not os.path.exists(f)]
        if missing:
            raise _err("file_not_found", f"없는 경로: {missing}")
        C.clip_open()
        try:
            wc.EmptyClipboard()
            wc.SetClipboardData(15, C._make_dropfiles(files))
            wc.SetClipboardData(wc.RegisterClipboardFormat("Preferred DropEffect"),
                                (1 if str(p.get("effect", "copy")) == "copy" else 2).to_bytes(4, "little"))
        finally:
            wc.CloseClipboard()
        return {"data": {"files": files}, "text_summary": f"클립보드에 파일 {len(files)}개 복사함 (탐색기에서 붙여넣기 가능)"}
    if op == "clear":
        C.clip_open()
        try:
            wc.EmptyClipboard()
        finally:
            wc.CloseClipboard()
        return {"text_summary": "클립보드 비움"}
    raise _err("bad_param", "op: get|set|get_files|set_files|clear")


# ====================================================================== 파일 작업


def _path(v, name="path"):
    if not v:
        raise _err("bad_param", f"{name} 필요")
    return Path(os.path.expandvars(os.path.expanduser(str(v)))).resolve()


def _protected_path(pth: Path) -> str | None:
    s = os.path.normcase(str(pth))
    roots = {os.path.normcase(f"{d}:\\") for d in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"}
    if s in roots or len(pth.parts) <= 1:
        return "드라이브 루트"
    for env in ("WINDIR", "ProgramFiles", "ProgramFiles(x86)", "ProgramData"):
        v = os.environ.get(env)
        if v and (s == os.path.normcase(v) or s.startswith(os.path.normcase(v) + "\\")):
            return f"시스템 폴더({env})"
    home = os.environ.get("USERPROFILE")
    if home and s in {os.path.normcase(home), os.path.normcase(os.path.join(home, "Desktop")),
                      os.path.normcase(os.path.join(home, "Documents")),
                      os.path.normcase(os.path.join(home, "OneDrive"))}:
        return "사용자 기본 폴더"
    cfgdir = os.path.normcase(str(C.CONFIG_DIR))
    if s == cfgdir or s.startswith(cfgdir + "\\") or (cfgdir + "\\").startswith(s + "\\"):
        return "브리지 설정 폴더"
    base = os.path.normcase(str(C.BASE))
    app = os.path.normcase(str(C.APP_DIR))
    if s in (base, app) or (base + "\\").startswith(s + "\\"):
        return "브리지 설치 폴더(또는 그 상위)"
    for sub in ("logs", "config.json", ".venv", "_internal", "inbox", "outbox"):
        if s == os.path.normcase(os.path.join(base, sub)):
            return "브리지 내부 폴더"
    return None


def _guard_destructive(pth: Path, what: str):
    r = _protected_path(pth)
    if r:
        raise C.BridgeError("protected_path", f"{r} 는 {what} 할 수 없습니다: {pth}")


def _entry(f: Path):
    try:
        st = f.stat()
        return {"name": f.name, "path": str(f), "type": "dir" if f.is_dir() else "file",
                "size": st.st_size if f.is_file() else None,
                "modified": dt.datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds")}
    except OSError:
        return {"name": f.name, "path": str(f), "type": "?"}


def act_file_ops(b, ctx, p):
    op = str(p.get("op", "list")).lower()
    if op == "list":
        d = _path(p.get("path"))
        if not d.exists():
            raise _err("file_not_found", str(d))
        mx = C.p_int(p, "max_items", 300, 1, 5000)
        pat = p.get("pattern", "*")
        it = d.rglob(pat) if C.p_bool(p, "recursive", False) else d.glob(pat)
        items = []
        for f in it:
            items.append(_entry(f))
            if len(items) >= mx:
                break
        items.sort(key=lambda e: (e["type"] != "dir", e["name"].lower()))
        nd = sum(1 for e in items if e["type"] == "dir")
        total = sum(e.get("size") or 0 for e in items)
        txt = f"{d}: 폴더 {nd}개, 파일 {len(items) - nd}개 ({total / 1e6:.1f}MB){' (일부만 표시)' if len(items) >= mx else ''}\n"
        txt += "\n".join(f"{'[D] ' if e['type'] == 'dir' else '    '}{e['name']}"
                         + (f"  ({e['size'] / 1024:.0f}KB)" if e.get("size") else "") for e in items[:60])
        return {"data": {"path": str(d), "items": items, "truncated": len(items) >= mx}, "text_summary": txt}
    if op == "info":
        f = _path(p.get("path"))
        if not f.exists():
            raise _err("file_not_found", str(f))
        e = _entry(f)
        return {"data": e, "text_summary": f"{e['type']} {f} size={e.get('size')} modified={e.get('modified')}"}
    if op == "mkdir":
        d = _path(p.get("path"))
        d.mkdir(parents=True, exist_ok=True)
        return {"data": {"path": str(d)}, "text_summary": f"폴더 생성: {d}"}
    if op in ("copy", "move"):
        src = _path(p.get("src"), "src")
        dst = _path(p.get("dst"), "dst")
        if not src.exists():
            raise _err("file_not_found", str(src))
        if op == "move":
            _guard_destructive(src, "이동")
        overwrite = C.p_bool(p, "overwrite", False)
        target = dst / src.name if dst.is_dir() else dst
        if target.exists() and not overwrite:
            raise _err("already_exists", f"대상이 이미 있습니다: {target} (overwrite:true 로 덮어쓰기)")
        if target.exists() and overwrite:
            _guard_destructive(target, "덮어쓰기")
        target.parent.mkdir(parents=True, exist_ok=True)
        if op == "copy":
            if src.is_dir():
                shutil.copytree(src, target, dirs_exist_ok=overwrite)
            else:
                shutil.copy2(src, target)
        else:
            if target.exists() and overwrite:
                (shutil.rmtree if target.is_dir() else os.remove)(target)
            shutil.move(str(src), str(target))
        return {"data": {"src": str(src), "dst": str(target)}, "text_summary": f"{op}: {src} → {target}"}
    if op == "rename":
        src = _path(p.get("src") or p.get("path"), "src")
        new = str(p.get("new_name") or "")
        if not new or any(c in new for c in '\\/:*?"<>|'):
            raise _err("bad_param", "new_name 은 파일 이름만 (경로·특수문자 제외)")
        _guard_destructive(src, "이름 변경")
        target = src.with_name(new)
        if target.exists():
            raise _err("already_exists", str(target))
        src.rename(target)
        return {"data": {"src": str(src), "dst": str(target)}, "text_summary": f"이름 변경: {src.name} → {new}"}
    if op == "zip":
        srcs = p.get("src") or p.get("paths")
        srcs = [srcs] if isinstance(srcs, str) else (srcs or [])
        if not srcs:
            raise _err("bad_param", "src(경로 또는 목록) 필요")
        dst = _path(p.get("dst"), "dst")
        if dst.suffix.lower() != ".zip":
            dst = dst.with_suffix(".zip")
        if dst.exists() and not C.p_bool(p, "overwrite", False):
            raise _err("already_exists", str(dst))
        n = 0
        with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as z:
            for s in srcs:
                sp = _path(s, "src")
                if sp.is_dir():
                    for f in sp.rglob("*"):
                        if f.is_file():
                            z.write(f, f.relative_to(sp.parent))
                            n += 1
                elif sp.is_file():
                    z.write(sp, sp.name)
                    n += 1
                else:
                    raise _err("file_not_found", str(sp))
        return {"data": {"zip": str(dst), "files": n, "size": dst.stat().st_size},
                "text_summary": f"압축 완료: {dst} (파일 {n}개, {dst.stat().st_size / 1e6:.2f}MB)"}
    if op == "unzip":
        src = _path(p.get("src"), "src")
        dst = _path(p.get("dst") or src.with_suffix(""), "dst")
        dst.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(src) as z:
            for m in z.namelist():
                out = (dst / m).resolve()
                if not str(out).startswith(str(dst)):
                    raise _err("unsafe_zip", f"폴더 밖으로 풀리는 경로 포함: {m}")
            z.extractall(dst)
            n = len(z.namelist())
        return {"data": {"dst": str(dst), "entries": n}, "text_summary": f"압축 해제: {src.name} → {dst} ({n}개)"}
    if op == "reveal":
        f = _path(p.get("path"))
        if not f.exists():
            raise _err("file_not_found", str(f))
        subprocess.Popen(["explorer.exe", "/select,", str(f)] if f.is_file() else ["explorer.exe", str(f)])
        return {"data": {"path": str(f)}, "text_summary": f"탐색기에서 열기: {f}"}
    if op in ("trash", "delete"):
        paths = p.get("paths") or p.get("path")
        paths = [paths] if isinstance(paths, str) else (paths or [])
        if not paths:
            raise _err("bad_param", "path 또는 paths 필요")
        res = [_path(x) for x in paths]
        for f in res:
            if not f.exists():
                raise _err("file_not_found", str(f))
            _guard_destructive(f, "삭제")
        if op == "trash":
            from send2trash import send2trash
            for f in res:
                send2trash(str(f))
            return {"data": {"trashed": [str(f) for f in res]},
                    "text_summary": f"휴지통으로 이동 {len(res)}개 (복구 가능): " + ", ".join(f.name for f in res)}
        if not C.p_bool(p, "permanent", False):
            raise _err("permanent_flag_required", "영구 삭제는 permanent:true 가 필요합니다. 복구 가능한 op:'trash' 를 권장합니다")
        if not b.cfg.get("policy", "allow_permanent_delete", default=True):
            raise _err("blocked_by_policy", "환경설정에서 영구 삭제가 꺼져 있습니다 (op:'trash' 사용)")
        for f in res:
            (shutil.rmtree if f.is_dir() else os.remove)(f)
        return {"data": {"deleted": [str(f) for f in res]},
                "text_summary": f"영구 삭제 {len(res)}개 (복구 불가): " + ", ".join(f.name for f in res)}
    raise _err("bad_param", "op: list|info|mkdir|copy|move|rename|zip|unzip|reveal|trash|delete")


# ====================================================================== 시스템 조회


def act_system_info(b, ctx, p):
    want = p.get("sections") or ["os", "cpu", "memory", "disks", "battery", "network", "processes"]
    if isinstance(want, str):
        want = [want]
    d, lines = {}, []
    if "os" in want:
        import platform
        boot = psutil.boot_time()
        d["os"] = {"system": platform.platform(), "machine": platform.machine(), "node": platform.node(),
                   "boot_time": dt.datetime.fromtimestamp(boot).isoformat(timespec="seconds"),
                   "uptime_hours": round((time.time() - boot) / 3600, 1)}
        lines.append(f"OS: {d['os']['system']}, 가동 {d['os']['uptime_hours']}시간")
    procs_init = []
    if "processes" in want:
        for pr in psutil.process_iter(["pid", "name"]):
            try:
                pr.cpu_percent(None)
                procs_init.append(pr)
            except Exception:
                pass
    if "cpu" in want:
        pct = psutil.cpu_percent(interval=0.5)
        fq = psutil.cpu_freq()
        d["cpu"] = {"percent": pct, "logical": psutil.cpu_count(), "physical": psutil.cpu_count(False),
                    "freq_mhz": round(fq.current) if fq else None, "per_core": psutil.cpu_percent(percpu=True)}
        lines.append(f"CPU: {pct}% ({d['cpu']['physical']}코어/{d['cpu']['logical']}스레드)")
    elif procs_init:
        time.sleep(0.5)
    if "memory" in want:
        vm, sw = psutil.virtual_memory(), psutil.swap_memory()
        d["memory"] = {"total_gb": round(vm.total / 2**30, 1), "used_gb": round(vm.used / 2**30, 1),
                       "available_gb": round(vm.available / 2**30, 1), "percent": vm.percent,
                       "swap_percent": sw.percent}
        lines.append(f"RAM: {d['memory']['used_gb']}/{d['memory']['total_gb']}GB ({vm.percent}%)")
    if "disks" in want:
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
            except Exception:
                continue
            disks.append({"mount": part.mountpoint, "fs": part.fstype, "total_gb": round(u.total / 2**30, 1),
                          "free_gb": round(u.free / 2**30, 1), "percent": u.percent})
        d["disks"] = disks
        lines.append("디스크: " + ", ".join(f"{x['mount']} {x['free_gb']}GB 남음/{x['total_gb']}GB" for x in disks))
    if "battery" in want:
        bt = psutil.sensors_battery()
        d["battery"] = None if bt is None else {"percent": bt.percent, "plugged": bt.power_plugged,
                                                "secs_left": None if bt.secsleft < 0 else bt.secsleft}
        lines.append("배터리: 없음(데스크톱)" if bt is None else
                     f"배터리: {bt.percent}% ({'충전 중' if bt.power_plugged else '배터리 사용'})")
    if "network" in want:
        stats = psutil.net_if_stats()
        nics = []
        for name, addrs in psutil.net_if_addrs().items():
            ips = [a.address for a in addrs if a.family.name == "AF_INET" and not a.address.startswith("127.")]
            st = stats.get(name)
            if ips and st and st.isup:
                nics.append({"name": name, "ipv4": ips, "speed_mbps": st.speed})
        io = psutil.net_io_counters()
        d["network"] = {"interfaces": nics, "bytes_sent_mb": round(io.bytes_sent / 1e6, 1),
                        "bytes_recv_mb": round(io.bytes_recv / 1e6, 1)}
        lines.append("네트워크: " + ", ".join(f"{n['name']} {n['ipv4'][0]}" for n in nics))
    if "processes" in want:
        top_n = C.p_int(p, "top", 10, 1, 100)
        rows = []
        for pr in procs_init:
            try:
                rows.append({"pid": pr.pid, "name": pr.info["name"], "cpu": pr.cpu_percent(None),
                             "mem_mb": round(pr.memory_info().rss / 1e6, 1)})
            except Exception:
                pass
        d["processes"] = {"count": len(rows),
                          "top_memory": sorted(rows, key=lambda r: -r["mem_mb"])[:top_n],
                          "top_cpu": sorted(rows, key=lambda r: -r["cpu"])[:top_n]}
        lines.append(f"프로세스 {len(rows)}개, 메모리 상위: " + ", ".join(
            f"{r['name']}({r['mem_mb']:.0f}MB)" for r in d["processes"]["top_memory"][:5]))
    return {"data": d, "text_summary": "\n".join(lines)}


# ====================================================================== 시스템 제어


def _volume():
    import comtypes
    try:
        comtypes.CoInitialize()
    except Exception:
        pass
    from pycaw.pycaw import AudioUtilities
    sp = AudioUtilities.GetSpeakers()
    ev = getattr(sp, "EndpointVolume", None)
    if ev is None:  # 구버전 pycaw
        from ctypes import POINTER, cast
        from comtypes import CLSCTX_ALL
        from pycaw.pycaw import IAudioEndpointVolume
        ev = cast(sp.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None), POINTER(IAudioEndpointVolume))
    return ev, getattr(sp, "FriendlyName", "")


def _ps(script: str, timeout=30):
    full = "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;$ProgressPreference='SilentlyContinue';" + script
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", full], capture_output=True,
                       timeout=timeout, creationflags=CREATE_NO_WINDOW, stdin=subprocess.DEVNULL)
    return r.returncode, C.decode_line(r.stdout).strip(), C.decode_line(r.stderr).strip()


_HIVES = {"HKCU": winreg.HKEY_CURRENT_USER, "HKEY_CURRENT_USER": winreg.HKEY_CURRENT_USER,
          "HKLM": winreg.HKEY_LOCAL_MACHINE, "HKEY_LOCAL_MACHINE": winreg.HKEY_LOCAL_MACHINE,
          "HKCR": winreg.HKEY_CLASSES_ROOT, "HKU": winreg.HKEY_USERS, "HKCC": winreg.HKEY_CURRENT_CONFIG}
_REGTYPES = {v: k for k, v in vars(winreg).items() if k.startswith("REG_") and isinstance(v, int)}


def _reg_split(path: str):
    path = str(path or "").replace("/", "\\")
    hive, _, sub = path.partition("\\")
    if hive.upper() not in _HIVES:
        raise _err("bad_param", "레지스트리 경로는 HKCU\\..., HKLM\\... 형식")
    return _HIVES[hive.upper()], sub


def act_system_control(b, ctx, p):
    op = str(p.get("op") or "").lower()
    # ---- 볼륨
    if op.startswith("volume") or op in ("mute", "unmute", "toggle_mute"):
        ev, dev = _volume()
        if op == "volume_set":
            ev.SetMasterVolumeLevelScalar(C.p_float(p, "level", 50, 0, 100) / 100, None)
        elif op in ("volume_up", "volume_down"):
            cur = ev.GetMasterVolumeLevelScalar() * 100
            step = C.p_float(p, "step", 10, 1, 100) * (1 if op == "volume_up" else -1)
            ev.SetMasterVolumeLevelScalar(max(0, min(100, cur + step)) / 100, None)
        elif op == "mute":
            ev.SetMute(1, None)
        elif op == "unmute":
            ev.SetMute(0, None)
        elif op == "toggle_mute":
            ev.SetMute(0 if ev.GetMute() else 1, None)
        elif op != "volume_get":
            raise _err("bad_param", "volume_get|volume_set|volume_up|volume_down|mute|unmute|toggle_mute")
        lvl, mute = round(ev.GetMasterVolumeLevelScalar() * 100), bool(ev.GetMute())
        return {"data": {"device": dev, "level": lvl, "muted": mute},
                "text_summary": f"시스템 볼륨 {lvl}%{' (음소거)' if mute else ''} — {dev}"}
    # ---- 밝기
    if op in ("brightness_get", "brightness_set"):
        if op == "brightness_set":
            lvl = C.p_int(p, "level", 50, 0, 100)
            code, out, err = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightnessMethods -ErrorAction Stop)"
                                 f".WmiSetBrightness(1,{lvl}) | Out-Null; 'ok'")
        code, out, err = _ps("(Get-CimInstance -Namespace root/WMI -ClassName WmiMonitorBrightness -ErrorAction Stop)"
                             ".CurrentBrightness")
        if code != 0 or not out.strip():
            raise _err("brightness_unsupported", "이 모니터는 Windows 밝기 제어(WMI)를 지원하지 않습니다 "
                                                 "(데스크톱 외장 모니터는 보통 미지원 — 모니터 버튼으로 조절하세요)")
        return {"data": {"brightness": int(out.split()[0])}, "text_summary": f"화면 밝기 {out.split()[0]}%"}
    # ---- 알림
    if op in ("notify", "toast"):
        title = str(p.get("title") or "PC Bridge")
        msg = str(p.get("message") or p.get("text") or "")
        if not msg:
            raise _err("bad_param", "message 필요")
        if b.icon is None:
            raise _err("notify_unavailable", "트레이 아이콘이 없어 알림을 띄울 수 없습니다")
        b.icon.notify(msg[:250], title[:60])
        return {"data": {"title": title, "message": msg}, "text_summary": f"Windows 알림 표시: [{title}] {C.trunc(msg, 100)}"}
    # ---- 서비스
    if op in ("service_list", "service_query"):
        flt = str(p.get("filter") or p.get("name") or "").lower()
        rows = []
        for s in psutil.win_service_iter():
            try:
                d = s.as_dict()
            except Exception:
                continue
            if flt and flt not in d["name"].lower() and flt not in (d.get("display_name") or "").lower():
                continue
            rows.append({k: d.get(k) for k in ("name", "display_name", "status", "start_type", "binpath")})
            if len(rows) >= C.p_int(p, "max_items", 200, 1, 2000):
                break
        return {"data": {"services": rows}, "text_summary": f"서비스 {len(rows)}개: " + ", ".join(
            f"{r['name']}={r['status']}" for r in rows[:20])}
    if op in ("service_start", "service_stop", "service_restart"):
        b.cfg_check_system_change(op)
        name = str(p.get("name") or "")
        if not name:
            raise _err("bad_param", "name 필요")
        outs = []
        for verb in (["stop", "start"] if op == "service_restart" else [op.split("_")[1]]):
            r = subprocess.run(["sc.exe", verb, name], capture_output=True, creationflags=CREATE_NO_WINDOW)
            outs.append(C.decode_line(r.stdout).strip())
            time.sleep(1 if op == "service_restart" else 0)
        st = psutil.win_service_get(name).status()
        return {"data": {"name": name, "status": st, "output": outs},
                "text_summary": f"서비스 {name} {op.split('_')[1]} → 현재 {st} (권한이 없으면 실패할 수 있음: {C.trunc(outs[-1], 120)})"}
    # ---- 작업 스케줄러
    if op == "task_list":
        flt = str(p.get("filter") or "")
        code, out, err = _ps("Get-ScheduledTask | Select-Object TaskName,TaskPath,@{n='State';e={$_.State.ToString()}} "
                             "| ConvertTo-Json -Compress", timeout=60)
        if code != 0:
            raise _err("task_query_failed", err[:500])
        rows = json.loads(out or "[]")
        rows = [rows] if isinstance(rows, dict) else rows
        if flt:
            rows = [r for r in rows if flt.lower() in (r["TaskName"] + r["TaskPath"]).lower()]
        return {"data": {"tasks": rows[:500], "count": len(rows)},
                "text_summary": f"예약 작업 {len(rows)}개: " + ", ".join(f"{r['TaskName']}({r['State']})" for r in rows[:15])}
    if op == "task_run":
        b.cfg_check_system_change(op)
        name = str(p.get("name") or "")
        r = subprocess.run(["schtasks.exe", "/run", "/tn", name], capture_output=True, creationflags=CREATE_NO_WINDOW)
        out = C.decode_line(r.stdout + r.stderr).strip()
        if r.returncode:
            raise _err("task_run_failed", out)
        return {"data": {"name": name, "output": out}, "text_summary": f"예약 작업 실행: {name}"}
    # ---- 레지스트리
    if op == "reg_query":
        hive, sub = _reg_split(p.get("path"))
        try:
            k = winreg.OpenKey(hive, sub, 0, winreg.KEY_READ)
        except FileNotFoundError:
            raise _err("reg_not_found", str(p.get("path")))
        vals, subs = [], []
        with k:
            ns, nv, _ = winreg.QueryInfoKey(k)
            for i in range(min(nv, 500)):
                n, v, t = winreg.EnumValue(k, i)
                if isinstance(v, bytes):
                    v = v[:64].hex() + ("…" if len(v) > 64 else "")
                vals.append({"name": n, "type": _REGTYPES.get(t, t), "data": v})
            for i in range(min(ns, 500)):
                subs.append(winreg.EnumKey(k, i))
        want = p.get("name")
        if want is not None:
            vals = [v for v in vals if v["name"].lower() == str(want).lower()]
        return {"data": {"path": p.get("path"), "values": vals, "subkeys": subs},
                "text_summary": f"{p.get('path')}: 값 {len(vals)}개, 하위 키 {len(subs)}개 — " + ", ".join(
                    f"{v['name'] or '(기본값)'}={C.trunc(str(v['data']), 60)}" for v in vals[:15])}
    if op in ("reg_set", "reg_delete_value"):
        b.cfg_check_system_change(op)
        hive, sub = _reg_split(p.get("path"))
        name = str(p.get("name") or "")
        with winreg.CreateKeyEx(hive, sub, 0, winreg.KEY_WRITE) as k:
            if op == "reg_delete_value":
                winreg.DeleteValue(k, name)
                return {"text_summary": f"레지스트리 값 삭제: {p.get('path')}\\{name}"}
            typ = str(p.get("type", "REG_SZ")).upper()
            if typ not in ("REG_SZ", "REG_DWORD", "REG_EXPAND_SZ", "REG_QWORD"):
                raise _err("bad_param", "type 은 REG_SZ|REG_DWORD|REG_EXPAND_SZ|REG_QWORD")
            val = p.get("value")
            val = int(val) if typ in ("REG_DWORD", "REG_QWORD") else str(val)
            winreg.SetValueEx(k, name, 0, getattr(winreg, typ), val)
        return {"data": {"path": p.get("path"), "name": name, "type": typ, "value": val},
                "text_summary": f"레지스트리 설정: {p.get('path')}\\{name} = {val} ({typ})"}
    raise _err("bad_param", "op: volume_get|volume_set|volume_up|volume_down|mute|unmute|toggle_mute|brightness_get|"
                            "brightness_set|notify|service_list|service_start|service_stop|service_restart|task_list|"
                            "task_run|reg_query|reg_set|reg_delete_value")


# ====================================================================== 화면 녹화


def _capture_region(p):
    if any(p.get(k) for k in ("window_title", "hwnd", "process")):
        hwnd = C.find_window(p)
        l, t, r, b_ = C.window_rect(hwnd)
        return {"left": l, "top": t, "width": r - l, "height": b_ - t}, hwnd
    idx = C.p_int(p, "monitor", 0, 0, 16)
    with C._mss() as s:
        mons = s.monitors
        if idx >= len(mons):
            raise _err("bad_param", f"monitor 는 0(전체)~{len(mons) - 1}")
        return dict(mons[idx]), None


def act_screen_record(b, ctx, p):
    try:
        import imageio_ffmpeg
    except Exception:
        raise _err("recorder_unavailable", "imageio-ffmpeg 가 설치되어 있지 않습니다 (pip install imageio-ffmpeg)")
    from PIL import Image
    duration = C.p_float(p, "duration", 5, 1, 300)
    fps = C.p_int(p, "fps", 10, 1, 30)
    max_w = C.p_int(p, "max_width", 1280, 320, 3840)
    region, hwnd = _capture_region(p)
    w, h = region["width"], region["height"]
    if w > max_w:
        h = int(h * max_w / w)
        w = max_w
    w -= w % 2
    h -= h % 2
    path = C.RECORDINGS / ctx.name("mp4")
    writer = imageio_ffmpeg.write_frames(str(path), (w, h), fps=fps, codec="libx264", pix_fmt_in="rgb24",
                                         pix_fmt_out="yuv420p", quality=6, macro_block_size=1,
                                         ffmpeg_log_level="error")
    writer.send(None)
    frames, keyframes, timeline = 0, [], []
    t0 = time.time()
    last_title = None
    try:
        with C._mss() as s:
            while True:
                el = time.time() - t0
                if el >= duration or ctx.cancel.is_set() or b.stop_event.is_set():
                    break
                raw = s.grab(region)
                img = Image.frombytes("RGB", raw.size, raw.rgb)
                if img.size != (w, h):
                    img = img.resize((w, h), Image.BILINEAR)
                writer.send(img.tobytes())
                frames += 1
                if frames == 1 or len(keyframes) < int(el / max(duration / 4, 0.001)) + 1:
                    keyframes.append((round(el, 1), img.copy()))
                title = C.active_window().get("title", "")
                if title != last_title:
                    timeline.append({"t": round(el, 1), "active_window": title})
                    last_title = title
                nxt = t0 + frames / fps
                time.sleep(max(0, nxt - time.time()))
    finally:
        writer.close()
    real = time.time() - t0
    sheet = None
    if keyframes:
        kf = keyframes[:4]
        tw = min(480, w)
        th = int(h * tw / w)
        sheet_img = Image.new("RGB", (tw * len(kf), th), "black")
        for i, (_, im) in enumerate(kf):
            sheet_img.paste(im.resize((tw, th)), (i * tw, 0))
        sheet = C.SHOTS / ctx.name("png", label="record_keyframes")
        sheet_img.save(sheet)
    size = path.stat().st_size if path.exists() else 0
    tl = " → ".join(f"{x['t']}s \"{C.trunc(x['active_window'], 40)}\"" for x in timeline[:12])
    txt = (f"화면 녹화 {real:.1f}초, {frames}프레임 (목표 {fps}fps, 실제 {frames / max(real, 0.01):.1f}fps), {w}x{h}, "
           f"{size / 1e6:.2f}MB → {path}\n활성 창 변화: {tl}\n키프레임 {len(keyframes[:4])}장 합본 이미지: {sheet}")
    out = {"data": {"video_path": str(path), "frames": frames, "duration_sec": round(real, 2), "size": [w, h],
                    "bytes": size, "active_window_timeline": timeline,
                    "keyframe_times": [k[0] for k in keyframes[:4]], "region": region},
           "shot_path": str(sheet) if sheet else None, "log_path": None, "text_summary": txt}
    out["data"]["recording_path"] = str(path)
    return out


# ====================================================================== OCR


def _ocr_image(img, lang: str | None):
    try:
        import asyncio
        from winrt.windows.globalization import Language
        from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
        from winrt.windows.media.ocr import OcrEngine
        from winrt.windows.storage.streams import DataWriter
    except Exception as e:
        raise _err("ocr_unavailable", f"Windows OCR 모듈을 불러오지 못했습니다 ({e!r}). "
                                      "pip install winrt-Windows.Media.Ocr winrt-Windows.Graphics.Imaging "
                                      "winrt-Windows.Storage.Streams winrt-Windows.Globalization")
    avail = [l.language_tag for l in OcrEngine.available_recognizer_languages]
    if not avail:
        raise _err("ocr_language_missing", "설치된 OCR 언어가 없습니다. 설정 > 시간 및 언어 > 언어 및 지역 > 한국어 > "
                                           "언어 옵션에서 '광학 문자 인식(OCR)'을 설치하세요")
    eng = None
    if lang:
        if not any(a.lower().startswith(lang.lower()) for a in avail):
            raise _err("ocr_language_missing", f"OCR 언어 '{lang}' 미설치 (설치됨: {avail}). 설정 > 언어에서 해당 언어의 OCR 기능을 추가하세요")
        eng = OcrEngine.try_create_from_language(Language(lang))
    if eng is None:
        eng = OcrEngine.try_create_from_user_profile_languages()
    if eng is None:
        raise _err("ocr_unavailable", "OCR 엔진을 만들지 못했습니다")
    mx = OcrEngine.max_image_dimension
    rgba = img.convert("RGBA")
    if max(rgba.size) > mx:
        f = mx / max(rgba.size)
        rgba = rgba.resize((int(rgba.width * f), int(rgba.height * f)))

    async def run():
        dw = DataWriter()
        dw.write_bytes(rgba.tobytes())
        bmp = SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), BitmapPixelFormat.RGBA8, rgba.width, rgba.height)
        return await eng.recognize_async(bmp)

    box = {}

    def th():  # 각 호출을 별도 스레드 이벤트 루프에서
        try:
            box["r"] = asyncio.run(run())
        except Exception as e:
            box["e"] = e

    t = threading.Thread(target=th, daemon=True)
    t.start()
    t.join(60)
    if "e" in box:
        raise _err("ocr_failed", repr(box["e"]))
    if "r" not in box:
        raise _err("ocr_timeout", "OCR 이 60초 안에 끝나지 않음")
    scale = img.width / rgba.width
    lines = []
    for ln in box["r"].lines:
        ws = list(ln.words)
        if not ws:
            continue
        xs = [w.bounding_rect.x for w in ws]
        ys = [w.bounding_rect.y for w in ws]
        xe = [w.bounding_rect.x + w.bounding_rect.width for w in ws]
        ye = [w.bounding_rect.y + w.bounding_rect.height for w in ws]
        lines.append({"text": ln.text, "bbox": [round(min(xs) * scale), round(min(ys) * scale),
                                                round(max(xe) * scale), round(max(ye) * scale)]})
    return lines, eng.recognizer_language.language_tag


def act_screen_ocr(b, ctx, p):
    from PIL import Image
    origin = (0, 0)
    src = "screen"
    if p.get("image_path"):
        img = Image.open(_path(p["image_path"], "image_path")).convert("RGB")
        src = "image"
    elif p.get("region"):
        l, t, r, b_ = [int(v) for v in p["region"]]
        img, origin = C.grab_screen((l, t, r, b_))
        src = "region"
    elif any(p.get(k) for k in ("window_title", "hwnd", "process")):
        hwnd = C.find_window(p)
        img = None
        if C.p_bool(p, "background", False):
            img = C.capture_printwindow(hwnd)
            if img is not None and C.is_blank(img):
                img = None
            origin = tuple(win32gui.GetWindowRect(hwnd)[:2])
        if img is None:
            l, t, r, b_ = C.window_rect(hwnd)
            img, origin = C.grab_screen((l, t, r, b_))
        src = f"window:{win32gui.GetWindowText(hwnd)}"
    else:
        img, origin = C.grab_screen()
    up = C.p_float(p, "scale", 0, 0, 4)
    if not up:
        up = 2.0 if img.height < 400 else 1.0
    work = img.resize((int(img.width * up), int(img.height * up)), Image.LANCZOS) if up != 1 else img
    lines, lang = _ocr_image(work, p.get("lang"))
    for ln in lines:
        x1, y1, x2, y2 = ln["bbox"]
        ln["bbox"] = [round(x1 / up) + origin[0], round(y1 / up) + origin[1], round(x2 / up) + origin[0],
                      round(y2 / up) + origin[1]]
    text = "\n".join(ln["text"] for ln in lines)
    mx = C.p_int(p, "max_chars", 6000, 200, 100000)
    summary = (f"OCR({lang}, {src}) {len(lines)}줄 인식. 좌표는 화면 좌표(bbox=[l,t,r,b]).\n" + C.trunc(text, mx)) if lines \
        else f"OCR({lang}, {src}): 인식된 텍스트 없음"
    return {"data": {"lines": lines, "text": text[:100000], "lang": lang, "source": src, "origin": list(origin),
                     "scale": up}, "text_summary": summary}


def register(core):
    global C
    C = core
    return {
        "mouse_move": act_mouse_move, "mouse_drag": act_mouse_drag, "mouse_scroll": act_mouse_scroll,
        "key_press": act_key_press, "window_control": act_window_control, "clipboard": act_clipboard,
        "file_ops": act_file_ops, "system_info": act_system_info, "system_control": act_system_control,
        "screen_record": act_screen_record, "screen_ocr": act_screen_ocr,
    }
