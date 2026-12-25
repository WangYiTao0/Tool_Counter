"""从真实脚本入口检验 CLI 的输出、退出码、环境路由和跨进程状态。"""
import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from counter import CLICK_INCREMENT, HEADLESS_RUN_LOG_NAME, TOOL_ID, __version__

SCRIPT = Path(__file__).resolve().parents[1] / "counter.py"


@pytest.fixture
def cli(tmp_path, monkeypatch):
    monkeypatch.delenv("MSLAUNCHPAD_DATA_DIR", raising=False)
    monkeypatch.setenv("MSLAUNCHPAD_SCHEDULED", "1")
    monkeypatch.setenv("APP_SMOKE", "1")
    monkeypatch.setenv("PYTHONIOENCODING", "ascii")

    def invoke(*args, code=0):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), *args], cwd=tmp_path,
            capture_output=True, encoding="utf-8", timeout=15, check=False,
        )
        assert result.returncode == code, result
        if "--json" in args:
            assert ("diag" in result.stderr) if code == 1 else result.stderr == ""
            assert len(result.stdout.splitlines()) == 1
            reply = json.loads(result.stdout)
            if code:
                assert reply == {"ok": False, "error": reply["error"]}
                return reply["error"]
            assert reply == {"ok": True, "command": reply["command"], "data": reply["data"]}
            assert reply["command"] in args or reply["command"] == "help"
            return reply["data"]
        if code:
            assert result.stdout == ""
            return result.stderr
        assert result.stderr == ""
        return result.stdout

    return invoke


@pytest.mark.parametrize("command", [[], ["status"], ["click"], ["reset"], ["headless-run"], ["diag"]])
def test_help(cli, command):
    help_text = cli(*command, "--help")
    assert "--data-dir" in help_text and "--json" in help_text
    assert help_text.split("示例\n")[-1].count("python counter.py") == 2
    assert cli("--json", *command, "--help") == {"help": help_text}


def test_persistent_round_trip(cli, tmp_path, monkeypatch):
    target = tmp_path / "计数 目录"
    monkeypatch.setenv("MSLAUNCHPAD_DATA_DIR", str(tmp_path / "unused"))
    assert cli("--data-dir", target, "status", "--json") == {
        "version": __version__, "tool_id": TOOL_ID, "click_increment": CLICK_INCREMENT,
        "data_dir": str(target), "count": 0, "headless_log_lines": 0,
    }
    assert (target / "logs").is_dir()
    assert not (target / "counter.sqlite3").exists()
    assert cli("--json", "click", "--times", "3", "--data-dir", target) == {
        "count": 3 * CLICK_INCREMENT, "increment": CLICK_INCREMENT, "times": 3,
    }
    assert not (tmp_path / "unused").exists()
    monkeypatch.setenv("MSLAUNCHPAD_DATA_DIR", str(target))
    assert cli("click", "--json")["count"] == 4 * CLICK_INCREMENT
    assert cli("status", "--json")["count"] == 4 * CLICK_INCREMENT
    run = cli("headless-run", "--json")
    log = target / HEADLESS_RUN_LOG_NAME
    assert run == {"line": log.read_text(encoding="utf-8").rstrip("\n"), "log_path": str(log)}
    assert cli("status", "--json")["headless_log_lines"] == 1
    assert cli("reset", "--json") == {"count": 0, "increment": CLICK_INCREMENT}
    assert cli("status", "--json")["count"] == 0


def test_text_and_ephemeral_count(cli, tmp_path):
    assert f"count: {CLICK_INCREMENT}" in cli("click")
    assert "count: 0" in cli("status")
    assert "count: 0" in cli("reset")
    assert not (tmp_path / "counter.sqlite3").exists()
    assert (tmp_path / "home" / ".tool-counter" / "logs").is_dir()
    assert "增量" in cli("headless-run", "--data-dir", tmp_path)


@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_missing_directory(cli, flags):
    assert "数据目录" in cli("headless-run", *flags, code=3)


@pytest.mark.parametrize("value", ["0", "-2", "1.5", "abc"])
@pytest.mark.parametrize("flags", [[], ["--json"]])
def test_invalid_times(cli, value, flags):
    assert "正整数" in cli(*flags, "click", "--times", value, code=2)


def test_invalid_syntax_and_io_error(cli, tmp_path):
    assert "参数" in cli("status", "--unknown", "--json", code=2)
    blocker = tmp_path / "file"
    blocker.touch()
    assert "执行失败" in cli("click", "--data-dir", blocker, "--json", code=1)


