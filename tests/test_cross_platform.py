"""Windows-specific code paths, exercised on whatever platform the tests run on.

These can't prove the Windows build works — only a Windows machine can — but they pin
the places where the POSIX assumption would silently do the wrong thing.
"""
import sys
from pathlib import Path

import pytest

from vex_notebook_stt import llm_runtime
from vex_notebook_stt.api import _parent_is_alive


def test_parent_liveness_does_not_use_os_kill_on_windows(monkeypatch):
    """os.kill on Windows ignores the signal and calls TerminateProcess — using it as a
    liveness probe would kill the very app the engine is supposed to be watching."""
    monkeypatch.setattr(sys, "platform", "win32")

    called = []
    monkeypatch.setattr("os.kill", lambda *a: called.append(a))

    fake_kernel32 = type("K", (), {
        "OpenProcess": staticmethod(lambda *a: 0),  # process not found
        "GetExitCodeProcess": staticmethod(lambda *a: 0),
        "CloseHandle": staticmethod(lambda *a: None),
    })()
    fake_windll = type("W", (), {"kernel32": fake_kernel32})()
    monkeypatch.setattr("ctypes.windll", fake_windll, raising=False)

    assert _parent_is_alive(1234) is False
    assert called == [], "os.kill must never be used to probe liveness on Windows"


def test_parent_liveness_uses_os_kill_elsewhere():
    import os

    assert _parent_is_alive(os.getpid()) is True
    assert _parent_is_alive(2_000_000) is False


def test_lm_studio_is_looked_for_in_windows_locations():
    candidates = [str(p) for p in llm_runtime._LMS_CANDIDATES]
    assert any(c.endswith("lms.exe") for c in candidates)
    assert any(c.endswith("lms") for c in candidates)


def test_enrollment_temp_names_are_filesystem_safe(tmp_path, monkeypatch):
    """':' '\\' and '?' are illegal in Windows filenames; a teammate's name shouldn't
    be able to break enrolment."""
    from vex_notebook_stt.speaker import enrollment

    captured = {}

    class _Recorder:
        def __init__(self, path, device=None):
            captured["path"] = Path(path)

        def start(self):
            pass

        def stop(self):
            return 0.0

    # enrollment.py imports Recorder at module level, so patch the bound name.
    monkeypatch.setattr(enrollment, "Recorder", _Recorder)
    monkeypatch.setattr(enrollment, "enroll_from_file", lambda *a, **k: 1)
    monkeypatch.setattr("time.sleep", lambda _s: None)

    enrollment.enroll_from_microphone(None, 'A/B:C?D\\E', duration=0, progress=lambda _m: None)

    name = captured["path"].name
    assert not any(ch in name for ch in ':/\\?*"<>|')


def test_no_module_hardcodes_posix_temp_paths():
    root = Path(__file__).resolve().parent.parent / "vex_notebook_stt"
    offenders = [
        path.relative_to(root)
        for path in root.rglob("*.py")
        if '"/tmp' in path.read_text() or "'/tmp" in path.read_text()
    ]
    assert offenders == [], f"use tempfile instead of a hardcoded /tmp: {offenders}"


def test_paths_are_built_with_pathlib_not_string_concatenation():
    """platformdirs + pathlib keep Windows separators correct."""
    from vex_notebook_stt.config import default_cache_dir, default_data_dir

    assert isinstance(default_data_dir(), Path)
    assert isinstance(default_cache_dir(), Path)
