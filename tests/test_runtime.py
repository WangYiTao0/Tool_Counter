"""四项基础标配：真实落盘、真实 zip、故障信封与无窗口 CLI。"""
import importlib.metadata
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import tomllib
from types import SimpleNamespace
import zipfile
from datetime import date, timedelta

import pytest
from msui import testing as gate

import counter

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("automation", ["PYTEST_CURRENT_TEST", "CI", None])
def test_native_dialog_is_only_available_outside_automation(monkeypatch, automation):
    import ctypes

    calls = []
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    monkeypatch.delenv("CI", raising=False)
    if automation:
        monkeypatch.setenv(automation, "1")
    user32 = SimpleNamespace(MessageBoxW=lambda *args: calls.append(args))
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32), raising=False)

    counter._native_error(counter.CRASH_MESSAGE)

    assert len(calls) == (0 if automation else 1)


def logs(runtime):
    return "\n".join(p.read_text(encoding="utf-8") for p in runtime.logs.glob("*.log"))


def test_daily_log_and_retention(tmp_path):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    old = log_dir / f"{date.today() - timedelta(days=31)}.log"
    old.write_text("expired")
    recent = log_dir / f"{date.today() - timedelta(days=29)}.log"
    recent.write_text("keep")
    runtime = counter.Runtime(tmp_path)
    hooks = runtime.start("测试")
    try:
        api = counter.CounterApi(runtime=runtime)
        api.click()
        api.reset()
        text = logs(runtime)
        assert "已启动" in text and "计数增加" in text and "计数已清零" in text
        assert (log_dir / f"{date.today()}.log").exists()
        assert not old.exists() and recent.exists()
        assert "计数已清零" in json.dumps(api.get_log(), ensure_ascii=False)
    finally:
        hooks.uninstall()


def test_export_redacts_logs_and_summary(tmp_path):
    runtime = counter.Runtime(tmp_path)
    secret = "EMPLOYEE-TEST-009"
    runtime.runlog.info(r"模拟读取 C:\Users\Demo.Employee\Desktop\secret.xlsx " + secret)
    result = runtime.export(extra_secrets=[secret, counter.__version__])
    with zipfile.ZipFile(result["zip_path"]) as archive:
        contents = "\n".join(archive.read(name).decode() for name in archive.namelist())
        assert "Demo.Employee" not in contents and secret not in contents
        assert "<USER_HOME>" in contents and "<REDACTED>" in contents
        summary = json.loads(archive.read("summary.json"))
        assert summary["env"]["app_version"] == "<REDACTED>"
        assert summary["redacted"] is True and summary["read_errors"] == []


def test_bridge_export_and_busy(tmp_path):
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(runtime=runtime)
    api.click()
    result = api.export_log()
    assert result["busy"] is False and result["data"]["ok"] is True
    assert Path(result["data"]["zip_path"]).is_file()
    assert "诊断日志已导出" in logs(runtime)
    # 持锁期间导出必须立即返回忙碌，日志轮询仍可使用。
    busy = api._serial.run(api.export_log)["data"]
    assert busy["busy"] is True
    assert isinstance(api.get_log(), dict)


@pytest.mark.parametrize("method", ["export_log", "click", "get_state", "reset", "reset_defaults"])
def test_bridge_failure_is_safe_and_persisted(tmp_path, monkeypatch, method):
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(runtime=runtime)

    def fail(*args, **kwargs):
        raise PermissionError(r"C:\Users\Demo.Employee\private")

    monkeypatch.setattr(runtime if method == "export_log" else api,
                        "export" if method == "export_log" else "_state", fail)
    result = getattr(api, method)()
    assert result["busy"] is False and result["data"]["ok"] is False
    assert "请" in result["data"]["error"]
    assert "Demo.Employee" not in json.dumps(result)
    assert "PermissionError" in logs(runtime) and "Demo.Employee" in logs(runtime)
    assert api._serial.run(lambda: "released")["data"] == "released"


