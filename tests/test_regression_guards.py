"""防回归单测：覆盖参数校验、持久化边界、诊断包降级、桥接审计与 CLI 参数闸门。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

import counter


def _read_action_records(log_dir: Path) -> list[dict]:
    records: list[dict] = []
    for path in sorted(log_dir.glob("actions-*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                records.append(json.loads(line))
    return records


def test_valid_increment_and_count_reject_booleans_and_invalid_types():
    """bool 是 int 子类，校验函数必须显式拒绝 True/False 及非正整数增量。"""
    for bad_inc in (True, False, 0, -3, "3", 3.0, None, []):
        assert counter._valid_increment(bad_inc) is None
    assert counter._valid_increment(1) == 1
    assert counter._valid_increment(12) == 12

    for bad_cnt in (True, False, "5", 1.5, None, {}):
        assert counter._valid_count(bad_cnt) == 0
    assert counter._valid_count(0) == 0
    assert counter._valid_count(42) == 42
    assert counter._valid_count(-7) == -7


def test_boolean_and_corrupted_config_fallback_in_gui_and_reject_in_headless(
    tmp_path, monkeypatch, capsys
):
    """磁盘配置写入布尔值或损坏 JSON 时，GUI 安全回退默认值，无头模式按未配置退 3。"""
    config_file = tmp_path / counter.CONFIG_FILE_NAME
    config_file.write_text(json.dumps({"count": True, "increment": True}), encoding="utf-8")

    api = counter.CounterApi(runtime=counter.Runtime(tmp_path))
    assert api.get_state()["data"]["count"] == 0
    assert api.get_state()["data"]["increment"] == counter.CLICK_INCREMENT

    # 无头模式遇到布尔值 increment 必须按无效配置退出码 3，且不落无头日志
    monkeypatch.setattr(counter.single_instance, "acquire", lambda _app_id: True)
    monkeypatch.setenv(counter.TOOL_DATA_DIR_ENV, str(tmp_path))
    with pytest.raises(SystemExit) as excinfo:
        counter.run_headless(counter.Runtime(tmp_path))
    assert excinfo.value.code == counter.EXIT_NOT_CONFIGURED
    assert not (tmp_path / counter.HEADLESS_RUN_LOG_NAME).exists()
    assert "无效" in capsys.readouterr().err

    # 损坏 JSON 时 GUI 初始化仍能回退默认值不崩溃
    config_file.write_text("{not-valid-json", encoding="utf-8")
    broken_api = counter.CounterApi(runtime=counter.Runtime(tmp_path))
    assert broken_api.get_state()["data"]["count"] == 0
    assert broken_api.get_state()["data"]["increment"] == counter.CLICK_INCREMENT


def test_ephemeral_persist_false_keeps_state_in_memory_without_disk_writes(tmp_path):
    """persist=False 时仅在内存维护状态，click/reset/reset_defaults 均不写配置文件或锁文件。"""
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(count=5, runtime=runtime, persist=False)

    assert api.get_state()["data"]["count"] == 5
    assert api.click()["data"]["count"] == 5 + counter.CLICK_INCREMENT
    assert api.reset()["data"]["count"] == 0
    assert api.reset_defaults()["data"] == {
        "count": 0,
        "increment": counter.CLICK_INCREMENT,
        "version": counter.__version__,
    }
    assert not (tmp_path / counter.CONFIG_FILE_NAME).exists()
    assert not (tmp_path / counter.HEADLESS_READY_NAME).exists()
    assert not (tmp_path / ".counter.lock").exists()


def test_reset_preserves_externally_updated_increment_inside_lock(tmp_path):
    """外部更新自定义增量后，reset() 在锁内重读增量并清零计数，同时同步 headless.json。"""
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(runtime=runtime)
    counter._config_store(tmp_path).save({"count": 20, "increment": 9})

    reply = api.reset()
    assert reply["busy"] is False
    assert reply["data"]["count"] == 0
    assert reply["data"]["increment"] == 9
    assert json.loads((tmp_path / counter.CONFIG_FILE_NAME).read_text(encoding="utf-8")) == {
        "count": 0,
        "increment": 9,
    }
    ready = json.loads((tmp_path / counter.HEADLESS_READY_NAME).read_text(encoding="utf-8"))
    assert ready == {"ready": True, "count": 0, "increment": 9}


def test_unique_zip_path_and_export_fallback_collision_and_direct_failure(tmp_path, monkeypatch):
    """重名诊断包按 -2/-3 顺延；桌面失败降级至 diag/ 时保留已有同名文件；diag/ 自身失败直接抛错。"""
    assert counter._unique_zip_path(tmp_path, "diag") == tmp_path / "diag.zip"
    (tmp_path / "diag.zip").write_bytes(b"v1")
    assert counter._unique_zip_path(tmp_path, "diag") == tmp_path / "diag-2.zip"
    (tmp_path / "diag-2.zip").write_bytes(b"v2")
    assert counter._unique_zip_path(tmp_path, "diag") == tmp_path / "diag-3.zip"

    fake_desktop = tmp_path / "desktop"
    fake_desktop.mkdir()
    data_dir = tmp_path / "data"
    diag_dir = data_dir / "diag"
    diag_dir.mkdir(parents=True)
    fixed_desktop_zip = fake_desktop / "counter-diag-fixed.zip"
    existing_fallback = diag_dir / "counter-diag-fixed.zip"
    existing_fallback.write_bytes(b"keep-existing")

    real_export = counter.export_diagnostic_zip
    monkeypatch.setattr(counter, "default_diagnostic_zip_path", lambda *a, **k: fixed_desktop_zip)

    def _fail_desktop(output_path, **kwargs):
        if Path(output_path).parent == fake_desktop:
            raise OSError("desktop readonly")
        return real_export(output_path, **kwargs)

    monkeypatch.setattr(counter, "export_diagnostic_zip", _fail_desktop)
    runtime = counter.Runtime(data_dir)
    result = runtime.export()
    exported = Path(result["zip_path"])
    assert exported == diag_dir / "counter-diag-fixed-2.zip"
    assert exported.is_file()
    assert existing_fallback.read_bytes() == b"keep-existing"

    # 若目标本身就在 data/diag/ 下且写盘失败，不得二次降级，必须原样抛出 OSError
    monkeypatch.setattr(counter, "default_diagnostic_zip_path", lambda *a, **k: diag_dir / "in-diag.zip")
    monkeypatch.setattr(
        counter,
        "export_diagnostic_zip",
        lambda *a, **k: (_ for _ in ()).throw(OSError("diag unwritable")),
    )
    with pytest.raises(OSError, match="diag unwritable"):
        runtime.export()


def test_safe_serializer_audit_records_and_actionlog_failure_resilience(tmp_path, monkeypatch):
    """_SafeSerializer 准确记录 busy / 业务 ok=False / 带 detail 异常 / 缺省动作名，且审计失败不中断主调用。"""
    runtime = counter.Runtime(tmp_path)
    serial = counter._SafeSerializer(runtime)

    # 1. 重入持锁时记录 status="busy" 且 duration_ms=0
    inner_busy = {}

    def _outer():
        inner_busy.update(serial.run(lambda: {"ok": True}, action="重入导出", target="btn"))
        return {"ok": True}

    assert serial.run(_outer, action="外层持有")["data"] == {"ok": True}
    assert inner_busy["busy"] is True

    # 2. 不抛异常但返回 ok=False 时记 status="error" 与 error 详情
    biz_reply = serial.run(lambda: {"ok": False, "error": "计数超限"}, action="业务校验")
    assert biz_reply["data"] == {"ok": False, "error": "计数超限"}

    # 3. 抛异常并附带自定义 detail 时保留 error_type 与 detail
    def _raise_val():
        raise ValueError("bad payload")

    exc_reply = serial.run(_raise_val, action="解析输入", detail={"step": "parse"})
    assert exc_reply["data"]["ok"] is False

    # 4. action 为空时从可调用对象推导名称，无 __name__ 时回退 "bridge_call"
    class _CallableObj:
        def __call__(self):
            return {"ok": True}

    def named_operation():
        return {"ok": True}

    assert serial.run(named_operation)["data"] == {"ok": True}
    assert serial.run(_CallableObj())["data"] == {"ok": True}

    records = _read_action_records(runtime.logs)
    assert any(
        r["action"] == "重入导出" and r["status"] == "busy" and r["duration_ms"] == 0
        for r in records
    )
    assert any(
        r["action"] == "业务校验"
        and r["status"] == "error"
        and r["detail"] == {"error": "计数超限"}
        for r in records
    )
    assert any(
        r["action"] == "解析输入"
        and r["status"] == "error"
        and r["detail"] == {"error_type": "ValueError", "detail": {"step": "parse"}}
        for r in records
    )
    assert any(r["action"] == "named_operation" and r["status"] == "ok" for r in records)
    assert any(r["action"] == "bridge_call" and r["status"] == "ok" for r in records)

    # 5. actionlog 写盘异常时必须静默吞掉，不影响桥接返回值
    monkeypatch.setattr(
        runtime.actionlog,
        "record",
        lambda *a, **k: (_ for _ in ()).throw(OSError("audit disk full")),
    )
    assert serial.run(lambda: {"value": 42}, action="容错调用")["data"] == {"value": 42}


def test_get_log_failure_returns_safe_error_even_while_serializer_locked(tmp_path, monkeypatch):
    """get_log() 读日志失败时返回安全中文错并脱敏路径，且不受 Serializer 锁阻塞。"""
    runtime = counter.Runtime(tmp_path)
    api = counter.CounterApi(runtime=runtime)

    def _deny(_since):
        raise PermissionError(r"C:\Users\SecretUser\logs\today.log")

    monkeypatch.setattr(runtime.runlog, "since", _deny)

    def _call_inside_lock():
        return api.get_log(0)

    reply = api._serial.run(_call_inside_lock, action="持锁读日志")["data"]
    assert reply["ok"] is False
    assert "读取运行日志失败" in reply["error"]
    assert "没有写入权限" in reply["error"]
    assert "SecretUser" not in reply["error"]


@pytest.mark.parametrize(
    ("argv", "expected_hint"),
    [
        (["--json"], "子命令"),
        (["status", "--data-dir", "   ", "--json"], "--data-dir"),
        (["diag", "--out", "   ", "--json"], "--out"),
    ],
)
def test_cli_blank_arguments_and_missing_subcommand_return_exit_2_json(
    tmp_path, capsys, argv, expected_hint
):
    """缺少子命令或 --data-dir / --out 为纯空白时，CLI 返回退出码 2 且输出单条 JSON 错误。"""
    full_argv = list(argv)
    if full_argv[0] == "diag":
        full_argv[1:1] = ["--data-dir", str(tmp_path)]
    code = counter.run_cli(full_argv)
    assert code == 2
    captured = capsys.readouterr()
    assert captured.err == ""
    payload = json.loads(captured.out)
    assert payload["ok"] is False
    assert expected_hint in payload["error"]


def test_cli_blank_data_dir_plain_mode_writes_stderr_only(capsys):
    """非 --json 模式下参数错误只写 stderr、stdout 保持空。"""
    assert counter.run_cli(["status", "--data-dir", "   "]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "--data-dir" in captured.err


def test_notify_error_suppresses_native_dialog_during_app_smoke(monkeypatch, capsys):
    """Windows 下 APP_SMOKE=1 无人值守冒烟不得弹原生提示框，但仍输出 stderr。"""
    native_calls: list[str] = []
    monkeypatch.setattr(counter.sys, "platform", "win32")
    monkeypatch.setattr(counter, "_native_error", native_calls.append)
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    monkeypatch.setenv("APP_SMOKE", "1")

    counter._notify_error(counter.CRASH_MESSAGE, gui=True)

    assert native_calls == []
    assert "diag" in capsys.readouterr().err


def test_module_getattr_frozen_page_dir_and_explicit_runtime_override(tmp_path, monkeypatch):
    """验证惰性 __version__、冻结态 page_dir() 与显式 Runtime 目录压过环境变量。"""
    assert counter.__version__ == counter.app_version()
    with pytest.raises(AttributeError):
        getattr(counter, "definitely_missing_attr")

    fake_bundle = tmp_path / "meipass"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(fake_bundle), raising=False)
    assert counter.page_dir() == fake_bundle / "pages"

    env_dir = tmp_path / "from-env"
    explicit_dir = tmp_path / "explicit"
    monkeypatch.setenv(counter.TOOL_DATA_DIR_ENV, str(env_dir))
    runtime = counter.Runtime(explicit_dir)
    assert runtime.data == explicit_dir
    assert runtime.logs == explicit_dir / "logs"
    assert not env_dir.exists()


def test_runtime_failure_classifies_file_busy_and_chained_permission_errors(tmp_path):
    """Runtime.failure 识别 FileBusyError、__cause__/__context__ 链式 PermissionError，且不泄露路径与类名。"""
    from mskit.files import FileBusyError

    runtime = counter.Runtime(tmp_path)
    secret_path = tmp_path / "secret-folder" / "config.json"

    # 1. 直接 FileBusyError
    busy_reply = runtime.failure("保存配置", FileBusyError(secret_path))
    assert busy_reply["ok"] is False
    assert busy_reply["error"].startswith("保存配置失败：")
    assert "没有写入权限或文件被占用" in busy_reply["error"]
    assert "secret-folder" not in busy_reply["error"]
    assert "FileBusyError" not in busy_reply["error"]

    # 2. 显式 __cause__ 链式 PermissionError
    try:
        try:
            raise PermissionError(str(secret_path))
        except PermissionError as inner:
            raise RuntimeError("outer-cause") from inner
    except RuntimeError as chained_cause:
        cause_reply = runtime.failure("写入状态", chained_cause)
    assert "没有写入权限或文件被占用" in cause_reply["error"]
    assert "secret-folder" not in cause_reply["error"]
    assert "PermissionError" not in cause_reply["error"]
    assert "RuntimeError" not in cause_reply["error"]

    # 3. 隐式 __context__ 链式 PermissionError
    try:
        try:
            raise PermissionError(str(secret_path))
        except PermissionError:
            raise OSError("outer-context")
    except OSError as chained_context:
        context_reply = runtime.failure("读取状态", chained_context)
    assert "没有写入权限或文件被占用" in context_reply["error"]
    assert "secret-folder" not in context_reply["error"]
    assert "PermissionError" not in context_reply["error"]

    # 4. 多层链式 FileBusyError
    try:
        try:
            raise FileBusyError(secret_path)
        except FileBusyError as busy:
            raise ValueError("mid") from busy
    except ValueError as nested_busy:
        nested_reply = runtime.failure("更新状态", nested_busy)
    assert "没有写入权限或文件被占用" in nested_reply["error"]

    # 5. 非权限异常仍归类为运行环境异常，且循环引用异常链不死循环
    e1 = ValueError("plain-error")
    e2 = OSError("cycle-error")
    e1.__cause__ = e2
    e2.__cause__ = e1
    plain_reply = runtime.failure("校验状态", e1)
    assert "运行环境异常" in plain_reply["error"]
    assert "没有写入权限" not in plain_reply["error"]
