"""Counter —— MSLaunchpad 接入契约 + msui 界面契约的官方样板应用。

本仓是两份契约的活样例，各自只指一处、不复述：

- **接入契约**（miniprog.toml / build.py / publish.yml）：MSLaunchpad 仓
  docs/接入契约.md；
- **界面契约**（pages/ + msui 三步启动 + js_api 桥）：msui 仓 README，
  https://github.com/WangYiTao0/msui 。

界面按 msui 契约走：页面（pages/index.html）归本仓、只管展示，版式全靠
msui 的骨架约定（body 即容器、主读数挂 .display）；共享样式
tokens.css / base.css / tokens-light.css / theme.js / runlog.js 由 ``copy_assets`` 每次启动落进页面
目录（不入仓）；右上角深 / 浅主题切换按钮的定位写在入仓的 pages/layout.css；
业务留在 Python——计数状态与 CLICK_INCREMENT 都在 :class:`CounterApi`
里，页面经 pywebview 的 js_api 桥来调，应答统一走
:class:`msui.bridge.Serializer` 的忙碌信封。

启动带 ``single_instance="counter"``（值就是 miniprog.toml 的 id）：连点
图标只开一扇窗，第二个进程把已开的那扇带到前台后自己静默退出。这不是本仓
的装饰而是接入契约 §2.1 的硬要求，msui 起 0.7.0 这个参数必填。

发新版时版本只改 pyproject.toml；演示点击变化可改
`CLICK_INCREMENT`（每次点击的增量，按钮文字「+N」由页面从状态推导）。

环境变量 APP_SMOKE=1 时隐藏开窗、:class:`msui.testing.SmokeDriver`
自动驾驶一轮（桥往返、点击 +N、样式与版式生效、版本横幅、主题切换）后自关——
给无人值守冒烟用，全程不上屏。失败收集、finally 销毁窗口、watchdog
超时兜底都由 SmokeDriver 骨架代办。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import traceback
import tomllib
from contextlib import contextmanager, suppress
from datetime import datetime
from pathlib import Path

from mskit import single_instance
from mskit.actionlog import ActionLog
from mskit.config import ConfigStore
from mskit.files import FileBusyError, atomic_write_json
from mskit.paths import data_dir as kit_data_dir, logs_dir
from mskit.runlog import RunLog
from mskit.diag import default_diagnostic_zip_path, export_diagnostic_zip
from mskit.crash import install_exception_hooks
from msui.bridge import Serializer
from msui.resources import copy_assets
from msui.shell import run


def app_version() -> str:
    """源码与冻结产物都读取同一份随包携带的版本真源。"""
    root = Path(sys._MEIPASS) if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
    with (root / "pyproject.toml").open("rb") as source:
        return tomllib.load(source)["project"]["version"]


def __getattr__(name: str):
    # 保留外部读取 counter.__version__ 的兼容入口；单纯导入模块不读磁盘。
    if name == "__version__":
        return app_version()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# 本工具的 id，与 miniprog.toml 的 id 一字不差：单实例锁按它建（手动那条路与
# 无头那条路必须用同一个值，否则两条路各锁各的，等于没锁）。
TOOL_ID = "counter"

# 客户端定时路径交下来的两个环境变量（接入契约 §2.2 / §2.4）。名字写死在这里
# 而不是 import MSLaunchpad —— 小程序不依赖客户端的代码，只依赖那份契约。
HEADLESS_SIGNAL_ENV = "MSLAUNCHPAD_SCHEDULED"
TOOL_DATA_DIR_ENV = "MSLAUNCHPAD_DATA_DIR"

# 无头跑一次往数据目录追加的那份记录。样板用它演示「跑过了」这件事可核对；
# 真实业务工具应该换成自己该产出的东西。
HEADLESS_RUN_LOG_NAME = "headless-runs.log"

# 持久化配置与定时任务就绪文件（接入契约 §2.2 / §2.3）。
CONFIG_FILE_NAME = "config.json"
HEADLESS_READY_NAME = "headless.json"

# 契约 §2.4 的退出码：3 = 未配置，4 = 已经有一个自己的实例在跑。
EXIT_NOT_CONFIGURED = 3
EXIT_ALREADY_RUNNING = 4

# 每次点击按钮时数字增加的量。样板仓靠只改这一个数字演示版本更新，
# 行为差异一眼可辨。页面按钮文字「+N」从这里推导（经 get_state 下发），
# 发新版真的只改常量，页面不用跟着改。
CLICK_INCREMENT = 3

# 本仓钉死的 msui / mskit 版本，与 requirements.txt 的 wheel URL 一致；升级时一起改。
# 冒烟据此断言横幅——证明冻结产物带的确实是钉的这一版，
# 而不只是「随便哪一版落了地」。
MSUI_PINNED = "0.19.0"
MSKIT_PINNED = "0.3.0"


def _config_store(target: Path) -> ConfigStore:
    """基于 mskit.config.ConfigStore 构造原子写盘的配置存储。"""
    return ConfigStore(
        {"count": 0, "increment": CLICK_INCREMENT},
        path=target / CONFIG_FILE_NAME,
    )


def _valid_increment(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _valid_count(value: object) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return 0


def sync_headless_ready(
    target: Path | None,
    *,
    ready: bool,
    summary: dict | None = None,
) -> Path | None:
    """按接入契约 §2.3 自动维护 ``MSLAUNCHPAD_DATA_DIR/headless.json`` 就绪文件。

    - ``ready=True``：以原子方式写入 JSON 对象，宣告参数有效、允许定时无头运行；
    - ``ready=False``：删除已有就绪文件（如恢复默认/清空参数后），防止客户端误触发定时任务。
    """
    if target is None:
        return None
    ready_path = target / HEADLESS_READY_NAME
    if ready:
        payload: dict[str, object] = {"ready": True}
        if summary:
            payload.update(summary)
        return atomic_write_json(ready_path, payload)
    ready_path.unlink(missing_ok=True)
    return None


@contextmanager
def _state_lock(target: Path):
    """跨进程串行化 GUI 与 CLI 状态读写（POSIX flock / Windows msvcrt）。"""
    target.mkdir(parents=True, exist_ok=True)
    lock_path = target / ".counter.lock"
    with lock_path.open("a+b") as lock_file:
        if sys.platform == "win32":
            import msvcrt

            lock_file.seek(0)
            msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
            try:
                yield
            finally:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _native_error(message: str) -> None:
    """不依赖 webview 或主窗口，Windows 无控制台启动也能看到提示。"""
    if "PYTEST_CURRENT_TEST" in os.environ or os.environ.get("CI"):
        return
    import ctypes
    ctypes.windll.user32.MessageBoxW(None, message, "计数器", 0x10)


def _notify_error(message: str, *, gui: bool = False) -> None:
    # 先输出：原生提示不可用时仍保留安全的降级通道。
    with suppress(Exception):
        print(message, file=sys.stderr if sys.stderr is not None else sys.__stderr__, flush=True)
    if (gui and sys.platform == "win32"
            and os.environ.get(HEADLESS_SIGNAL_ENV, "").strip() != "1"
            and os.environ.get("APP_SMOKE") != "1"):
        with suppress(Exception):
            _native_error(message)


def _is_permission_or_busy(exc: BaseException) -> bool:
    """沿异常链识别权限不足或文件被占用（含 mskit.FileBusyError 与链式 PermissionError）。"""
    stack: list[BaseException] = [exc]
    seen: set[int] = set()
    while stack:
        cur = stack.pop()
        obj_id = id(cur)
        if obj_id in seen:
            continue
        seen.add(obj_id)
        if isinstance(cur, (PermissionError, FileBusyError)):
            return True
        if cur.__cause__ is not None:
            stack.append(cur.__cause__)
        if cur.__context__ is not None:
            stack.append(cur.__context__)
    return False


CRASH_MESSAGE = (
    "程序启动或运行遇到异常，可能是文件访问受限或运行环境异常。"
    "已记录日志，请重新尝试；仍失败可运行 diag 导出诊断日志发给维护者。"
)


class Runtime:
    """GUI、CLI 与定时入口共用底座；显式目录优先于客户端环境变量。"""

    def __init__(self, target: Path | None = None) -> None:
        self.data = target if target is not None else kit_data_dir(fallback=Path.home() / ".tool-counter")
        # logs_dir 的 base_dir 是 fallback；显式 CLI 目录必须压过环境变量。
        self.logs = logs_dir(base_dir=self.data) if target is None else target / "logs"
        self.runlog = RunLog(log_dir=self.logs, retention_days=30)
        # 技术记录不接到 get_log；同一日志目录仍由 diag 自动收集并脱敏。
        self._technical_log = RunLog(log_dir=self.logs, retention_days=30)
        self.actionlog = ActionLog(log_dir=self.logs, retention_days=30)

    def start(self, mode: str):
        # 在调用方的启动 try 内读取；失败时尚未安装钩子，避免残留全局状态。
        version = app_version()

        def on_error(report):
            self.runlog.error(CRASH_MESSAGE)
            _notify_error(CRASH_MESSAGE, gui=mode == "界面")

        hooks = install_exception_hooks(
            runlog=self._technical_log, app_name="计数器", on_error=on_error,
        )
        self.runlog.info(f"计数器 v{version} 已启动（{mode}）")
        return hooks

    def export(self, output: Path | None = None, *, extra_secrets=(), reveal: bool = False) -> dict:
        """业务工具须把可能出现的姓名、工号等传入 extra_secrets。"""
        self.runlog.info("正在导出脱敏诊断日志")
        version = app_version()
        if output is not None:
            result = export_diagnostic_zip(
                output,
                app_id=TOOL_ID,
                app_version=version,
                log_dir=self.logs,
                action_log_dir=self.logs,
                extra_secrets=extra_secrets,
                reveal=reveal,
            )
        else:
            target = default_diagnostic_zip_path(TOOL_ID, fallback_dir=self.data)
            fallback_diag = self.data / "diag"
            try:
                result = export_diagnostic_zip(
                    target,
                    app_id=TOOL_ID,
                    app_version=version,
                    log_dir=self.logs,
                    action_log_dir=self.logs,
                    extra_secrets=extra_secrets,
                    reveal=reveal,
                )
            except OSError:
                if target.parent == fallback_diag:
                    raise
                fallback_target = _unique_zip_path(fallback_diag, target.stem)
                result = export_diagnostic_zip(
                    fallback_target,
                    app_id=TOOL_ID,
                    app_version=version,
                    log_dir=self.logs,
                    action_log_dir=self.logs,
                    extra_secrets=extra_secrets,
                    reveal=reveal,
                )
        self.runlog.info("脱敏诊断日志已导出")
        return result.to_dict()

    def failure(self, action: str, exc: Exception) -> dict:
        reason = ("目标位置没有写入权限或文件被占用，请换个位置重试"
                  if _is_permission_or_busy(exc)
                  else "可能是文件无法访问或运行环境异常，请重试")
        message = f"{action}失败：{reason}；仍失败可运行 diag 导出诊断日志发给维护者。"
        self._technical_log.error(f"{message}\n{''.join(traceback.format_exception(exc))}")
        self.runlog.error(message)
        return {"ok": False, "error": message}


def _unique_zip_path(directory: Path, stem: str) -> Path:
    candidate = directory / f"{stem}.zip"
    if not candidate.exists():
        return candidate
    suffix = 2
    while True:
        candidate = directory / f"{stem}-{suffix}.zip"
        if not candidate.exists():
            return candidate
        suffix += 1


class _SafeSerializer(Serializer):
    """接入 ActionLog 的桥接串行化器：业务返回 ok=False 或抛异常均记为 status="error"。"""

    def __init__(self, runtime: Runtime) -> None:
        super().__init__(action_log=None)
        self._runtime = runtime

    def _safe_record(self, action: str, *, target: str, status: str, duration_ms: int, detail) -> None:
        actionlog = getattr(self._runtime, "actionlog", None)
        if actionlog is None:
            return
        with suppress(Exception):
            actionlog.record(
                action,
                source="bridge",
                target=target,
                status=status,
                duration_ms=duration_ms,
                detail=detail,
            )

    def run(self, call, *, action: str = "", target: str = "", detail=None) -> dict:
        action_name = action.strip() or getattr(call, "__name__", "") or "bridge_call"
        caught_exc: Exception | None = None
        start = time.monotonic()

        def guarded():
            nonlocal caught_exc
            try:
                return call()
            except Exception as exc:
                caught_exc = exc
                return self._runtime.failure(action_name, exc)

        reply = super().run(guarded)
        if reply.get("busy"):
            self._safe_record(action_name, target=target, status="busy", duration_ms=0, detail=detail)
            return reply

        duration_ms = round((time.monotonic() - start) * 1000)
        data = reply.get("data")
        if caught_exc is not None:
            err_detail: dict[str, object] = {"error_type": type(caught_exc).__name__}
            if detail is not None:
                err_detail["detail"] = detail
            self._safe_record(action_name, target=target, status="error", duration_ms=duration_ms, detail=err_detail)
        elif isinstance(data, dict) and data.get("ok") is False:
            err_detail = detail if detail is not None else ({"error": str(data["error"])} if data.get("error") else None)
            self._safe_record(action_name, target=target, status="error", duration_ms=duration_ms, detail=err_detail)
        else:
            self._safe_record(action_name, target=target, status="ok", duration_ms=duration_ms, detail=detail)
        return reply


class CounterApi:
    """js_api 桥对象：计数状态住在这里（Python 侧），页面无状态。

    pywebview 对每次前端调用各开一个后台线程（官方文档明说 not
    thread-safe），所以两个入口都包在同一把 :class:`Serializer` 里：
    抢不到锁立即回 ``{"busy": True, ...}``，绝不排队——连点丢弃，
    不会攒成一队 +N。
    """

    def __init__(
        self,
        count: int | None = None,
        runtime: Runtime | None = None,
        *,
        persist: bool = True,
    ) -> None:
        self._runtime = runtime if runtime is not None else Runtime()
        self._store = _config_store(self._runtime.data)
        self._persist = persist
        if count is None and persist:
            self._count, self._increment = self._load_persisted()
        else:
            self._count = 0 if count is None else int(count)
            self._increment = CLICK_INCREMENT
        self._serial = _SafeSerializer(self._runtime)

    def _state(self) -> dict:
        return {"count": self._count, "increment": self._increment, "version": app_version()}

    def _load_persisted(self) -> tuple[int, int]:
        saved = self._store.load()
        count = _valid_count(saved.get("count", 0))
        increment = _valid_increment(saved.get("increment")) or CLICK_INCREMENT
        return count, increment

    def _save_persisted(self, count: int, increment: int, *, ready: bool = True) -> None:
        self._store.save({"count": count, "increment": increment})
        sync_headless_ready(
            self._runtime.data,
            ready=ready,
            summary={"count": count, "increment": increment},
        )

    def get_state(self) -> dict:
        """读取当前状态：持久化模式下从磁盘同步权威计数与增量，避免与外部改动分叉。"""
        def read():
            if self._persist:
                self._count, self._increment = self._load_persisted()
            return self._state()
        return self._safe("读取计数", read)

    def click(self) -> dict:
        """点一次按钮：Python 侧计数 += increment，原子写盘并维护就绪文件。"""

        return self._safe("更新计数", lambda: self._change_count(1))

    def _safe(self, action, operation) -> dict:
        return self._serial.run(operation, action=action)

    def _reset_count(self) -> dict:
        if self._persist:
            with _state_lock(self._runtime.data):
                _, base_increment = self._load_persisted()
                new_count = 0
                self._save_persisted(new_count, base_increment, ready=True)
            self._count = new_count
            self._increment = base_increment
        else:
            self._count = 0
        self._runtime.runlog.info("计数已清零")
        return self._state()

    def reset(self) -> dict:
        return self._safe("清零", self._reset_count)

    def reset_defaults(self) -> dict:
        """一键恢复默认配置：通过 ConfigStore.reset 原子写盘并清除 headless.json 就绪标记。"""
        def restore():
            if self._persist:
                with _state_lock(self._runtime.data):
                    defaults = self._store.reset()
                    new_count = _valid_count(defaults.get("count", 0))
                    new_increment = _valid_increment(defaults.get("increment")) or CLICK_INCREMENT
                    sync_headless_ready(self._runtime.data, ready=False)
                self._count = new_count
                self._increment = new_increment
            else:
                self._count = 0
                self._increment = CLICK_INCREMENT
            self._runtime.runlog.info("已恢复默认配置")
            return self._state()
        return self._safe("恢复默认配置", restore)

    def get_log(self, since: int = 0) -> dict:
        # RunLog 自己线程安全，轮询不与业务抢 Serializer。
        try:
            return self._runtime.runlog.since(since)
        except Exception as exc:
            return self._runtime.failure("读取运行日志", exc)

    def record_frontend_error(self, message: str, target: str = "") -> dict:
        """接收前端未捕获错误上报（不进 Serializer 锁，异常静默捕获）。"""
        try:
            self._runtime.actionlog.record_frontend_error(
                str(message or ""),
                target=str(target or ""),
            )
            return {"ok": True}
        except Exception:  # noqa: BLE001 — 日志上报绝不中断前端
            return {"ok": False}

    def record_action(self, action: str, target: str = "", detail=None) -> dict:
        """接收前端用户操作上报（不进 Serializer 锁，异常静默捕获）。"""
        try:
            act = str(action or "").strip()
            if not act:
                return {"ok": False}
            self._runtime.actionlog.record(
                act,
                source="ui",
                target=str(target or ""),
                status="ok",
                detail=detail,
            )
            return {"ok": True}
        except Exception:  # noqa: BLE001 — 日志上报绝不中断前端
            return {"ok": False}

    def export_log(self) -> dict:
        return self._safe("导出诊断日志", lambda: {"ok": True, **self._runtime.export(reveal=True)})

    def _change_count(self, times: int) -> dict:
        if self._persist:
            with _state_lock(self._runtime.data):
                base_count, base_increment = self._load_persisted()
                delta = base_increment * times
                new_count = base_count + delta
                self._save_persisted(new_count, base_increment, ready=True)
            self._count = new_count
            self._increment = base_increment
        else:
            delta = self._increment * times
            self._count += delta
        self._runtime.runlog.info(f"计数增加 {delta}，当前计数 {self._count}")
        return self._state()

    def _click_many(self, times: int) -> dict:
        return self._serial.run(lambda: self._change_count(times), action="更新计数")


def page_dir() -> Path:
    """页面目录：冻结态在 _MEIPASS/pages（spec 收进去的），源码态在本文件旁。"""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "pages"  # type: ignore[attr-defined]
    return Path(__file__).resolve().parent / "pages"


def data_dir() -> Path | None:
    """本工具的数据目录，客户端经 ``MSLAUNCHPAD_DATA_DIR`` 交下来（契约 §2.2）。

    没有这个变量 = 不是被 MSLaunchpad 拉起来的（开发时直接跑、或用户双击 exe）。
    那时返回 None 而不是随便挑一个目录：往 exe 旁边写在 Program Files 下会被拒，
    往当前目录写则取决于用户从哪儿启动的，两种都不是「这个工具的数据」。
    """
    raw = os.environ.get(TOOL_DATA_DIR_ENV, "").strip()
    return Path(raw) if raw else None


def run_headless(runtime: Runtime | None = None) -> None:
    """无头跑一次（契约 §2.4 的无头义务）。**照抄这段时请换掉中间那句业务。**

    收到无头信号意味着此刻没有人在看屏幕：客户端在定时路径上背着用户拉起我们，
    等一个退出码，并把 stdout / stderr 收进运行记录。这条路上要守三件事：

    1. **不弹窗（含错误框）**。这里根本不调 ``msui.shell.run`` —— 它会开窗，还会走
       单实例守卫。守卫在用户手动开着本工具时抢不到锁，会把那扇窗**带到前台**然后
       返回，等于在没人看的时候弹窗；而且它返回后退出码仍是 0，客户端据此记
       「成功」，可这一趟什么都没做。见 MSLaunchpad#214。同时整个无头流程包在顶层
       ``try / except Exception`` 里：windowed（``console=False``）产物若放任未捕获
       异常冒泡，会弹出模态 Win32 错误框永久挂死，必须落盘技术详情、输出中文提示到 stderr 并退 1。
    2. **UTF-8 stdio**。Windows 上标准输出默认跟着系统 ANSI 代码页走（简体中文
       机器上是 GBK），中文写进 ``stdout.log`` 会变成乱码，或者直接抛
       UnicodeEncodeError 把这一趟弄成「失败」。
    3. **退出码报告结果**。正常返回 = 0 = 成功；未配置退 3；已有实例在跑退 4；
       其余意外异常落盘并输出中文提示后退 1。

    Counter 是纯交互式计数器（``miniprog.toml`` 里 ``category = "gui"``），没有
    「到点该产出的东西」。契约说得清楚：能不能定时跑看的是就绪文件与无头义务，
    与 category 无关。所以这一趟只做一件**能被核对**的事——往数据目录追加一行
    运行记录。真实业务工具应该把 ``_append_run_log`` 换成自己该干的活（生成
    快照、归档记录），另外三件事原样保留。
    """
    runtime = runtime if runtime is not None else Runtime()
    try:
        # 自己判一次单实例（契约 §2.4 第 4 条）。这条路**不调 msui.shell.run**，
        # 所以也绕过了它的守卫 —— 用户手动开着 Counter 时定时到点，不判的话两个
        # 进程会同时写同一份 data。抢不到就退 4，客户端记「跳过：上一次仍在运行」，
        # 不发通知（什么都没坏，只是这次没跑）。退 0 是最坏的：客户端会记「成功」
        # 并清零错过计数，而这一趟什么都没做。
        if not single_instance.acquire(TOOL_ID):
            print("已经有一个计数器正在运行，本次定时任务已跳过。", file=sys.stderr)
            raise SystemExit(EXIT_ALREADY_RUNNING)

        target = data_dir()
        if target is None:
            # 契约的退出码 3：**未配置**。不是失败——客户端记成「未配置」而不是
            # 「失败」，用户看到的提示是「请先打开小程序设置参数」。
            print(f"未获取到数据目录（缺少 {TOOL_DATA_DIR_ENV}），本次定时任务未执行，请先通过启动器打开一次计数器。", file=sys.stderr)
            raise SystemExit(EXIT_NOT_CONFIGURED)

        # 示范：无头模式在跨进程锁内读取与 GUI 同一份 ConfigStore 配置并追加记录；若关键参数无效按契约 §2.4 退 3（未配置）。
        with _state_lock(target):
            saved = _config_store(target).load()
            increment = _valid_increment(saved.get("increment", CLICK_INCREMENT))
            if increment is None:
                print("已保存的增量配置无效，请先打开计数器恢复默认或重新保存配置", file=sys.stderr)
                raise SystemExit(EXIT_NOT_CONFIGURED)

            line = _append_run_log(target) if increment == CLICK_INCREMENT else _append_run_log(target, increment=increment)
        runtime.runlog.info("定时任务已完成：" + line)
        print(f"计数器 v{app_version()} 定时任务已完成：{line}")
    except SystemExit:
        raise
    except Exception as exc:
        _notify_error(runtime.failure("定时运行", exc)["error"])
        raise SystemExit(1)


def _force_utf8_stdio() -> None:
    """把 stdout / stderr 改成 UTF-8（无头义务第 2 条）。

    单独一个函数是为了能被测试直接调；``reconfigure`` 是 Python 3.7 起的
    ``TextIOWrapper`` 方法，测试里替身可能没有它，所以先判断再调。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def _append_run_log(target: Path, *, increment: int = CLICK_INCREMENT) -> str:
    """把这一次运行追加进数据目录的 ``headless-runs.log``，返回写进去的那一行。

    样板用的「可核对的业务」：真跑过之后这个文件必然多一行。只看退出码分不出
    「真的跑了」与「什么都没做就退了 0」——MSLaunchpad#214 说的正是后一种。
    """
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"{stamp} 增量 {increment}"
    with (target / HEADLESS_RUN_LOG_NAME).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")
    return line


