"""四项基础标配：真实落盘、真实 zip、故障信封与无窗口 CLI。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import tomllib
import zipfile
from datetime import date, timedelta

import pytest
from msui import testing as gate

import counter

ROOT = Path(__file__).resolve().parents[1]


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


@pytest.mark.parametrize("method", ["export_log", "click", "get_state", "reset"])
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
                            capture_output=True, text=True, check=True)
    reply = json.loads(result.stdout)
    assert result.stderr == "" and reply["ok"] is True and reply["command"] == "diag"
    assert reply["data"]["zip_path"] == str(output)
    assert not ignored.exists()
    with zipfile.ZipFile(output) as archive:
        summary = json.loads(archive.read("summary.json"))
        assert summary["env"]["app_version"] == counter.__version__
        assert summary["env"]["mskit_version"] == "0.1.0"
        assert summary["env"]["msui_version"] == counter.MSUI_PINNED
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
    assert '"pyproject.toml"' in (ROOT / "Tool_Counter.spec").read_text()


def test_visible_version_and_log_ui():
    html = (ROOT / "pages/index.html").read_text()
    assert 'class="app-version"' in html
    assert 'textContent = "v" + state.version' in html
    assert 'data-msui-export-log' in html and 'data-runlog="get_log"' in html
    assert '<script src="runlog.js"></script>' in html
    version = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]
    assert counter.CounterApi().get_state()["data"]["version"] == version
    assert not gate.a11y_problems(ROOT / "pages")
