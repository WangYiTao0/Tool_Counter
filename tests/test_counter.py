"""业务闸门：计数状态住在 Python 侧，页面只经 js_api 桥读它。

这三条钉住的是范式而不是数字本身：
- 初始状态 0、增量来自 CLICK_INCREMENT 常量（按钮文字由页面从 increment
  推导，发新版只改常量的惯例保持）；
- 应答是 msui.bridge.Serializer 的信封 {"busy": False, "data": ...}——
  页面拿到 busy=True 时就地丢弃，不排队；
- 点一次涨一个 CLICK_INCREMENT，状态在 CounterApi 实例里，页面无状态；
- 启动报上的单实例 id 就是 miniprog.toml 的 id（连点图标只开一扇窗）。
"""
from __future__ import annotations

import tomllib
from pathlib import Path

import counter
from counter import CLICK_INCREMENT, CounterApi, __version__

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_initial_state_lives_in_python(tmp_path):
    api = CounterApi(runtime=counter.Runtime(tmp_path))
    assert api.get_state() == {
        "busy": False,
        "data": {"count": 0, "increment": CLICK_INCREMENT, "version": __version__},
    }


def test_click_adds_increment_python_side(tmp_path):
    api = CounterApi(runtime=counter.Runtime(tmp_path))
    api.click()
    reply = api.click()
    assert reply["busy"] is False
    assert reply["data"]["count"] == 2 * CLICK_INCREMENT
    # 状态确实在 Python 侧：新查询读到的是同一份计数，不靠页面回传
    assert api.get_state()["data"]["count"] == 2 * CLICK_INCREMENT