def make_smoke_script(api: CounterApi, serve_dir: Path):
    """按需延迟导入 :mod:`smoke` 并构造无人值守冒烟脚本（仅 ``APP_SMOKE=1`` 使用）。"""
    from smoke import make_smoke_script as _make_smoke_script

    return _make_smoke_script(
        api,
        serve_dir,
        click_increment=CLICK_INCREMENT,
        msui_pinned=MSUI_PINNED,
        version=app_version(),
    )


def main() -> None:
    scheduled = os.environ.get(HEADLESS_SIGNAL_ENV, "").strip() == "1"
    runtime = None
    hooks = None
    try:
        _restore_windowed_streams()
        _force_utf8_stdio()
        runtime = Runtime()
        hooks = runtime.start("定时任务" if scheduled else "界面")
        if scheduled:
            run_headless(runtime)
        else:
            _run_gui(runtime)
    except Exception as exc:
        with suppress(Exception):
            if runtime is None:
                runtime = Runtime()
            runtime.failure("启动或运行", exc)
        _notify_error(CRASH_MESSAGE, gui=not scheduled)
        raise SystemExit(1) from None
    finally:
        if hooks is not None:
            hooks.uninstall()


def _run_gui(runtime: Runtime) -> None:
    runtime.actionlog.record("gui_start", source="lifecycle", status="info", detail={"version": app_version()})
    serve_dir = copy_assets(page_dir())  # 每次启动覆盖落样式，页面永远跟着装的这版 msui 走
    api = CounterApi(runtime=runtime)
    driver = None
    if os.environ.get("APP_SMOKE") == "1":
        from msui.testing import SmokeDriver

        driver = SmokeDriver(make_smoke_script(api, serve_dir))
    run(
        serve_dir / "index.html",
        js_api=api,
        title=f"Counter v{app_version()}",
        # 连点图标只开一扇窗（msui 起 0.7.0 必填）。值就是 miniprog.toml 的 id，
        # 别另起名字——守卫按它建全局唯一的锁，撞名的两个小程序会互相顶掉窗口。
        single_instance=TOOL_ID,
        hidden=driver is not None,
        on_ready=driver,
    )
    if driver is not None:
        driver.exit()  # 有失败：逐条打印后退出码 1；全绿：打印「冒烟通过」


