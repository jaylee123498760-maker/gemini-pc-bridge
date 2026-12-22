# -*- coding: utf-8 -*-
"""PC Bridge v2 — Tk UI 스레드: 클릭 투과 오버레이 배너 + 환경설정 창.

모든 Tk 호출은 이 모듈의 전용 스레드에서만 실행된다 (다른 스레드는 UIThread.call 로 요청).
"""
from __future__ import annotations

import ctypes
import logging
import queue
import threading
import time

import win32api
import win32con
import win32gui

from bridge_config import ACTION_NAMES, ALWAYS_ALLOWED, DEFAULT_CONFIG, SYSTEM_PROTECTED, hotkey_display

log = logging.getLogger("bridge")
user32 = ctypes.windll.user32

WS_EX_TOPMOST = 0x00000008
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
OVERLAY_EXSTYLE = WS_EX_TOPMOST | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x1, 0x2, 0x10, 0x40
HWND_TOPMOST = -1
WDA_EXCLUDEFROMCAPTURE = 0x11

WARN_TEXT = "⚠ Gemini가 화면을 조작 중입니다 — 마우스·키보드를 건드리지 마세요"
STOP_TEXT = "⛔ 사용자에 의해 작업이 강제 중지되었습니다"
OVERLAY_TITLE = "PCBridgeOverlay"


class UIThread:
    def __init__(self, app):
        self.app = app
        self.q: queue.Queue = queue.Queue()
        self.ready = threading.Event()
        self.overlay: Overlay | None = None
        self.settings: SettingsWindow | None = None
        self.error = None
        threading.Thread(target=self._run, daemon=True, name="ui").start()
        self.ready.wait(10)

    def _run(self):
        try:
            import tkinter as tk
            self.root = tk.Tk()
            self.root.withdraw()
            self.root.title("PC Bridge")
            try:
                self.overlay = Overlay(self.root, self.app)
            except Exception as e:
                self.error = e
                log.exception("오버레이 생성 실패")
            self.root.after(40, self._poll)
        except Exception as e:
            self.error = e
            log.exception("UI 스레드 시작 실패")
            self.ready.set()
            return
        self.ready.set()
        self.root.mainloop()

    def _poll(self):
        while True:
            try:
                fn, args = self.q.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                log.exception("UI 작업 오류")
        self.root.after(40, self._poll)

    def call(self, fn, *args):
        self.q.put((fn, args))

    # 외부 API -------------------------------------------------------
    def show_overlay(self, action: str, summary: str):
        if self.overlay:
            self.call(self.overlay.show, action, summary)

    def hide_overlay(self):
        if self.overlay:
            self.call(self.overlay.hide)

    def flash_stop(self, text: str = STOP_TEXT, ms: int = 1500):
        if self.overlay:
            self.call(self.overlay.flash, text, ms)

    def open_settings(self):
        self.call(self._open_settings)

    def _open_settings(self):
        if self.settings and self.settings.alive():
            self.settings.focus()
            return
        self.settings = SettingsWindow(self.root, self.app)

    def stop(self):
        try:
            self.call(self.root.quit)
        except Exception:
            pass


# ====================================================================== 오버레이


