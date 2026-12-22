"""Tests for Windows-friendly run_safe_bash helpers (cmd /c wrapper, output decoding, safety)."""
import asyncio
import locale
import sys

import pytest

from skydive_agent.actions.bash_tool import (
    check_bash_safety,
    decode_process_output,
    normalize_bash_command,
    parse_bash_directive,
    run_safe_bash,
)


def test_normalize_bash_command_strips_cmd_wrapper():
    assert normalize_bash_command("cmd /c dir /b") == "dir /b"
    assert normalize_bash_command("cmd.exe /c dir /b") == "dir /b"
    assert normalize_bash_command("CMD /C dir /b") == "dir /b"
    assert normalize_bash_command("cmd /d /c dir /b") == "dir /b"
    assert normalize_bash_command('cmd /c "dir /b"') == "dir /b"
    assert normalize_bash_command("cmd /c cmd /c dir /b") == "dir /b"
    assert normalize_bash_command("dir /b") == "dir /b"
    assert normalize_bash_command("echo cmd /c is fine") == "echo cmd /c is fine"
    assert normalize_bash_command("") == ""


def test_parse_bash_directive_normalizes_cmd_wrapper():
    assert parse_bash_directive("run_bash cmd /c dir /b") == "dir /b"
    assert parse_bash_directive("bash cmd.exe /c echo hi") == "echo hi"
    assert parse_bash_directive("run_bash dir /b") == "dir /b"


def test_decode_process_output_prefers_utf8_then_system_codepage(monkeypatch):
    assert decode_process_output("中文.txt".encode("utf-8")) == "中文.txt"
    monkeypatch.setattr(locale, "getpreferredencoding", lambda *args, **kwargs: "gbk")
    assert decode_process_output("测试文件.txt".encode("gbk")) == "测试文件.txt"


def test_check_bash_safety_blocks_windows_destructive_commands():
    for cmd in (
        "rd /s /q C:\\",
        'rmdir /s /q "C:\\"',
        "rd /s /q %USERPROFILE%",
        "rd /s /q $env:USERPROFILE",
        "del /f /s /q C:\\*",
        "del /s /q C:\\",
        "format C:",
        "Remove-Item -Recurse -Force C:\\",
        "Remove-Item -Recurse -Force $env:USERPROFILE",
        "cd /d C:\\ && rd /s /q C:\\",
    ):
        assert check_bash_safety(cmd) is not None, cmd
    for cmd in (
        "dir /b",
        "rd /s /q .\\build",
        "del /q foo.txt",
        "echo format C: is fine",
        "Remove-Item -Recurse D:\\tmp\\foo",
    ):
        assert check_bash_safety(cmd) is None, cmd


def test_run_safe_bash_normalizes_nested_cmd_wrapper_before_safety(tmp_path):
    blocked = asyncio.run(run_safe_bash("cmd /c rd /s /q C:\\", cwd=tmp_path))
    assert blocked.blocked is True and blocked.exit_code == -1


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe specific")
def test_run_safe_bash_strips_cmd_c_prefix_on_windows(tmp_path):
    res = asyncio.run(run_safe_bash("cmd /c dir /b", cwd=tmp_path))
    assert res.blocked is False and res.exit_code == 0
    assert res.command == "dir /b"