class _UsageError(ValueError):
    pass


def _translate_argparse_error(message: str) -> str:
    """将 argparse 常见英文报错翻译为业务可读中文提示。"""
    text = str(message or "").strip()
    if m := re.fullmatch(r"unrecognized arguments:\s*(.+)", text):
        return f"存在无法识别的参数：{m.group(1)}"
    if m := re.fullmatch(r"argument\s+(.+?):\s*expected one argument", text):
        return f"参数 {m.group(1)} 缺少取值"
    if m := re.fullmatch(r"argument\s+(.+?):\s*expected\s+(.+?)\s+arguments?", text):
        return f"参数 {m.group(1)} 取值数量不正确"
    if m := re.fullmatch(r"argument\s+(.+?):\s*invalid choice:\s*(.+?)\s*\(choose from\s*(.+)\)", text):
        return f"不支持的选项 {m.group(2)}，可选值：{m.group(3)}"
    if m := re.fullmatch(r"the following arguments are required:\s*(.+)", text):
        return f"缺少必填参数：{m.group(1)}"
    if m := re.fullmatch(r"argument\s+(.+?):\s*not allowed with argument\s+(.+)", text):
        return f"参数 {m.group(1)} 不能与 {m.group(2)} 同时使用"
    if m := re.fullmatch(r"argument\s+(.+?):\s*ignored explicit argument\s+(.+)", text):
        return f"参数 {m.group(1)} 不接受额外取值 {m.group(2)}"
    if any("\u4e00" <= ch <= "\u9fff" for ch in text):
        return text
    return "请检查命令和参数拼写"


