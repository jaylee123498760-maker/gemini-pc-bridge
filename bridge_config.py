# -*- coding: utf-8 -*-
"""PC Bridge v2 — config.json 로드/저장/핫 리로드, 보안 정책(블랙/화이트리스트), 로그 설정."""
from __future__ import annotations

import copy
import json
import logging
import logging.handlers
import os
import re
import threading
import time
from pathlib import Path

# 시스템 핵심 프로세스: 항상 종료 보호 (force:true 로만 우회, 브리지 자신은 절대 불가)
SYSTEM_PROTECTED = [
    "explorer.exe", "dwm.exe", "csrss.exe", "winlogon.exe", "wininit.exe", "services.exe",
    "lsass.exe", "smss.exe", "svchost.exe", "system", "registry", "fontdrvhost.exe",
    "sihost.exe", "ctfmon.exe", "taskhostw.exe", "startmenuexperiencehost.exe",
    "shellexperiencehost.exe", "searchhost.exe", "textinputhost.exe", "runtimebroker.exe",
    "audiodg.exe", "lsaiso.exe", "msmpeng.exe", "securityhealthservice.exe", "spoolsv.exe",
    "conhost.exe", "applicationframehost.exe", "lockapp.exe", "logonui.exe",
]

DEFAULT_SHELL_DENY = [
    r"\bformat(\.com)?\s+[a-z]:",
    r"\bdiskpart\b",
    r"\b(Format-Volume|Clear-Disk|Initialize-Disk|Remove-Partition)\b",
    r"\b(rd|rmdir)\s+(/[a-z]\s+)*/s\s+(/[a-z]\s+)*[\"']?[a-z]:\\?[\"']?\s*$",
    r"\bdel\s+(/[a-z]\s+)*/s\s+(/[a-z]\s+)*[\"']?[a-z]:\\\*?",
    r"Remove-Item\b[^;|]*-Recurse[^;|]*\s[\"']?[a-z]:\\?[\"']?(\s|$)",
    r"\b(shutdown(\.exe)?\s+/[srfp]|Stop-Computer|Restart-Computer)\b",
    r"\bbcdedit\b",
    r"\b(vssadmin|wbadmin)\s+delete\b",
    r"\bcipher\s+/w\b",
    r"\breg(\.exe)?\s+delete\s+HK(LM|EY_LOCAL_MACHINE)",
    r"\bSet-ExecutionPolicy\b[^;|]*LocalMachine",
    r"\b(takeown|icacls)\b[^;|]*[a-z]:\\windows",
    r"PCBridge[\\/]+(config\.json|stop\.request)",   # AI가 브리지 정책 파일을 고치는 것 방지
]

ACTION_NAMES = [
    # v1
    "ping", "run_shell", "start_job", "job_status", "stop_job", "list_jobs", "list_windows",
    "screenshot", "ui_tree", "ui_action", "mouse_click", "type_text", "hotkey", "open_url",
    "launch_app", "close_app", "restore_last_app", "audio_capture", "wait", "get_result", "cancel",
    # v2
    "mouse_move", "mouse_drag", "mouse_scroll", "key_press", "window_control", "clipboard",
    "file_ops", "system_info", "system_control", "screen_record", "screen_ocr",
]
ALWAYS_ALLOWED = {"ping", "cancel", "get_result", "job_status", "list_jobs"}

DEFAULT_CONFIG = {
    "version": 2,
    "log": {"level": "INFO", "max_mb": 5, "backup_count": 5, "retention_days": 14, "mask_sensitive": True},
    "policy": {
        "mode": "blacklist",                       # blacklist | whitelist
        "blocked_apps": [],                        # 블랙리스트: 조작·종료·실행 차단 앱
        "allowed_apps": [],                        # 화이트리스트: 이 앱만 조작·실행 허용
        "actions": {a: True for a in ACTION_NAMES},
        "shell_deny_patterns": DEFAULT_SHELL_DENY,
        "shell_allow_patterns": [],                # 화이트리스트: 이 패턴에 맞는 명령만 실행
        "allow_system_changes": False,             # 서비스/작업 스케줄러/레지스트리 변경
        "allow_permanent_delete": True,            # file_ops delete(permanent:true) 허용
    },
    "overlay": {"enabled": True, "opacity": 0.9},
    "stop": {"hotkey": "ctrl+alt+shift+backspace", "mouse_detect": True, "mouse_threshold_px": 100,
             "auto_pause": True, "stop_jobs": False},
}


def _deep_merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class PolicyError(Exception):
    def __init__(self, message: str, rule: str = ""):
        super().__init__(message)
        self.message = message
        self.rule = rule