def test_diag_cli_real_zip_and_no_webview(tmp_path):
    target, ignored = tmp_path / "chosen", tmp_path / "ignored"
    env = {**os.environ, "MSLAUNCHPAD_DATA_DIR": str(ignored)}
    output = tmp_path / "诊断 包.zip"
    code = (
        "import sys, counter; "
        f"rc = counter.run_cli(['diag', '--data-dir', {str(target)!r}, '--out', {str(output)!r}, '--json']); "
        "assert 'webview' not in sys.modules; raise SystemExit(rc)"
    )
    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                            capture_output=True, encoding="utf-8", check=True)
    reply = json.loads(result.stdout)
    assert result.stderr == "" and reply["ok"] is True and reply["command"] == "diag"
    assert reply["data"]["zip_path"] == str(output)
    assert not ignored.exists()
    with zipfile.ZipFile(output) as archive:
        summary = json.loads(archive.read("summary.json"))
        mskit_version = importlib.metadata.version("mskit")
        msui_version = importlib.metadata.version("msui")
        assert summary["env"]["app_version"] == counter.__version__
        assert mskit_version and summary["env"]["mskit_version"] == mskit_version
        assert msui_version and summary["env"]["msui_version"] == msui_version
        assert len(summary["log_files"]) == 1


def test_diag_cli_failure_logs_and_returns_json(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.touch()
    assert counter.run_cli(["diag", "--data-dir", str(tmp_path), "--out", str(blocker / "bad.zip"), "--json"]) == 1
    reply = json.loads(capsys.readouterr().out)
    assert reply["ok"] is False and str(tmp_path) not in reply["error"]
    assert "诊断包导出失败" in logs(counter.Runtime(tmp_path))


def test_exception_hooks_cover_main_and_background_threads(tmp_path):
    runtime = counter.Runtime(tmp_path)
    hooks = runtime.start("测试")
    try:
        sys.excepthook(ValueError, ValueError("main-probe"), None)
        def fail():
            raise RuntimeError("thread-probe")
        worker = threading.Thread(target=fail, name="counter-probe")
        worker.start()
        worker.join()
        text = logs(runtime)
        assert "main-probe" in text and "thread-probe" in text
        assert "counter-probe" in text and "请重新尝试" in text
    finally:
        hooks.uninstall()


def test_frozen_version_reads_bundled_source(tmp_path, monkeypatch):
    (tmp_path / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n')
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert counter.app_version() == "9.8.7"
    assert '"pyproject.toml"' in (ROOT / "Tool_Counter.spec").read_text(encoding="utf-8")


def test_visible_version_and_log_ui():
    html = (ROOT / "pages/index.html").read_text(encoding="utf-8")
    assert 'class="app-version"' in html
    assert 'textContent = "v" + state.version' in html
    assert 'data-msui-export-log' in html and 'data-runlog="get_log"' in html
    assert '<script src="runlog.js"></script>' in html
    version = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]
    assert counter.CounterApi().get_state()["data"]["version"] == version
    assert not gate.a11y_problems(ROOT / "pages")


@pytest.mark.parametrize("boundary", ["copy_assets", "run"])
def test_startup_failure_is_visible(tmp_path, monkeypatch, capsys, boundary):
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    monkeypatch.setattr(counter, "copy_assets", lambda path: path)
    def fail(*args, **kwargs):
        raise PermissionError(r"C:\Users\Alice\secret.xlsx")
    monkeypatch.setattr(counter, boundary, fail)
    with pytest.raises(SystemExit) as error:
        counter.main()
    assert error.value.code == 1
    text = capsys.readouterr().err
    assert "启动" in text and "diag" in text
    assert "PermissionError" not in text and "Alice" not in text


def test_export_failure_ui_is_safe_but_diagnostics_keep_details(tmp_path, monkeypatch):
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(runtime=runtime)
    def fail(*args, **kwargs):
        raise PermissionError(r"C:\Users\Alice\secret.xlsx")
    with monkeypatch.context() as patch:
        patch.setattr(runtime, "export", fail)
        api.export_log()
    text = json.dumps(api.get_log(), ensure_ascii=False)
    assert "导出诊断日志失败" in text and "权限" in text
    assert all(word not in text for word in ("Traceback", "PermissionError", "Alice", "secret.xlsx"))
    assert "PermissionError" in logs(runtime)
    with zipfile.ZipFile(runtime.export()["zip_path"]) as archive:
        diagnostic = "\n".join(archive.read(name).decode() for name in archive.namelist())
    assert "PermissionError" in diagnostic and "Alice" not in diagnostic


@pytest.mark.parametrize("mode", ["界面", "命令行", "定时任务"])
def test_crash_hook_has_independent_safe_notification(tmp_path, monkeypatch, capsys, mode):
    native = []
    monkeypatch.setattr(counter.sys, "platform", "win32")
    monkeypatch.setattr(counter, "_native_error", native.append)
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    runtime = counter.Runtime(tmp_path)
    hooks = runtime.start(mode)
    try:
        # 没有创建主窗口；主窗口销毁后也不需要引用窗口才能通知。
        sys.excepthook(PermissionError, PermissionError(r"C:\Users\Alice\secret.xlsx"), None)
    finally:
        hooks.uninstall()
    text = capsys.readouterr().err
    assert "diag" in text and "异常" in text
    assert bool(native) == (mode == "界面")
    ui = json.dumps(counter.CounterApi(runtime=runtime).get_log(), ensure_ascii=False)
    assert all(word not in ui + text for word in ("Traceback", "PermissionError", "Alice"))
    assert "PermissionError" in logs(runtime)


@pytest.mark.parametrize("scheduled", [False, True])
def test_startup_native_fallback_and_scheduled_suppression(tmp_path, monkeypatch, capsys, scheduled):
    native = []
    monkeypatch.setattr(counter.sys, "platform", "win32")
    monkeypatch.setattr(counter, "_native_error", native.append)
    monkeypatch.setenv(counter.HEADLESS_SIGNAL_ENV, "1" if scheduled else "0")
    def fail(*args, **kwargs):
        raise RuntimeError("private detail")
    monkeypatch.setattr(counter.Runtime, "start", fail)
    with pytest.raises(SystemExit) as error:
        counter.main()
    assert error.value.code == 1
    assert "diag" in capsys.readouterr().err
    assert bool(native) == (not scheduled)


def test_native_notification_failure_keeps_stderr(monkeypatch, capsys):
    monkeypatch.setattr(counter.sys, "platform", "win32")
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    def fail(message):
        raise OSError("native unavailable")
    monkeypatch.setattr(counter, "_native_error", fail)
    counter._notify_error(counter.CRASH_MESSAGE, gui=True)
    assert "diag" in capsys.readouterr().err


def test_windowed_failure_without_standard_streams(monkeypatch):
    native = []
    monkeypatch.setattr(counter.sys, "platform", "win32")
    monkeypatch.setattr(counter.sys, "stderr", None)
    monkeypatch.setattr(counter.sys, "__stderr__", None)
    monkeypatch.setattr(counter.sys, "stdout", None)
    monkeypatch.setattr(counter, "_native_error", native.append)
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    counter._notify_error(counter.CRASH_MESSAGE, gui=True)
    assert native == [counter.CRASH_MESSAGE]


@pytest.mark.parametrize("scheduled", ["0", "1"])
@pytest.mark.parametrize("fault", ["permission", "missing", "malformed"])
def test_version_file_failure_at_script_entry_is_safe(tmp_path, scheduled, fault):
    """在导入之前注入故障，真实入口必须提示中文并将技术详情落盘。"""
    code = r'''
import io
import pathlib
import runpy
import sys

original_open = pathlib.Path.open
fault = sys.argv.pop()
def broken_open(path, *args, **kwargs):
    if path.name == "pyproject.toml":
        if fault == "permission":
            raise PermissionError("/private/SecretEmployee/pyproject.toml")
        if fault == "missing":
            raise FileNotFoundError("/private/SecretEmployee/pyproject.toml")
        return io.BytesIO(b"[project\n/private/SecretEmployee")
    return original_open(path, *args, **kwargs)
pathlib.Path.open = broken_open
import counter  # 导入本身不得触发版本文件读取。
sys.argv = ["counter.py"]
runpy.run_path("counter.py", run_name="__main__")
'''
    target = tmp_path / "runtime"
    env = {**os.environ, "MSLAUNCHPAD_SCHEDULED": scheduled,
           "MSLAUNCHPAD_DATA_DIR": str(target), "APP_SMOKE": "1",
           "PYTHONIOENCODING": "ascii"}
    result = subprocess.run([sys.executable, "-c", code, fault], cwd=ROOT, env=env,
                            capture_output=True, encoding="utf-8", timeout=15)
    assert result.returncode == 1
    visible = result.stdout + result.stderr
    assert "程序启动或运行遇到异常" in visible and "diag" in visible
    assert all(word not in visible for word in
               ("Traceback", "PermissionError", "FileNotFoundError", "TOMLDecodeError",
                "SecretEmployee", str(ROOT)))
    technical = "\n".join(p.read_text(encoding="utf-8") for p in (target / "logs").glob("*.log"))
    exception = {"permission": "PermissionError", "missing": "FileNotFoundError",
                 "malformed": "TOMLDecodeError"}[fault]
    assert exception in technical and "Traceback" in technical
    if fault != "malformed":
        assert "/private/SecretEmployee/pyproject.toml" in technical
    assert not (target / counter.HEADLESS_RUN_LOG_NAME).exists()


def test_export_defaults_to_mocked_desktop_and_fallback_when_unwritable(tmp_path, monkeypatch):
    fake_desktop = tmp_path / "mock-desktop"
    fake_desktop.mkdir()
    monkeypatch.setattr("mskit.diag.desktop_dir", lambda: fake_desktop)

    runtime = counter.Runtime(tmp_path / "data")
    result = runtime.export()
    exported = Path(result["zip_path"])
    assert exported.parent == fake_desktop
    assert exported.name.startswith("counter-diag-") and exported.suffix == ".zip"
    assert exported.is_file()

    # 桌面不可写时，未显式传 output 必须自动降级到 data/diag/
    real_export = counter.export_diagnostic_zip

    def fail_on_desktop(output_path=None, **kwargs):
        if output_path is not None and Path(output_path).parent == fake_desktop:
            raise OSError("desktop readonly")
        return real_export(output_path, **kwargs)

    monkeypatch.setattr(counter, "export_diagnostic_zip", fail_on_desktop)
    fallback_res = runtime.export()
    fallback_path = Path(fallback_res["zip_path"])
    assert fallback_path.parent == runtime.data / "diag"
    assert fallback_path.is_file()

    # 桌面不可用（返回 None）时同样降级到 data/diag/
    monkeypatch.setattr(counter, "export_diagnostic_zip", real_export)
    monkeypatch.setattr("mskit.diag.desktop_dir", lambda: None)
    none_res = runtime.export()
    assert Path(none_res["zip_path"]).parent == runtime.data / "diag"

    # 显式传 output 不可写时绝不静默降级
    blocker = tmp_path / "not-a-dir"
    blocker.touch()
    with pytest.raises(OSError):
        runtime.export(blocker / "explicit.zip")


def test_gui_export_uses_reveal_true_and_cli_keeps_reveal_false(tmp_path, monkeypatch):
    reveal_calls: list[bool] = []
    real_export = counter.export_diagnostic_zip

    def spy_export(output_path=None, **kwargs):
        reveal_calls.append(bool(kwargs.get("reveal", False)))
        return real_export(output_path, **{**kwargs, "reveal": False})

    monkeypatch.setattr(counter, "export_diagnostic_zip", spy_export)
    monkeypatch.setattr("mskit.diag.desktop_dir", lambda: None)

    runtime = counter.Runtime(tmp_path / "data")
    api = counter.CounterApi(runtime=runtime)
    gui_reply = api.export_log()
    assert gui_reply["busy"] is False and gui_reply["data"]["ok"] is True
    assert reveal_calls[-1] is True

    out_zip = tmp_path / "cli-diag.zip"
    rc = counter.run_cli(["diag", "--data-dir", str(tmp_path / "data"), "--out", str(out_zip), "--json"])
    assert rc == 0
    assert reveal_calls[-1] is False


def test_action_log_bridge_frontend_and_zip_contents(tmp_path, monkeypatch):
    monkeypatch.setattr("mskit.diag.desktop_dir", lambda: None)
    runtime = counter.Runtime(tmp_path / "data")
    api = counter.CounterApi(runtime=runtime)

    secret = "EMP-998877"
    api.click()
    assert api.record_action("counter_add", target="add", detail={"note": f"user {secret}"}) == {"ok": True}
    assert api.record_frontend_error(f"ReferenceError at C:\\Users\\Demo.User\\app.js {secret}", target="window") == {"ok": True}
    assert api.record_action("   ") == {"ok": False}

    # 业务失败动作必须记为 status="error"
    def boom():
        raise PermissionError(f"C:\\Users\\Demo.User\\{secret}")

    with monkeypatch.context() as patch:
        patch.setattr(api, "_state", boom)
        fail_reply = api.get_state()
        assert fail_reply["data"]["ok"] is False

    # 持锁期间 record_action / record_frontend_error 不受 Serializer 阻塞
    def during_lock():
        assert api.record_action("during_lock", target="btn") == {"ok": True}
        assert api.record_frontend_error("locked-err", target="win") == {"ok": True}
        return {"ok": True}

    assert api._serial.run(during_lock, action="lock_test")["data"] == {"ok": True}

    # actionlog 内部异常时前端上报静默降级
    with monkeypatch.context() as patch:
        patch.setattr(runtime.actionlog, "record", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
        patch.setattr(runtime.actionlog, "record_frontend_error", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("disk full")))
        assert api.record_action("noop") == {"ok": False}
        assert api.record_frontend_error("err") == {"ok": False}

    exported = runtime.export(extra_secrets=[secret])
    with zipfile.ZipFile(exported["zip_path"]) as archive:
        names = set(archive.namelist())
        assert "summary.json" in names
        assert "timeline.txt" in names
        assert any(n.startswith("logs/") for n in names)
        action_files = [n for n in names if n.startswith("actions/")]
        assert action_files

        summary = json.loads(archive.read("summary.json").decode("utf-8"))
        assert summary["redacted"] is True
        assert summary["action_files"] == sorted(action_files)

        records = []
        for af in action_files:
            text = archive.read(af).decode("utf-8")
            assert secret not in text and "Demo.User" not in text
            for line in text.splitlines():
                if line.strip():
                    records.append(json.loads(line))
        assert any(r["action"] == "更新计数" and r["source"] == "bridge" and r["status"] == "ok" for r in records)
        assert any(r["action"] == "读取计数" and r["source"] == "bridge" and r["status"] == "error" for r in records)
        assert any(r["action"] == "counter_add" and r["source"] == "ui" for r in records)
        assert any(r["source"] == "frontend" and r["status"] == "error" for r in records)

        timeline = archive.read("timeline.txt").decode("utf-8")
        assert secret not in timeline and "Demo.User" not in timeline
        assert "更新计数" in timeline and "counter_add" in timeline