class _CliParser(argparse.ArgumentParser):
    def error(self, message):
        raise _UsageError(f"参数有误（{_translate_argparse_error(message)}），请查看 --help")


def _cli_parser():
    descriptions = {
        "status": "查看版本、计数、数据目录与无头日志条数",
        "click": "按点击次数增加计数",
        "reset": "将计数归零",
        "headless-run": "向数据目录追加一条无头运行记录",
        "diag": "导出脱敏诊断日志压缩包",
    }
    prog = Path(sys.executable).name if getattr(sys, "frozen", False) else "python counter.py"
    common = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    common.add_argument("-h", "--help", action="store_true", help="显示用法和示例")
    common.add_argument("--json", action="store_true", help="输出单条 UTF-8 JSON")
    common.add_argument("--data-dir", metavar="PATH", help=f"数据目录，默认读取 {TOOL_DATA_DIR_ENV}")
    options = {
        "parents": [common], "add_help": False, "allow_abbrev": False,
        "formatter_class": argparse.RawDescriptionHelpFormatter,
    }
    parser = _CliParser(prog=prog, description="通过命令行操作计数器。",
                        epilog=f"示例\n  {prog} status --json\n  {prog} click --times 2", **options)
    parser.set_defaults(help_parser=parser)
    commands = parser.add_subparsers(dest="command", title="子命令")
    for name, description in descriptions.items():
        example = f"{prog} {name} --data-dir ./data"
        if name == "click":
            example += " --times 2"
        sub = commands.add_parser(name, description=description, help=description,
                                  epilog=f"示例\n  {example}\n  {example} --json", **options)
        sub.set_defaults(help_parser=sub)
        if name == "diag":
            sub.add_argument("--out", metavar="ZIP", help="诊断包保存路径，默认导出到桌面（不可写时降级到数据目录下 diag/）")
        if name == "click":
            sub.add_argument("--times", metavar="N", default="1", help="点击次数，须为正整数，默认 1")
    return parser