class Config:
    def __init__(self, path: Path, legacy_protected: Path | None = None):
        self.path = path
        self.lock = threading.RLock()
        self.listeners: list = []
        self._mtime = None
        self.data = copy.deepcopy(DEFAULT_CONFIG)
        if path.exists():
            self._load()
        else:
            # v1 protected_apps.json 의 user 목록을 이어받음
            if legacy_protected and legacy_protected.exists():
                try:
                    old = json.loads(legacy_protected.read_text(encoding="utf-8-sig"))
                    self.data["policy"]["blocked_apps"] = [str(x) for x in old.get("user", [])]
                except Exception:
                    pass
            self.save()
        self._compile()

    # ---------------------------------------------------------- IO
    def _load(self):
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
            merged = _deep_merge(DEFAULT_CONFIG, raw)
            for a in ACTION_NAMES:  # 새 액션은 기본 허용
                merged["policy"]["actions"].setdefault(a, True)
            self.data = merged
            self._mtime = self.path.stat().st_mtime_ns
        except Exception as e:
            logging.getLogger("bridge").error("config.json 읽기 실패 (기본값 사용): %r", e)

    def save(self):
        with self.lock:
            tmp = self.path.with_name(self.path.name + ".tmp")
            tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, self.path)
            self._mtime = self.path.stat().st_mtime_ns

    def update(self, new_data: dict):
        """GUI 저장 → 검증 → 파일 저장 → 리스너(핫 리로드) 호출."""
        merged = _deep_merge(DEFAULT_CONFIG, new_data)
        errs = validate(merged)
        if errs:
            raise ValueError("\n".join(errs))
        with self.lock:
            self.data = merged
            self._compile()
            self.save()
        self._notify()

    def watch_once(self) -> bool:
        """외부에서 config.json 을 고쳤으면 다시 읽기. 바뀌었으면 True."""
        try:
            m = self.path.stat().st_mtime_ns
        except FileNotFoundError:
            return False
        if m == self._mtime:
            return False
        with self.lock:
            old = copy.deepcopy(self.data)
            self._load()
            if validate(self.data):
                self.data = old
                self._mtime = m
                return False
            self._compile()
        self._notify()
        return True

    def _notify(self):
        for fn in list(self.listeners):
            try:
                fn(self)
            except Exception:
                logging.getLogger("bridge").exception("config listener 오류")

    def get(self, *keys, default=None):
        with self.lock:
            d = self.data
            for k in keys:
                if not isinstance(d, dict) or k not in d:
                    return default
                d = d[k]
            return copy.deepcopy(d) if isinstance(d, (dict, list)) else d

    def snapshot(self) -> dict:
        with self.lock:
            return copy.deepcopy(self.data)

    # ---------------------------------------------------------- 정책
    def _compile(self):
        pol = self.data["policy"]
        self._deny = [(p, re.compile(p, re.I)) for p in pol.get("shell_deny_patterns", []) if p.strip()]
        self._allow = [(p, re.compile(p, re.I)) for p in pol.get("shell_allow_patterns", []) if p.strip()]

    @property
    def mode(self) -> str:
        return self.get("policy", "mode", default="blacklist")

    def check_action(self, action: str):
        if action in ALWAYS_ALLOWED:
            return
        if not self.get("policy", "actions", default={}).get(action, True):
            raise PolicyError(f"'{action}' 액션은 환경설정에서 차단되어 있습니다", f"action:{action}")

    def check_shell(self, command: str):
        cmd = str(command or "")
        for pat, rx in self._deny:
            if rx.search(cmd):
                raise PolicyError(f"위험 명령 패턴에 걸려 차단됨: {pat}", f"shell_deny:{pat}")
        if self.mode == "whitelist":
            if not any(rx.search(cmd) for _, rx in self._allow):
                raise PolicyError("화이트리스트 모드: 허용된 명령 패턴(shell_allow_patterns)에 맞지 않아 차단됨",
                                  "shell_whitelist")

    @staticmethod
    def _norm(name: str) -> str:
        n = str(name or "").strip().lower()
        return n if n.endswith(".exe") or n in ("system", "registry") else n + ".exe"

    def app_in(self, process_name: str, key: str) -> bool:
        lst = {self._norm(x) for x in self.get("policy", key, default=[])}
        return self._norm(process_name) in lst

    def check_app(self, process_name: str, purpose: str):
        """purpose: launch | control | close"""
        if not process_name or process_name == "?":
            return
        if self.app_in(process_name, "blocked_apps"):
            raise PolicyError(f"{process_name} 은 차단(보호) 앱 목록에 있어 {purpose} 할 수 없습니다", "blocked_apps")
        if self.mode == "whitelist" and not self.app_in(process_name, "allowed_apps"):
            raise PolicyError(f"화이트리스트 모드: {process_name} 은 허용 앱 목록에 없습니다", "allowed_apps")

    def check_system_change(self, what: str):
        if not self.get("policy", "allow_system_changes", default=False):
            raise PolicyError(f"시스템 변경 작업({what})은 환경설정 > 보안 정책 > '시스템 변경 허용'을 켜야 실행됩니다",
                              "allow_system_changes")