def test_version_bumped():
    import tomllib
    from pathlib import Path
    assert __version__ == tomllib.loads((Path(__file__).resolve().parents[1] / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


def test_startup_reports_the_id_from_miniprog_toml(monkeypatch, tmp_path):
    """启动报上的单实例 id **就是 miniprog.toml 那个 id**，一字不差。

    断言的不是「传了个非空值」：守卫按 id 建全局唯一的锁，随手另起一个名字
    照样能跑、什么都不报错，但两个仓一旦撞名就会互相顶掉窗口——点 B 弹出 A，
    而这只有用户看得见。所以这里比的是两份来源的字面值，写死一处就红。

    只跑到 `run()` 门口就截住：`copy_assets` 与 `run` 都换成探针，测试绝不
    落文件、绝不开窗。
    """
    meta = tomllib.loads((REPO_ROOT / "miniprog.toml").read_text(encoding="utf-8"))
    seen: dict = {}
    monkeypatch.setenv(counter.TOOL_DATA_DIR_ENV, str(tmp_path))
    monkeypatch.delenv(counter.HEADLESS_SIGNAL_ENV, raising=False)
    monkeypatch.delenv("APP_SMOKE", raising=False)
    monkeypatch.setattr(counter, "copy_assets", lambda page_dir: page_dir)
    monkeypatch.setattr(counter, "run", lambda url, **kwargs: seen.update(kwargs))

    counter.main()

    assert seen["single_instance"] == meta["id"]


def test_make_smoke_script_returns_callable(tmp_path):
    """冒烟脚本入口可正常按需加载并返回可调用对象。"""
    script = counter.make_smoke_script(CounterApi(runtime=counter.Runtime(tmp_path)), tmp_path)
    assert callable(script)


def test_build_uses_repo_root_paths_independent_of_cwd(monkeypatch, tmp_path):
    """build.py 基于脚本自身目录定位 spec/dist/build，不依赖调用时的当前目录。"""
    import build

    captured: dict = {}

    class _Done:
        returncode = 0

    def _fake_run(args, **kwargs):
        captured["args"] = args
        captured["cwd"] = kwargs.get("cwd")
        return _Done()

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(build.subprocess, "run", _fake_run)

    assert build.main() == 0
    assert captured["cwd"] == REPO_ROOT
    assert str(REPO_ROOT / "Tool_Counter.spec") in captured["args"]
    assert str(REPO_ROOT / "dist") in captured["args"]
    assert str(REPO_ROOT / "build") in captured["args"]


def test_atomic_persistence_and_headless_ready_lifecycle(tmp_path):
    """点击原子写盘并维护 headless.json；重开读取同一份状态；恢复默认重置并清除就绪文件。"""
    import json

    runtime = counter.Runtime(tmp_path)
    api = CounterApi(runtime=runtime)
    config_file = tmp_path / counter.CONFIG_FILE_NAME
    ready_file = tmp_path / counter.HEADLESS_READY_NAME

    # 仅读取初始状态不写盘
    assert api.get_state()["data"]["count"] == 0
    assert not config_file.exists()
    assert not ready_file.exists()

    # 点击后原子落盘 config.json 并写入 headless.json
    api.click()
    assert config_file.is_file()
    assert ready_file.is_file()
    saved = json.loads(config_file.read_text(encoding="utf-8"))
    assert saved == {"count": CLICK_INCREMENT, "increment": CLICK_INCREMENT}
    ready_payload = json.loads(ready_file.read_text(encoding="utf-8"))
    assert ready_payload["ready"] is True
    assert ready_payload["count"] == CLICK_INCREMENT
    assert ready_payload["increment"] == CLICK_INCREMENT
    assert not list(tmp_path.glob("*.tmp"))

    # 重新创建实例可自动恢复上次持久化计数
    reloaded = CounterApi(runtime=runtime)
    assert reloaded.get_state()["data"]["count"] == CLICK_INCREMENT

    # 清零保持配置与 headless.json 就绪
    reloaded.reset()
    assert json.loads(config_file.read_text(encoding="utf-8"))["count"] == 0
    assert ready_file.is_file()

    # 手工模拟修改过自定义增量后，一键恢复默认配置应复原并删除 headless.json
    counter._config_store(tmp_path).save({"count": 42, "increment": 9})
    custom = CounterApi(runtime=runtime)
    assert custom.get_state()["data"]["increment"] == 9
    reply = custom.reset_defaults()
    assert reply["busy"] is False
    assert reply["data"]["count"] == 0
    assert reply["data"]["increment"] == CLICK_INCREMENT
    assert json.loads(config_file.read_text(encoding="utf-8")) == {
        "count": 0,
        "increment": CLICK_INCREMENT,
    }
    assert not ready_file.exists()

    # 无数据目录时 sync_headless_ready 安全返回 None
    assert counter.sync_headless_ready(None, ready=True) is None


def test_gui_click_reloads_latest_persisted_state_inside_lock(tmp_path, monkeypatch):
    """外部（如 CLI）修改落盘计数后，GUI click() 在锁内重读最新值再累加，不丢失更新。"""
    import json

    runtime = counter.Runtime(tmp_path)
    api = CounterApi(runtime=runtime)
    assert api.click()["data"]["count"] == CLICK_INCREMENT

    # 模拟外部进程（如 CLI）更新了落盘状态
    counter._config_store(tmp_path).save({"count": 100, "increment": CLICK_INCREMENT})

    lock_targets: list[Path] = []
    real_lock = counter._state_lock

    @counter.contextmanager
    def _spy_lock(target: Path):
        lock_targets.append(target)
        with real_lock(target):
            yield

    monkeypatch.setattr(counter, "_state_lock", _spy_lock)

    reply = api.click()
    assert reply["busy"] is False
    assert reply["data"]["count"] == 100 + CLICK_INCREMENT
    assert api.get_state()["data"]["count"] == 100 + CLICK_INCREMENT
    assert lock_targets == [tmp_path]
    saved = json.loads((tmp_path / counter.CONFIG_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["count"] == 100 + CLICK_INCREMENT


def test_disk_write_oserror_keeps_memory_count_unchanged(tmp_path, monkeypatch):
    """写盘抛出 OSError 时，click / reset / reset_defaults 均不污染内存计数。"""
    runtime = counter.Runtime(tmp_path)
    api = CounterApi(runtime=runtime)
    assert api.click()["data"]["count"] == CLICK_INCREMENT

    def _fail_io(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(api._store, "save", _fail_io)
    monkeypatch.setattr(api._store, "reset", _fail_io)

    click_reply = api.click()
    assert click_reply["busy"] is False
    assert click_reply["data"]["ok"] is False
    assert api.get_state()["data"]["count"] == CLICK_INCREMENT

    reset_reply = api.reset()
    assert reset_reply["busy"] is False
    assert reset_reply["data"]["ok"] is False
    assert api.get_state()["data"]["count"] == CLICK_INCREMENT

    defaults_reply = api.reset_defaults()
    assert defaults_reply["busy"] is False
    assert defaults_reply["data"]["ok"] is False
    assert api.get_state()["data"]["count"] == CLICK_INCREMENT


def test_get_state_syncs_external_disk_changes(tmp_path):
    """外部写盘更新计数与步长后，持久化模式 get_state 读回最新值；persist=False 保持纯内存。"""
    runtime = counter.Runtime(tmp_path)
    api = CounterApi(runtime=runtime)
    assert api.click()["data"]["count"] == CLICK_INCREMENT

    counter._config_store(tmp_path).save({"count": 42, "increment": 7})

    reply = api.get_state()
    assert reply["busy"] is False
    assert reply["data"]["count"] == 42
    assert reply["data"]["increment"] == 7

    ephemeral = CounterApi(count=5, runtime=runtime, persist=False)
    ephemeral_reply = ephemeral.get_state()
    assert ephemeral_reply["busy"] is False
    assert ephemeral_reply["data"]["count"] == 5
    assert ephemeral_reply["data"]["increment"] == CLICK_INCREMENT


def test_get_state_recovers_persisted_state_after_partial_write_failure(tmp_path, monkeypatch):
    """config.json 落盘后 sync_headless_ready 失败时，get_state 应恢复磁盘权威真值。"""
    import json

    runtime = counter.Runtime(tmp_path)
    api = CounterApi(runtime=runtime)

    def _fail_ready(*args, **kwargs):
        raise OSError("headless ready write failed")

    monkeypatch.setattr(counter, "sync_headless_ready", _fail_ready)

    click_reply = api.click()
    assert click_reply["busy"] is False
    assert click_reply["data"]["ok"] is False
    saved = json.loads((tmp_path / counter.CONFIG_FILE_NAME).read_text(encoding="utf-8"))
    assert saved["count"] == CLICK_INCREMENT

    synced = api.get_state()
    assert synced["busy"] is False
    assert synced["data"]["count"] == CLICK_INCREMENT
    assert synced["data"]["increment"] == CLICK_INCREMENT


def test_get_state_on_empty_dir_performs_zero_disk_writes(tmp_path):
    """空目录首次调用 get_state 返回默认状态，且不创建配置、就绪或锁文件。"""
    empty_dir = tmp_path / "fresh"
    api = CounterApi(runtime=counter.Runtime(empty_dir))

    reply = api.get_state()
    assert reply == {
        "busy": False,
        "data": {"count": 0, "increment": CLICK_INCREMENT, "version": __version__},
    }
    assert not (empty_dir / counter.CONFIG_FILE_NAME).exists()
    assert not (empty_dir / counter.HEADLESS_READY_NAME).exists()
    assert not (empty_dir / ".counter.lock").exists()
