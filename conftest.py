# 空 conftest：把仓根挂进 sys.path，tests/ 里才 import 得到 counter.py。


import sys
import threading
import pytest


@pytest.fixture(autouse=True)
def isolated_runtime(tmp_path, monkeypatch):
    monkeypatch.setenv("MSLAUNCHPAD_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "home"))
    monkeypatch.setattr("pathlib.Path.home", lambda: tmp_path / "home")
    old_sys, old_thread = sys.excepthook, threading.excepthook
    yield
    sys.excepthook, threading.excepthook = old_sys, old_thread