def _current_state(target: Path | None) -> tuple[int, int]:
    """读取持久化计数与步长；无数据目录或尚未落盘时返回默认 (0, CLICK_INCREMENT) 且不写盘。"""
    if target is None:
        return 0, CLICK_INCREMENT
    path = target / CONFIG_FILE_NAME
    if not path.exists():
        return 0, CLICK_INCREMENT
    saved = _config_store(target).load()
    count = _valid_count(saved.get("count", 0))
    increment = _valid_increment(saved.get("increment")) or CLICK_INCREMENT
    return count, increment


def _current_count(target: Path | None) -> int:
    return _current_state(target)[0]


def _update_count(target: Path | None, times: int, runtime: Runtime) -> dict:
    # 无数据目录时仅内存演算、不落盘；有数据目录时由 CounterApi 在跨进程锁内完成原子写盘。
    api = CounterApi(0, runtime, persist=False) if target is None else CounterApi(runtime=runtime, persist=True)
    state = api._change_count(times) if times else api._reset_count()
    return {key: state[key] for key in ("count", "increment")}


def _cli_data(args, target: Path | None, runtime: Runtime) -> dict:
    if args.command == "diag":
        raw_out = getattr(args, "out", None)
        if raw_out is not None and not raw_out.strip():
            raise _UsageError("--out 需要非空文件路径")
        return runtime.export(Path(raw_out) if raw_out is not None else None, reveal=False)
    if args.command == "status":
        lines = 0
        if target is not None:
            try:
                with (target / HEADLESS_RUN_LOG_NAME).open(encoding="utf-8") as log:
                    lines = sum(1 for _ in log)
            except FileNotFoundError:
                pass
        count, increment = _current_state(target)
        return {"version": app_version(), "tool_id": TOOL_ID, "click_increment": increment,
                "count": count, "data_dir": str(target) if target else None,
                "headless_log_lines": lines}
    if args.command == "headless-run":
        if target is None:
            raise _MissingDataDir(f"缺少数据目录，请指定 --data-dir 或设置 {TOOL_DATA_DIR_ENV}")
        with _state_lock(target):
            if (target / CONFIG_FILE_NAME).exists():
                saved = _config_store(target).load()
                increment = _valid_increment(saved.get("increment", CLICK_INCREMENT))
                if increment is None:
                    raise _MissingDataDir("已保存的增量配置无效，请先打开计数器恢复默认或重新保存配置")
            else:
                increment = CLICK_INCREMENT
            line = _append_run_log(target) if increment == CLICK_INCREMENT else _append_run_log(target, increment=increment)
        runtime.runlog.info("无头任务已完成：" + line)
        return {"line": line, "log_path": str(target / HEADLESS_RUN_LOG_NAME)}
    if args.command == "reset":
        return _update_count(target, 0, runtime)
    try:
        times = int(args.times)
    except ValueError:
        times = 0
    if times <= 0:
        raise _UsageError("--times 必须为正整数")
    return {**_update_count(target, times, runtime), "times": times}