def test_concurrent_clicks(cli, tmp_path):
    def click(_):
        return cli("click", "--data-dir", tmp_path, "--json")["count"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        counts = list(pool.map(click, range(8)))
    assert sorted(counts) == [n * CLICK_INCREMENT for n in range(1, 9)]


def test_status_and_headless_run_respect_persisted_custom_increment(cli, tmp_path):
    """CLI 的 status 与 headless-run 必须读取 config.json 中已保存的自定义步长，不硬编码默认步长。"""
    import counter

    target = tmp_path / "custom-step"
    counter._config_store(target).save({"count": 14, "increment": 7})

    status = cli("status", "--data-dir", target, "--json")
    assert status["count"] == 14
    assert status["click_increment"] == 7

    run = cli("headless-run", "--data-dir", target, "--json")
    assert "增量 7" in run["line"]
    assert "增量 7" in (target / HEADLESS_RUN_LOG_NAME).read_text(encoding="utf-8")


def test_cli_headless_run_rejects_invalid_persisted_increment(cli, tmp_path):
    """持久化步长非法时，CLI headless-run 与无头入口一致退出码 3（未配置）。"""
    import counter

    target = tmp_path / "invalid-step"
    counter._config_store(target).save({"count": 0, "increment": 0})

    err = cli("headless-run", "--data-dir", target, "--json", code=counter.EXIT_NOT_CONFIGURED)
    assert "无效" in err
    assert not (target / HEADLESS_RUN_LOG_NAME).exists()


@pytest.mark.parametrize(
    "argv",
    [
        ["status", "--", "--json"],
        ["status", "--data-dir", "--json"],
        ["diag", "--out", "--json"],
        ["click", "--times", "--json"],
    ],
)
def test_json_flag_is_not_triggered_by_option_values_or_positional_args(tmp_path, monkeypatch, argv):
    """`--json` 出现在选项值位置或 `--` 之后时，不得误判为 JSON 输出模式。"""
    monkeypatch.delenv("MSLAUNCHPAD_DATA_DIR", raising=False)
    monkeypatch.setenv("MSLAUNCHPAD_SCHEDULED", "1")
    monkeypatch.setenv("APP_SMOKE", "1")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), *argv],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 2
    assert result.stdout == "", f"不应输出 JSON 到 stdout：{result.stdout!r}"
    assert "参数有误" in result.stderr


def test_data_dir_named_double_dash_json_via_equals_stays_plain_text(tmp_path, monkeypatch):
    """通过 `--data-dir=--json` 传入名为 `--json` 的路径时，输出仍保持纯文本而非 JSON。"""
    monkeypatch.delenv("MSLAUNCHPAD_DATA_DIR", raising=False)
    monkeypatch.setenv("MSLAUNCHPAD_SCHEDULED", "1")
    monkeypatch.setenv("APP_SMOKE", "1")
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "status", "--data-dir=--json"],
        cwd=tmp_path,
        capture_output=True,
        encoding="utf-8",
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result
    assert result.stderr == ""
    assert not result.stdout.lstrip().startswith("{")
    assert "data_dir: --json" in result.stdout


def test_argparse_errors_are_translated_to_plain_chinese(cli):
    """未知参数与缺少取值等 argparse 报错须转为中文提示，不裸露英文语法句。"""
    unknown_err = cli("status", "--unknown-flag", "--json", code=2)
    assert "无法识别的参数" in unknown_err
    assert "unrecognized arguments" not in unknown_err

    missing_val_err = cli("--json", "click", "--times", code=2)
    assert "缺少取值" in missing_val_err
    assert "expected one argument" not in missing_val_err

    bad_cmd_err = cli("no-such-cmd", "--json", code=2)
    assert "不支持的选项" in bad_cmd_err
    assert "invalid choice" not in bad_cmd_err


def test_cli_headless_run_acquires_state_lock(tmp_path, monkeypatch):
    """CLI headless-run 在读取 config.json 与追加日志期间必须持有 _state_lock。"""
    import counter

    lock_targets: list[Path] = []
    real_lock = counter._state_lock

    @counter.contextmanager
    def _spy_lock(target: Path):
        lock_targets.append(target)
        with real_lock(target):
            yield

    monkeypatch.setattr(counter, "_state_lock", _spy_lock)
    rc = counter.run_cli(["headless-run", "--data-dir", str(tmp_path), "--json"])
    assert rc == 0
    assert lock_targets == [tmp_path]
    assert (tmp_path / HEADLESS_RUN_LOG_NAME).is_file()


