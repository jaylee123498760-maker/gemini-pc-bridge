# -*- coding: utf-8 -*-
"""PC Bridge 빌드 스크립트 — build_installer.bat 에서 호출.

1) PyInstaller 로 Python 런타임·라이브러리를 묶은 콘솔 없는 dist/PCBridge/PCBridge.exe (onedir)
2) Inno Setup(ISCC) 으로 원클릭 설치 파일 dist/PC-Bridge-Setup.exe
   - ISCC 가 없으면 winget 으로 Inno Setup(사용자 범위) 설치를 시도
   - 그래도 없으면 dist/PCBridge-portable.zip (압축 풀고 PCBridge.exe 실행) 으로 대체

사용: python build.py [--skip-exe] [--skip-installer]
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
WORK = Path(tempfile.gettempdir()) / "pcbridge-build"   # 중간 산출물은 임시 폴더(OneDrive 동기화 방지)
APP_DIST = DIST / "PCBridge"


def version() -> str:
    m = re.search(r'^VERSION = "([^"]+)"', (ROOT / "bridge.py").read_text(encoding="utf-8"), re.M)
    return m.group(1) if m else "0.0.0"


def find_uv():
    for c in (ROOT / ".uv" / "uv.exe", shutil.which("uv")):
        if c and Path(c).exists():
            return str(c)
    return None


def ensure_pyinstaller():
    try:
        import PyInstaller  # noqa: F401
        return
    except ImportError:
        pass
    uv = find_uv()
    cmd = [uv, "pip", "install", "--python", sys.executable, "pyinstaller"] if uv else \
        [sys.executable, "-m", "pip", "install", "pyinstaller"]
    print("[build] PyInstaller 설치:", " ".join(cmd))
    subprocess.check_call(cmd)


def _rmtree(path: Path, tries: int = 8):
    """OneDrive/백신이 잠깐 파일을 잡고 있어도 재시도하며 삭제."""
    import stat
    import time

    def onexc(fn, p, exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            fn(p)
        except OSError:
            pass
    for i in range(tries):
        if not path.exists():
            return
        try:
            shutil.rmtree(path, onexc=onexc)
        except OSError:
            pass
        if not path.exists():
            return
        time.sleep(1.5)
    raise SystemExit(f"[build] 폴더를 지울 수 없습니다 (사용 중?): {path}")


def build_exe():
    ensure_pyinstaller()
    sys.path.insert(0, str(ROOT))
    from bridge_icon import save_ico
    ico = ROOT / "assets" / "pcbridge.ico"
    ico.parent.mkdir(exist_ok=True)
    save_ico(ico)
    tmp_dist = WORK / "dist"
    _rmtree(tmp_dist / "PCBridge")
    sep = os.pathsep
    args = [
        str(ROOT / "bridge.py"), "--name", "PCBridge", "--noconfirm", "--clean", "--windowed", "--onedir",
        "--icon", str(ico), "--distpath", str(tmp_dist), "--workpath", str(WORK / "work"), "--specpath", str(WORK),
        "--paths", str(ROOT),
        "--add-data", f"{ROOT / 'templates'}{sep}templates",
        "--add-data", f"{ROOT / 'cleanup_media.bat'}{sep}.",
        "--add-data", f"{ROOT / 'tools' / 'cleanup_media.ps1'}{sep}tools",
        "--hidden-import", "pystray._win32",
        "--hidden-import", "bridge_ext", "--hidden-import", "bridge_ui", "--hidden-import", "bridge_config",
        "--hidden-import", "bridge_icon", "--hidden-import", "pyaudiowpatch", "--hidden-import", "win32timezone",
        "--collect-all", "uiautomation", "--collect-all", "winrt", "--collect-submodules", "pycaw",
        "--collect-submodules", "send2trash", "--collect-all", "imageio_ffmpeg", "--collect-submodules", "comtypes",
        "--exclude-module", "matplotlib", "--exclude-module", "scipy", "--exclude-module", "pandas",
        "--exclude-module", "IPython", "--exclude-module", "pytest", "--exclude-module", "PyInstaller",
    ]
    print("[build] PyInstaller 실행 ...")
    import PyInstaller.__main__
    PyInstaller.__main__.run(args)
    if not (tmp_dist / "PCBridge" / "PCBridge.exe").exists():
        raise SystemExit("[build] PCBridge.exe 생성 실패")
    # 임시 폴더에서 빌드 후 dist 로 복사 (OneDrive 폴더에서 PyInstaller 가 직접 지우다 잠기는 문제 방지)
    _rmtree(APP_DIST)
    shutil.copytree(tmp_dist / "PCBridge", APP_DIST)
    exe = APP_DIST / "PCBridge.exe"
    if not exe.exists():
        raise SystemExit("[build] PCBridge.exe 생성 실패")
    # 설치판에 함께 들어갈 문서
    for f in ("README.md", "PROTOCOL.md"):
        if (ROOT / f).exists():
            shutil.copy2(ROOT / f, APP_DIST / f)
    size = sum(p.stat().st_size for p in APP_DIST.rglob("*") if p.is_file())
    print(f"[build] OK {exe}  (폴더 전체 {size / 1e6:.1f} MB)")
    return exe


def find_iscc():
    cands = [shutil.which("iscc"), shutil.which("ISCC"),
             Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Inno Setup 6" / "ISCC.exe",
             Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Inno Setup 6" / "ISCC.exe",
             Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Inno Setup 6" / "ISCC.exe"]
    for c in cands:
        if c and Path(c).exists():
            return str(c)
    return None


def build_installer():
    iscc = find_iscc()
    if not iscc and shutil.which("winget"):
        print("[build] Inno Setup 이 없어 winget 으로 설치합니다 (사용자 범위, 관리자 권한 불필요) ...")
        subprocess.call(["winget", "install", "--id", "JRSoftware.InnoSetup", "-e", "--scope", "user", "--silent",
                         "--accept-package-agreements", "--accept-source-agreements"])
        iscc = find_iscc()
    if not iscc:
        out = DIST / "PCBridge-portable.zip"
        print("[build] Inno Setup 을 찾지 못해 포터블 zip 으로 대체합니다:", out)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            for f in APP_DIST.rglob("*"):
                if f.is_file():
                    z.write(f, Path("PCBridge") / f.relative_to(APP_DIST))
        print(f"[build] OK {out} ({out.stat().st_size / 1e6:.1f} MB) — 압축을 풀고 PCBridge.exe 실행")
        return out
    iss = ROOT / "installer" / "PCBridge.iss"
    cmd = [iscc, f"/DAppVer={version()}", f"/DSrcRoot={ROOT}", f"/DAppDist={APP_DIST}", f"/DOutDir={DIST}", str(iss)]
    print("[build] Inno Setup:", iscc)
    subprocess.check_call(cmd)
    out = DIST / "PC-Bridge-Setup.exe"
    print(f"[build] OK {out} ({out.stat().st_size / 1e6:.1f} MB)")
    return out


def main():
    os.chdir(ROOT)
    DIST.mkdir(exist_ok=True)
    print(f"=== PC Bridge {version()} build ===")
    if "--skip-exe" not in sys.argv:
        build_exe()
    if "--skip-installer" not in sys.argv:
        build_installer()
    print("=== 완료 ===")


if __name__ == "__main__":
    main()
