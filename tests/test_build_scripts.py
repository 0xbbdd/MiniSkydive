"""Regression checks for the Windows build / install scripts."""
from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def _text(rel: str) -> str:
    return (REPO_ROOT / rel).read_text(encoding="utf-8")


def test_gitignore_covers_windows_and_arena_build_outputs():
    entries = {ln.strip() for ln in _text(".gitignore").splitlines()}
    for expected in ("windows/build/", "windows/*.spec", "/SkyDive-Arena.html", "dist/"):
        assert expected in entries, f".gitignore must ignore build artifact {expected!r}"


def test_build_exe_bat_aborts_on_failure_and_resolves_icon_in_both_layouts():
    bat = _text("windows/build_exe.bat")
    # Source checkout layout (windows/) and packaged zip layout (root/) both ship the icon at assets/.
    assert "--icon=assets\\MiniSkydive.ico" in bat
    assert "--icon=..\\assets\\MiniSkydive.ico" in bat
    # A failed pip install / PyInstaller run must exit non-zero instead of printing [OK].
    assert bat.count("if errorlevel 1") >= 2
    assert 'if not exist "dist\\MiniSkydive.exe"' in bat
    ok_index = bat.index("[OK] Standalone executable ready")
    assert "exit /b 1" in bat[:ok_index]


def test_install_windows_bat_checks_python_version_and_venv_creation():
    bat = _text("windows/install_windows.bat")
    assert "sys.version_info >= (3, 11)" in bat
    assert 'if not exist ".venv\\Scripts\\python.exe"' in bat


def test_package_windows_sh_preflights_toolchain():
    sh = _text("windows/package_windows.sh")
    preflight = sh[: sh.index("STAGE=")]
    assert "for tool in rsync zip unzip curl go" in preflight
    assert 'command -v "$tool"' in preflight
    assert ".venv/bin/python" in preflight


def test_start_windows_bat_waits_for_brain_and_reuses_running_instance():
    bat = _text("windows/start_windows.bat")
    # No fixed sleep: poll /health like the Go launcher and linux/start_linux.sh.
    assert "timeout /t 2" not in bat
    assert "windows\\brain_health.py --port %PORT_BRAIN%" in bat
    assert "--wait %SKYDIVE_STARTUP_TIMEOUT%" in bat
    # A brain that never becomes ready must abort with the log tail, not launch
    # the companion against a dead websocket.
    assert "brain failed to start" in bat
    assert "exit /b 1" in bat
    # An already-running brain is reused; only a self-started one is owned.
    assert "Reusing the MiniSkydive Brain already running" in bat
    assert "--owns-backend" in bat


def test_install_linux_sh_checks_ensurepip_before_venv_branch():
    sh = _text("linux/install_linux.sh")
    # Without python3-venv (Debian/Ubuntu), venv --help succeeds but the actual
    # venv creation fails; the script must fall through to the uv path instead.
    assert '"$PYTHON_BIN" -c \'import ensurepip\'' in sh
    ensurepip_probe = sh.index("import ensurepip")
    uv_fallback = sh.index("uv venv --python 3.12")
    assert ensurepip_probe < uv_fallback


def test_install_plugin_ps1_writes_bomless_utf8_json():
    ps1 = _text("plugin/install_plugin.ps1")
    assert "UTF8Encoding($false)" in ps1
    assert 'Set-Content -Path (Join-Path $Dst "mcp_config.json")' not in ps1