class _MissingDataDir(ValueError):
    pass


def _restore_windowed_streams() -> None:
    """Windows 无控制台 exe 可能缺少 Python 标准流；优先保留调用方的重定向。"""
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return
    import _winapi
    import ctypes
    import msvcrt

    process = _winapi.GetCurrentProcess()
    for name, std_id in (("stdout", -11), ("stderr", -12)):
        if getattr(sys, name) is not None:
            continue
        try:
            handle = _winapi.GetStdHandle(std_id)
            if not handle:
                raise OSError("没有继承输出句柄")
            duplicate = _winapi.DuplicateHandle(process, handle, process, 0, False,
                                                 _winapi.DUPLICATE_SAME_ACCESS)
            fd = msvcrt.open_osfhandle(duplicate, os.O_WRONLY | os.O_BINARY)
            stream = os.fdopen(fd, "w", encoding="utf-8")
        except OSError:
            # 仅连接已有的父控制台，绝不创建窗口。
            ctypes.windll.kernel32.AttachConsole(-1)
            try:
                stream = open("CONOUT$", "w", encoding="utf-8")  # noqa: SIM115 - 标准流随进程关闭
            except OSError:
                stream = open(os.devnull, "w", encoding="utf-8")  # noqa: SIM115
        setattr(sys, name, stream)