@pytest.mark.skipif(
    sys.platform == "win32" or (hasattr(os := __import__("os"), "geteuid") and os.geteuid() == 0),
    reason="POSIX 非 root 环境才可通过 chmod 0o555 构造真实只读目录",
)
@pytest.mark.parametrize("command", ["click", "reset"])
def test_cli_readonly_dir_click_and_reset_report_permission_and_log_once(cli, tmp_path, command):
    """只读目录执行 CLI click/reset 须输出中文权限原因、保留执行失败前缀，且不重复记两条失败日志。"""
    ro_dir = tmp_path / "ro-secret-dir"
    (ro_dir / "logs").mkdir(parents=True)
    ro_dir.chmod(0o555)
    try:
        err = cli(command, "--data-dir", ro_dir, "--json", code=1)
    finally:
        ro_dir.chmod(0o755)

    assert err.startswith("执行失败：")
    assert "没有写入权限或文件被占用" in err
    assert "ro-secret-dir" not in err and str(ro_dir) not in err
    assert all(
        name not in err for name in ("PermissionError", "FileBusyError", "RuntimeError", "OSError")
    )

    log_text = "\n".join(p.read_text(encoding="utf-8") for p in sorted((ro_dir / "logs").glob("*.log")))
    assert "更新计数失败" not in log_text and "清零失败" not in log_text
    assert log_text.count("Traceback") == 1
    assert log_text.count("[失败]") == 2


@pytest.mark.parametrize("command", ["click", "reset"])
def test_cli_file_busy_error_reports_permission_and_single_runlog_error(
    tmp_path, monkeypatch, capsys, command
):
    """文件被占用时 CLI click/reset 保留执行失败前缀、中文权限原因，且 runlog 只记 1 条失败。"""
    import counter
    from mskit.files import FileBusyError

    created_runtimes: list[counter.Runtime] = []
    real_runtime = counter.Runtime

    def _capture_runtime(target=None):
        rt = real_runtime(target)
        created_runtimes.append(rt)
        return rt

    def _raise_busy(self, *args, **kwargs):
        raise FileBusyError(tmp_path / "secret-dir" / "config.json")

    monkeypatch.setattr(counter, "Runtime", _capture_runtime)
    monkeypatch.setattr(counter.CounterApi, "_save_persisted", _raise_busy)

    rc = counter.run_cli([command, "--data-dir", str(tmp_path), "--json"])
    assert rc == 1
    captured = capsys.readouterr()
    assert len(captured.out.splitlines()) == 1
    reply = json.loads(captured.out)
    assert reply == {"ok": False, "error": reply["error"]}
    err = reply["error"]
    assert err.startswith("执行失败：")
    assert "没有写入权限或文件被占用" in err
    assert "secret-dir" not in err and "config.json" not in err
    assert "FileBusyError" not in err and "RuntimeError" not in err
    assert "diag" in captured.err

    assert len(created_runtimes) == 1
    lines = created_runtimes[0].runlog.since(0)["lines"]
    error_lines = [entry for entry in lines if entry.get("level") == "error"]
    assert len(error_lines) == 1
    assert error_lines[0]["text"] == err


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("unrecognized arguments: --foo --bar", "存在无法识别的参数：--foo --bar"),
        ("argument --times: expected one argument", "参数 --times 缺少取值"),
        ("argument --pair: expected 2 arguments", "参数 --pair 取值数量不正确"),
        (
            "argument command: invalid choice: 'bad' (choose from 'status', 'click')",
            "不支持的选项 'bad'，可选值：'status', 'click'",
        ),
        ("the following arguments are required: --data-dir", "缺少必填参数：--data-dir"),
        ("argument --a: not allowed with argument --b", "参数 --a 不能与 --b 同时使用"),
        ("argument --json: ignored explicit argument 'true'", "参数 --json 不接受额外取值 'true'"),
        ("已存在的中文提示", "已存在的中文提示"),
        ("some unknown english parser error", "请检查命令和参数拼写"),
        ("", "请检查命令和参数拼写"),
    ],
)
def test_translate_argparse_error_covers_all_branches(raw, expected):
    """_translate_argparse_error 覆盖全部正则翻译分支、中文直通与英文兜底。"""
    import counter

    assert counter._translate_argparse_error(raw) == expected


def test_cli_json_explicit_value_is_translated_to_chinese(cli):
    """传入 --json=true 时，argparse 的 ignored explicit argument 报错应翻译为中文。"""
    err = cli("status", "--json=true", code=2)
    assert "不接受额外取值" in err
    assert "ignored explicit argument" not in err


def test_cli_reset_preserves_persisted_custom_increment(cli, tmp_path):
    """CLI reset 清零计数时必须保留 config.json 中已保存的自定义步长，不回退默认值。"""
    import counter

    target = tmp_path / "custom-reset"
    counter._config_store(target).save({"count": 21, "increment": 7})

    assert cli("reset", "--data-dir", target, "--json") == {"count": 0, "increment": 7}
    status = cli("status", "--data-dir", target, "--json")
    assert status["count"] == 0
    assert status["click_increment"] == 7
    assert json.loads((target / counter.CONFIG_FILE_NAME).read_text(encoding="utf-8")) == {
        "count": 0,
        "increment": 7,
    }
    assert json.loads((target / counter.HEADLESS_READY_NAME).read_text(encoding="utf-8")) == {
        "ready": True,
        "count": 0,
        "increment": 7,
    }
    assert cli("click", "--data-dir", target, "--json") == {"count": 7, "increment": 7, "times": 1}
