# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec cho Tram kiem Claude (ClaudeStation.exe).

Build: chay build_station.cmd (hoac, tu thu muc chua spec nay):
    <python co pyinstaller> -m PyInstaller claude_station.spec --clean --noconfirm

Ra: dist/ClaudeStation.exe — onefile, console, chay tren Windows 10/11 64-bit KHONG can cai Python.

Chi goi thu tram can: station.py + module `claude_usage` (httpx, websockets). Khong keo app Tool Story / ML.
`claude_usage.py` lay theo thu tu: nam canh spec (repo rieng TramEXE do export_repo.py chep ra) ->
../backend/app/services/claude_usage.py (repo chinh). Goi thanh module ten `claude_usage` (station.py import ten nay
khi sys.frozen).
"""

from pathlib import Path

HERE = Path(SPECPATH).resolve()
_beside = HERE / "claude_usage.py"
_repo = HERE.parent / "backend" / "app" / "services" / "claude_usage.py"
if _beside.is_file():
    USAGE_DIR = HERE
elif _repo.is_file():
    USAGE_DIR = _repo.parent
else:
    raise SystemExit(f"Khong thay claude_usage.py tai {_beside} hay {_repo}")

# Venv backend co rat nhieu goi (ML, GUI...). PyInstaller chi theo import, nhung vai goi bi keo gian tiep
# (httpx._main thu import click/rich/pygments neu co) -> loai han de exe gon.
EXCLUDES = [
    "tkinter", "_tkinter", "click", "rich", "pygments", "IPython", "jupyter_client", "matplotlib", "numpy",
    "pandas", "scipy", "PIL", "cv2", "torch", "onnxruntime", "ctranslate2", "faster_whisper", "av",
    "playwright", "curl_cffi", "fastapi", "starlette", "uvicorn", "pydantic", "sqlalchemy", "app",
    "pytest", "_pytest", "setuptools", "pkg_resources", "distutils", "lib2to3", "pydoc_data", "test", "unittest",
]

a = Analysis(
    [str(HERE / "station.py")],
    pathex=[str(USAGE_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=[
        "claude_usage",
        "websockets.asyncio.client",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDES,
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ClaudeStation",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