_OPTIONS_WITH_VALUE = frozenset({"--data-dir", "--out", "--times"})


def _has_json_flag(argv: list[str]) -> bool:
    """在 parse_args 失败前判断命令行是否显式传入 --json 选项（跳过选项值及 `--` 后的参数）。"""
    skip_next = False
    for token in argv:
        if skip_next:
            skip_next = False
            continue
        if token == "--":
            return False
        if token == "--json":
            return True
        if token in _OPTIONS_WITH_VALUE:
            skip_next = True
    return False


def run_cli(argv: list[str]) -> int:
    json_mode = _has_json_flag(argv)
    runtime = None
    hooks = None
    try:
        _restore_windowed_streams()
        _force_utf8_stdio()
        args = _cli_parser().parse_args(argv)
        json_mode = bool(getattr(args, "json", False))
        if getattr(args, "help", False):
            help_text = args.help_parser.format_help()
            data = {"help": help_text}
        else:
            if not args.command:
                raise _UsageError("请指定子命令，使用 --help 查看用法")
            raw_dir = getattr(args, "data_dir", None)
            if raw_dir is not None and not raw_dir.strip():
                raise _UsageError("--data-dir 需要非空路径")
            target = Path(raw_dir) if raw_dir is not None else data_dir()
            runtime = Runtime(target)
            hooks = runtime.start("命令行")
            data = _cli_data(args, target, runtime)
        if json_mode:
            print(json.dumps({"ok": True, "command": args.command or "help", "data": data},
                             ensure_ascii=False))
        elif "help" in data:
            print(data["help"], end="")
        else:
            for key, value in data.items():
                print(f"{key}: {value}")
        return 0
    except _UsageError as exc:
        code, reason = 2, str(exc)
    except _MissingDataDir as exc:
        code, reason = EXIT_NOT_CONFIGURED, str(exc)
    except Exception as exc:  # noqa: BLE001 - 冻结窗口程序的 CLI 边界必须将异常转为退出码
        code, reason = 1, CRASH_MESSAGE
        with suppress(Exception):
            runtime = runtime if runtime is not None else Runtime()
            reason = runtime.failure("执行", exc)["error"]
    finally:
        if hooks is not None:
            hooks.uninstall()
    if json_mode:
        print(json.dumps({"ok": False, "error": reason}, ensure_ascii=False))
    if not json_mode or code == 1:
        _notify_error(reason)
    return code


if __name__ == "__main__":
    if sys.argv[1:]:
        raise SystemExit(run_cli(sys.argv[1:]))
    main()