class Overlay:
    WIDTH = 820
    BG = "#1f2023"
    BG_STOP = "#8b1010"

    def __init__(self, root, app):
        import tkinter as tk
        self.app = app
        self.top = tk.Toplevel(root)
        self.top.title(OVERLAY_TITLE)
        self.top.overrideredirect(True)
        self.top.attributes("-topmost", True)
        self.top.configure(bg="#f5b400")  # 테두리 색
        self.frame = tk.Frame(self.top, bg=self.BG, padx=18, pady=8)
        self.frame.pack(fill="both", expand=True, padx=2, pady=2)
        self.l1 = tk.Label(self.frame, text=WARN_TEXT, font=("Malgun Gothic", 12, "bold"), fg="#ffffff", bg=self.BG)
        self.l2 = tk.Label(self.frame, text="", font=("Malgun Gothic", 10), fg="#ffd666", bg=self.BG,
                           wraplength=self.WIDTH - 60, justify="center")
        self.l3 = tk.Label(self.frame, text="", font=("Malgun Gothic", 9), fg="#d0d0d0", bg=self.BG)
        for w in (self.l1, self.l2, self.l3):
            w.pack()
        self.labels = (self.frame, self.l1, self.l2, self.l3)
        self.flash_until = 0.0
        self.flash_job = None
        self.visible = False
        fg_before = win32gui.GetForegroundWindow()
        self.top.geometry("+-30000+-30000")
        self.top.update()
        self.hwnd = user32.GetParent(self.top.winfo_id()) or self.top.winfo_id()
        ex = win32gui.GetWindowLong(self.hwnd, win32con.GWL_EXSTYLE)
        win32gui.SetWindowLong(self.hwnd, win32con.GWL_EXSTYLE, ex | OVERLAY_EXSTYLE)
        self._apply_alpha()
        try:  # 스크린샷·녹화에 배너가 찍히지 않게
            user32.SetWindowDisplayAffinity(self.hwnd, WDA_EXCLUDEFROMCAPTURE)
        except Exception:
            pass
        try:  # Win11 둥근 모서리
            pref = ctypes.c_int(2)
            ctypes.windll.dwmapi.DwmSetWindowAttribute(self.hwnd, 33, ctypes.byref(pref), 4)
        except Exception:
            pass
        user32.ShowWindow(self.hwnd, 0)  # SW_HIDE
        if fg_before and win32gui.GetForegroundWindow() != fg_before:
            try:
                win32gui.SetForegroundWindow(fg_before)
            except Exception:
                pass
        log.info("오버레이 준비 완료 (hwnd=%s)", self.hwnd)

    def _apply_alpha(self):
        op = float(self.app.cfg.get("overlay", "opacity", default=0.9))
        user32.SetLayeredWindowAttributes(self.hwnd, 0, int(max(0.3, min(1.0, op)) * 255), 2)  # LWA_ALPHA

    def _colors(self, bg):
        for w in self.labels:
            w.configure(bg=bg)

    def _place_and_show(self):
        self.top.update_idletasks()
        w = max(self.WIDTH, self.top.winfo_reqwidth())
        h = self.top.winfo_reqheight()
        try:
            mon = win32api.MonitorFromPoint((0, 0), 1)
            l, t, r, b = win32api.GetMonitorInfo(mon)["Work"]
        except Exception:
            l, t, r = 0, 0, win32api.GetSystemMetrics(0)
        x, y = l + (r - l - w) // 2, t + 10
        self.top.geometry(f"{w}x{h}+{x}+{y}")
        self.top.update_idletasks()
        self._apply_alpha()
        user32.ShowWindow(self.hwnd, 4)  # SW_SHOWNOACTIVATE
        win32gui.SetWindowPos(self.hwnd, HWND_TOPMOST, x, y, w, h, SWP_NOACTIVATE | SWP_SHOWWINDOW)
        self.visible = True

    def show(self, action: str, summary: str):
        if not self.app.cfg.get("overlay", "enabled", default=True):
            return
        if time.time() < self.flash_until:
            return
        hk = hotkey_display(self.app.cfg.get("stop", "hotkey", default="ctrl+alt+shift+backspace"))
        mouse = " (또는 마우스 크게 이동)" if self.app.cfg.get("stop", "mouse_detect", default=True) else ""
        self._colors(self.BG)
        self.l1.configure(text=WARN_TEXT)
        self.l2.configure(text=f"[{action}] {summary}")
        self.l3.configure(text=f"강제 중지: {hk}{mouse}")
        self.l2.pack()
        self.l3.pack()
        self._place_and_show()

    def hide(self, force: bool = False):
        if not force and time.time() < self.flash_until:
            return
        user32.ShowWindow(self.hwnd, 0)
        self.visible = False

    def flash(self, text: str, ms: int):
        if not self.app.cfg.get("overlay", "enabled", default=True):
            return
        self._colors(self.BG_STOP)
        self.l1.configure(text=text)
        self.l2.configure(text="Gemini에게 '중지됨(stopped_by_user)'으로 전달했습니다")
        self.l3.pack_forget()
        self.flash_until = time.time() + ms / 1000
        self._place_and_show()
        if self.flash_job:
            self.top.after_cancel(self.flash_job)
        self.flash_job = self.top.after(ms, self._end_flash)

    def _end_flash(self):
        self.flash_job = None
        self.flash_until = 0
        self.hide(force=True)
        self._colors(self.BG)
        self.l3.pack()