def validate(cfg: dict) -> list[str]:
    errs = []
    pol = cfg.get("policy", {})
    if pol.get("mode") not in ("blacklist", "whitelist"):
        errs.append("policy.mode 는 blacklist 또는 whitelist")
    for key in ("shell_deny_patterns", "shell_allow_patterns"):
        for p in pol.get(key, []):
            try:
                re.compile(p)
            except re.error as e:
                errs.append(f"{key} 정규식 오류: {p!r} ({e})")
    lg = cfg.get("log", {})
    if lg.get("level") not in ("INFO", "DEBUG"):
        errs.append("log.level 은 INFO 또는 DEBUG")
    try:
        parse_hotkey(cfg.get("stop", {}).get("hotkey", ""))
    except ValueError as e:
        errs.append(str(e))
    return errs


# ---------------------------------------------------------------- 단축키 파싱
_MOD_VK = {"ctrl": 0x11, "control": 0x11, "alt": 0x12, "shift": 0x10, "win": 0x5B}
_KEY_VK = {"backspace": 0x08, "bs": 0x08, "esc": 0x1B, "escape": 0x1B, "pause": 0x13, "break": 0x13,
           "delete": 0x2E, "del": 0x2E, "end": 0x23, "home": 0x24, "insert": 0x2D, "space": 0x20,
           "enter": 0x0D, "tab": 0x09, "scrolllock": 0x91}
for _i in range(1, 13):
    _KEY_VK[f"f{_i}"] = 0x6F + _i


def parse_hotkey(text: str) -> list[int]:
    parts = [p.strip().lower() for p in re.split(r"\s*\+\s*", str(text or "")) if p.strip()]
    if not parts:
        raise ValueError("강제 중지 단축키가 비어 있습니다")
    vks = []
    for p in parts:
        if p in _MOD_VK:
            vks.append(_MOD_VK[p])
        elif p in _KEY_VK:
            vks.append(_KEY_VK[p])
        elif len(p) == 1 and p.isascii() and p.isalnum():
            vks.append(ord(p.upper()))
        else:
            raise ValueError(f"강제 중지 단축키에서 알 수 없는 키: {p}")
    if not any(v in _MOD_VK.values() for v in vks) or len(vks) < 2:
        raise ValueError("강제 중지 단축키는 수정키(ctrl/alt/shift/win)를 포함한 2개 이상 조합이어야 합니다")
    return vks


def hotkey_display(text: str) -> str:
    return " + ".join(p.strip().capitalize() if len(p.strip()) > 1 else p.strip().upper()
                      for p in str(text).split("+"))


# ---------------------------------------------------------------- 로그
_SECRET_PATTERNS = [
    (re.compile(r"(?i)\b(password|passwd|pwd|token|secret|api[_-]?key|authorization)\b(\s*[:=]\s*|\s+)(\S+)"),
     r"\1\2***"),
    (re.compile(r"\b(sk|pk|ghp|gho|xox[abp])[-_][A-Za-z0-9_\-]{12,}\b"), "***KEY***"),
    (re.compile(r"\b(?:\d[ -]?){13,19}\b"), "***NUM***"),
]


def mask_text(s: str) -> str:
    for rx, rep in _SECRET_PATTERNS:
        s = rx.sub(rep, s)
    return s


def mask_params(params: dict, enabled: bool) -> dict:
    if not enabled:
        return params
    out = {}
    for k, v in (params or {}).items():
        if k in ("text", "value", "data") and isinstance(v, str):
            out[k] = f"<{len(v)}자 마스킹>"
        elif isinstance(v, str):
            out[k] = mask_text(v)
        else:
            out[k] = v
    return out


class MaskFilter(logging.Filter):
    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg

    def filter(self, record):
        if self.cfg.get("log", "mask_sensitive", default=True):
            try:
                msg = record.getMessage()
                masked = mask_text(msg)
                if masked != msg:
                    record.msg, record.args = masked, ()
            except Exception:
                pass
        return True


def configure_logging(log: logging.Logger, cfg: Config, log_file: Path):
    for h in list(log.handlers):
        log.removeHandler(h)
        try:
            h.close()
        except Exception:
            pass
    max_mb = max(1, int(cfg.get("log", "max_mb", default=5)))
    backups = max(1, int(cfg.get("log", "backup_count", default=5)))
    h = logging.handlers.RotatingFileHandler(log_file, maxBytes=max_mb * 1_000_000, backupCount=backups,
                                             encoding="utf-8")
    h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(threadName)s: %(message)s"))
    h.addFilter(MaskFilter(cfg))
    log.addHandler(h)
    log.setLevel(logging.DEBUG if cfg.get("log", "level") == "DEBUG" else logging.INFO)


def cleanup_old_files(cfg: Config, dirs: list[tuple[Path, str]]) -> int:
    days = int(cfg.get("log", "retention_days", default=14))
    if days <= 0:
        return 0
    cutoff = time.time() - days * 86400
    n = 0
    for d, pattern in dirs:
        for f in d.glob(pattern):
            try:
                if f.is_file() and f.stat().st_mtime < cutoff:
                    f.unlink()
                    n += 1
            except OSError:
                pass
    return n
