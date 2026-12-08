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