# ====================================================================== 환경설정 창

SENSITIVITY = [("낮음 (200px 이상 이동 시 중지)", 200), ("보통 (100px)", 100), ("높음 (50px)", 50),
               ("매우 높음 (25px)", 25)]


class SettingsWindow:
    def __init__(self, root, app):
        import tkinter as tk
        from tkinter import ttk
        self.tk, self.ttk = tk, ttk
        self.app = app
        cfg = app.cfg.snapshot()
        self.cfg = cfg
        self.win = tk.Toplevel(root)
        self.win.title("PC Bridge 환경설정")
        self.win.geometry("860x700")
        self.win.minsize(760, 600)
        self.win.protocol("WM_DELETE_WINDOW", self.close)  # X = 창만 닫기
        try:
            from PIL import ImageTk
            from bridge_icon import make_icon_image
            self._icon = ImageTk.PhotoImage(make_icon_image("idle", 32))
            self.win.iconphoto(False, self._icon)
        except Exception:
            pass
        style = ttk.Style(self.win)
        try:
            style.theme_use("vista")
        except Exception:
            pass
        default_font = ("Malgun Gothic", 9)
        self.win.option_add("*Font", default_font)

        nb = ttk.Notebook(self.win)
        nb.pack(fill="both", expand=True, padx=10, pady=(10, 4))
        self._tab_log(nb, cfg)
        self._tab_policy(nb, cfg)
        self._tab_overlay(nb, cfg)

        bar = ttk.Frame(self.win)
        bar.pack(fill="x", padx=10, pady=(0, 10))
        self.status = ttk.Label(bar, text=f"설정 파일: {app.paths['config']}", foreground="#555")
        self.status.pack(side="left")
        ttk.Button(bar, text="닫기", command=self.close).pack(side="right")
        ttk.Button(bar, text="저장 (즉시 적용)", command=self.save).pack(side="right", padx=6)
        ttk.Button(bar, text="기본값 복원", command=self.reset_defaults).pack(side="right")
        self.focus()

    # -------------------------------------------------------------- 공통
    def alive(self) -> bool:
        try:
            return bool(self.win.winfo_exists())
        except Exception:
            return False

    def focus(self):
        self.win.deiconify()
        self.win.lift()
        self.win.attributes("-topmost", True)
        self.win.after(300, lambda: self.win.attributes("-topmost", False))
        self.win.focus_force()

    def close(self):
        self.win.destroy()

    def _section(self, parent, text):
        f = self.ttk.LabelFrame(parent, text=text, padding=8)
        f.pack(fill="x", padx=8, pady=6)
        return f

    # -------------------------------------------------------------- 탭: 로그
    def _tab_log(self, nb, cfg):
        tk, ttk = self.tk, self.ttk
        t = ttk.Frame(nb, padding=6)
        nb.add(t, text="  상세 로그  ")
        lg = cfg["log"]
        s = self._section(t, "로그 설정")
        self.v_level = tk.StringVar(value=lg["level"])
        ttk.Label(s, text="로그 레벨").grid(row=0, column=0, sticky="w")
        ttk.Radiobutton(s, text="INFO (기본)", variable=self.v_level, value="INFO").grid(row=0, column=1, sticky="w")
        ttk.Radiobutton(s, text="DEBUG (상세 로그 — 받은 명령 파라미터까지 기록)", variable=self.v_level,
                        value="DEBUG").grid(row=0, column=2, sticky="w")
        self.v_maxmb = tk.IntVar(value=lg["max_mb"])
        self.v_backup = tk.IntVar(value=lg["backup_count"])
        self.v_days = tk.IntVar(value=lg["retention_days"])
        for r, (label, var, lo, hi, unit) in enumerate([
                ("로그 파일 최대 용량", self.v_maxmb, 1, 200, "MB (넘으면 새 파일로 교체)"),
                ("보관할 이전 로그 파일 수", self.v_backup, 1, 50, "개"),
                ("보관 일수", self.v_days, 0, 3650, "일 (지난 로그·작업 로그 자동 삭제, 0 = 무기한)")], start=1):
            ttk.Label(s, text=label).grid(row=r, column=0, sticky="w", pady=3)
            ttk.Spinbox(s, from_=lo, to=hi, textvariable=var, width=8).grid(row=r, column=1, sticky="w")
            ttk.Label(s, text=unit, foreground="#555").grid(row=r, column=2, sticky="w")
        self.v_mask = tk.BooleanVar(value=lg["mask_sensitive"])
        ttk.Checkbutton(s, text="민감 텍스트 마스킹 (입력 텍스트·클립보드 내용·비밀번호/토큰/카드번호 패턴을 로그에서 가림)",
                        variable=self.v_mask).grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))

        s2 = self._section(t, "바로 열기")
        p = self.app.paths
        buttons = [("로그 파일 (bridge.log)", p["log_file"]), ("로그 폴더", p["logs"]),
                   ("설치 폴더", p["base"]), ("실시간 출력 (live.log)", p["live_log"]),
                   ("config.json", p["config"]), ("SKILL.md", p["skill"])]
        for i, (label, path) in enumerate(buttons):
            ttk.Button(s2, text=label, command=lambda x=path: self.app.open_path(x)).grid(
                row=i // 3, column=i % 3, sticky="ew", padx=4, pady=3)
        ttk.Button(s2, text="SKILL.md 다시 생성 (현재 경로 반영)", command=self._regen_skill).grid(
            row=2, column=0, columnspan=3, sticky="ew", padx=4, pady=(8, 2))
        for c in range(3):
            s2.columnconfigure(c, weight=1)
        info = self._section(t, "정보")
        ttk.Label(info, text=f"PC Bridge v{self.app.version}   |   설치 폴더: {p['base']}", foreground="#333").pack(anchor="w")

    def _regen_skill(self):
        try:
            path = self.app.gen_skill()
            self.status.configure(text=f"SKILL.md 생성 완료: {path}", foreground="#1a7f37")
        except Exception as e:
            self.status.configure(text=f"SKILL.md 생성 실패: {e}", foreground="#c00")

    # -------------------------------------------------------------- 탭: 정책
    def _tab_policy(self, nb, cfg):
        tk, ttk = self.tk, self.ttk
        outer = ttk.Frame(nb)
        nb.add(outer, text="  보안 정책 (블랙/화이트리스트)  ")
        canvas = tk.Canvas(outer, highlightthickness=0)
        sb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        t = ttk.Frame(canvas, padding=6)
        t.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win_id = canvas.create_window((0, 0), window=t, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win_id, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        canvas.bind_all("<MouseWheel>", lambda e: canvas.yview_scroll(int(-e.delta / 120), "units")
                        if self.alive() and str(e.widget).startswith(str(outer)) else None)
        pol = cfg["policy"]

        s = self._section(t, "동작 모드")
        self.v_mode = tk.StringVar(value=pol["mode"])
        ttk.Radiobutton(s, text="블랙리스트 모드 (기본) — 차단 목록에 있는 앱·액션·명령만 막고 나머지는 모두 허용",
                        variable=self.v_mode, value="blacklist").pack(anchor="w")
        ttk.Radiobutton(s, text="화이트리스트 모드 — 허용 목록에 있는 앱·액션·명령만 실행 (가장 안전)",
                        variable=self.v_mode, value="whitelist").pack(anchor="w")

        s = self._section(t, "앱 / 프로세스 목록  (예: chrome.exe, notepad.exe)")
        procs = sorted(self.app.window_processes())
        self.lb_blocked = self._list_editor(s, "차단(보호) 앱 — 종료·조작·실행 금지", pol["blocked_apps"], procs, 0)
        self.lb_allowed = self._list_editor(s, "허용 앱 — 화이트리스트 모드에서만 사용", pol["allowed_apps"], procs, 1)
        ttk.Label(s, text="시스템 핵심 프로세스(항상 종료 보호): " + ", ".join(SYSTEM_PROTECTED[:12]) + " …",
                  foreground="#666", wraplength=780).grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))

        s = self._section(t, "액션별 허용 / 차단  (체크 해제 = 차단)")
        self.v_actions = {}
        labels = self.app.action_labels
        for i, a in enumerate(ACTION_NAMES):
            v = tk.BooleanVar(value=pol["actions"].get(a, True) or a in ALWAYS_ALLOWED)
            cb = ttk.Checkbutton(s, text=f"{a}  ({labels.get(a, '')})", variable=v)
            if a in ALWAYS_ALLOWED:
                cb.state(["disabled"])
            cb.grid(row=i // 3, column=i % 3, sticky="w", padx=4, pady=1)
            self.v_actions[a] = v
        row = (len(ACTION_NAMES) + 2) // 3
        bf = ttk.Frame(s)
        bf.grid(row=row, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Button(bf, text="모두 허용", command=lambda: [v.set(True) for v in self.v_actions.values()]).pack(side="left")
        ttk.Button(bf, text="GUI 조작 액션만 차단", command=self._block_gui).pack(side="left", padx=6)

        s = self._section(t, "위험 셸 명령 패턴 (run_shell / start_job, 정규식 한 줄에 하나)")
        ttk.Label(s, text="차단 패턴 — 두 모드 모두 적용", foreground="#555").pack(anchor="w")
        self.tx_deny = self._text(s, pol["shell_deny_patterns"], 8)
        ttk.Label(s, text="허용 패턴 — 화이트리스트 모드에서는 여기에 맞는 명령만 실행 (예: ^python\\b, ^git\\s+status)",
                  foreground="#555").pack(anchor="w", pady=(6, 0))
        self.tx_allow = self._text(s, pol["shell_allow_patterns"], 4)

        s = self._section(t, "추가 안전 옵션")
        self.v_syschg = tk.BooleanVar(value=pol["allow_system_changes"])
        self.v_permdel = tk.BooleanVar(value=pol["allow_permanent_delete"])
        ttk.Checkbutton(s, text="시스템 변경 허용 (system_control 의 서비스 시작/중지·작업 실행·레지스트리 쓰기)",
                        variable=self.v_syschg).pack(anchor="w")
        ttk.Checkbutton(s, text="영구 삭제 허용 (file_ops delete + permanent:true 일 때만; 끄면 휴지통 이동만 가능)",
                        variable=self.v_permdel).pack(anchor="w")

    def _block_gui(self):
        for a in ("mouse_click", "mouse_move", "mouse_drag", "mouse_scroll", "type_text", "hotkey", "key_press",
                  "ui_action", "window_control"):
            self.v_actions[a].set(False)

    def _text(self, parent, lines, height):
        tx = self.tk.Text(parent, height=height, width=90, font=("Consolas", 9), wrap="none")
        tx.insert("1.0", "\n".join(lines))
        tx.pack(fill="x", pady=2)
        return tx

    def _list_editor(self, parent, title, items, choices, col):
        tk, ttk = self.tk, self.ttk
        f = ttk.Frame(parent)
        f.grid(row=0, column=col, sticky="nsew", padx=6)
        parent.columnconfigure(col, weight=1)
        ttk.Label(f, text=title).pack(anchor="w")
        lb = tk.Listbox(f, height=6, exportselection=False)
        for it in items:
            lb.insert("end", it)
        lb.pack(fill="x")
        row = ttk.Frame(f)
        row.pack(fill="x", pady=3)
        ent = ttk.Combobox(row, values=choices, width=24)
        ent.pack(side="left", fill="x", expand=True)

        def add():
            v = ent.get().strip()
            if v and v.lower() not in [x.lower() for x in lb.get(0, "end")]:
                lb.insert("end", v)
            ent.set("")

        def remove():
            for i in reversed(lb.curselection()):
                lb.delete(i)

        ttk.Button(row, text="추가", width=6, command=add).pack(side="left", padx=2)
        ttk.Button(row, text="삭제", width=6, command=remove).pack(side="left")
        return lb

    # -------------------------------------------------------------- 탭: 오버레이·중지
    def _tab_overlay(self, nb, cfg):
        tk, ttk = self.tk, self.ttk
        t = ttk.Frame(nb, padding=6)
        nb.add(t, text="  오버레이 & 강제 중지  ")
        ov, st = cfg["overlay"], cfg["stop"]
        s = self._section(t, "작업 중 상단 배너")
        self.v_ov = tk.BooleanVar(value=ov["enabled"])
        ttk.Checkbutton(s, text="GUI 조작 중 화면 상단에 '작업 중 / 강제 중지 안내' 배너 표시 (클릭 투과·포커스 안 뺏음)",
                        variable=self.v_ov).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(s, text="불투명도").grid(row=1, column=0, sticky="w", pady=4)
        self.v_opacity = tk.DoubleVar(value=ov["opacity"])
        ttk.Scale(s, from_=0.4, to=1.0, variable=self.v_opacity, length=240).grid(row=1, column=1, sticky="w")
        ttk.Button(s, text="배너 미리보기 (3초)", command=self._preview).grid(row=1, column=2, padx=8)

        s = self._section(t, "비상 강제 중지")
        ttk.Label(s, text="강제 중지 단축키").grid(row=0, column=0, sticky="w")
        self.v_hotkey = tk.StringVar(value=st["hotkey"])
        ttk.Entry(s, textvariable=self.v_hotkey, width=32).grid(row=0, column=1, sticky="w", padx=4)
        ttk.Button(s, text="기본값", command=lambda: self.v_hotkey.set(DEFAULT_CONFIG["stop"]["hotkey"])).grid(
            row=0, column=2, sticky="w")
        ttk.Label(s, text="형식: ctrl+alt+shift+backspace / ctrl+alt+f12 처럼 + 로 연결 (수정키 포함 2개 이상)",
                  foreground="#555").grid(row=1, column=0, columnspan=3, sticky="w", pady=(0, 6))
        self.v_mouse = tk.BooleanVar(value=st["mouse_detect"])
        ttk.Checkbutton(s, text="GUI 조작 중 사용자가 마우스를 움직이면 강제 중지", variable=self.v_mouse).grid(
            row=2, column=0, columnspan=3, sticky="w")
        ttk.Label(s, text="마우스 개입 감지 민감도").grid(row=3, column=0, sticky="w", pady=4)
        names = [n for n, _ in SENSITIVITY]
        cur = st["mouse_threshold_px"]
        pick = min(SENSITIVITY, key=lambda x: abs(x[1] - cur))[0]
        self.v_sens = tk.StringVar(value=pick)
        ttk.Combobox(s, values=names, textvariable=self.v_sens, state="readonly", width=30).grid(
            row=3, column=1, columnspan=2, sticky="w", padx=4)
        self.v_autopause = tk.BooleanVar(value=st["auto_pause"])
        self.v_stopjobs = tk.BooleanVar(value=st["stop_jobs"])
        ttk.Checkbutton(s, text="강제 중지 후 브리지 자동 일시정지 (트레이 '재개'를 누를 때까지 새 명령 보류)",
                        variable=self.v_autopause).grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 0))
        ttk.Checkbutton(s, text="강제 중지 시 백그라운드 작업(start_job)도 함께 중지", variable=self.v_stopjobs).grid(
            row=5, column=0, columnspan=3, sticky="w")

        s = self._section(t, "시작 옵션")
        self.v_autostart = tk.BooleanVar(value=self.app.autostart_get())
        ttk.Checkbutton(s, text="Windows 로그인 시 자동 실행 (백그라운드 트레이)", variable=self.v_autostart).pack(anchor="w")

    def _preview(self):
        self.app.ui.show_overlay("preview", "배너 미리보기 — 3초 후 사라집니다")
        self.win.after(3000, self.app.ui.hide_overlay)

    # -------------------------------------------------------------- 저장
    def _collect(self) -> dict:
        new = self.app.cfg.snapshot()
        new["log"].update(level=self.v_level.get(), max_mb=int(self.v_maxmb.get()),
                          backup_count=int(self.v_backup.get()), retention_days=int(self.v_days.get()),
                          mask_sensitive=bool(self.v_mask.get()))
        lines = lambda tx: [x.strip() for x in tx.get("1.0", "end").splitlines() if x.strip()]  # noqa: E731
        new["policy"].update(
            mode=self.v_mode.get(), blocked_apps=list(self.lb_blocked.get(0, "end")),
            allowed_apps=list(self.lb_allowed.get(0, "end")),
            actions={a: (bool(v.get()) or a in ALWAYS_ALLOWED) for a, v in self.v_actions.items()},
            shell_deny_patterns=lines(self.tx_deny), shell_allow_patterns=lines(self.tx_allow),
            allow_system_changes=bool(self.v_syschg.get()), allow_permanent_delete=bool(self.v_permdel.get()))
        new["overlay"].update(enabled=bool(self.v_ov.get()), opacity=round(float(self.v_opacity.get()), 2))
        new["stop"].update(hotkey=self.v_hotkey.get().strip().lower(), mouse_detect=bool(self.v_mouse.get()),
                           mouse_threshold_px=dict(SENSITIVITY)[self.v_sens.get()],
                           auto_pause=bool(self.v_autopause.get()), stop_jobs=bool(self.v_stopjobs.get()))
        return new

    def save(self):
        from tkinter import messagebox
        try:
            new = self._collect()
            if new["policy"]["mode"] == "whitelist" and not new["policy"]["allowed_apps"]:
                if not messagebox.askyesno("화이트리스트 모드", "허용 앱 목록이 비어 있어 앱 조작·실행이 모두 막힙니다.\n그래도 저장할까요?",
                                           parent=self.win):
                    return
            self.app.cfg.update(new)
            msg = "저장 완료 — 재시작 없이 바로 적용됐습니다"
            want = bool(self.v_autostart.get())
            if want != self.app.autostart_get():
                self.app.autostart_set(want)
                msg += f" (자동 실행 {'등록' if want else '해제'})"
            self.status.configure(text=msg, foreground="#1a7f37")
        except ValueError as e:
            messagebox.showerror("설정 오류", str(e), parent=self.win)
        except Exception as e:
            log.exception("설정 저장 실패")
            messagebox.showerror("저장 실패", repr(e), parent=self.win)

    def reset_defaults(self):
        from tkinter import messagebox
        if not messagebox.askyesno("기본값 복원", "모든 설정을 기본값으로 되돌릴까요?", parent=self.win):
            return
        import copy
        self.app.cfg.update(copy.deepcopy(DEFAULT_CONFIG))
        self.win.destroy()
        self.app.ui.open_settings()
