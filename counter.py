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

发新版时只改下面两个常量附近：`__version__`（窗口标题读它）与
`CLICK_INCREMENT`（每次点击的增量，按钮文字「+N」由页面从状态推导）。

环境变量 APP_SMOKE=1 时隐藏开窗、:class:`msui.testing.SmokeDriver`
自动驾驶一轮（桥往返、点击 +N、样式与版式生效、版本横幅、主题切换）后自关——
给无人值守冒烟用，全程不上屏。失败收集、finally 销毁窗口、watchdog
超时兜底都由 SmokeDriver 骨架代办。
"""

from __future__ import annotations

import os
import sys
from datetime import datetime
from pathlib import Path

from msui import single_instance
from msui.bridge import Serializer
from msui.resources import copy_assets
from msui.shell import run
from msui.testing import SmokeDriver

__version__ = "1.7.1"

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

# 契约 §2.4 的退出码：3 = 未配置，4 = 已经有一个自己的实例在跑。
EXIT_NOT_CONFIGURED = 3
EXIT_ALREADY_RUNNING = 4

# 每次点击按钮时数字增加的量。样板仓靠只改这一个数字演示版本更新，
# 行为差异一眼可辨。页面按钮文字「+N」从这里推导（经 get_state 下发），
# 发新版真的只改常量，页面不用跟着改。
CLICK_INCREMENT = 3

# 本仓钉死的 msui 版本，与 requirements.txt 的 wheel URL 一致；升级 msui
# 时两处一起改。冒烟据此断言横幅——证明冻结产物带的确实是钉的这一版，
# 而不只是「随便哪一版落了地」。
MSUI_PINNED = "0.13.0"


class CounterApi:
    """js_api 桥对象：计数状态住在这里（Python 侧），页面无状态。

    pywebview 对每次前端调用各开一个后台线程（官方文档明说 not
    thread-safe），所以两个入口都包在同一把 :class:`Serializer` 里：
    抢不到锁立即回 ``{"busy": True, ...}``，绝不排队——连点丢弃，
    不会攒成一队 +N。
    """

    def __init__(self) -> None:
        self._count = 0
        self._serial = Serializer()

    def _state(self) -> dict:
        return {"count": self._count, "increment": CLICK_INCREMENT}

    def get_state(self) -> dict:
        """页面加载后取初始状态（计数 + 增量，按钮文字由页面从增量推导）。"""
        return self._serial.run(self._state)

    def click(self) -> dict:
        """点一次按钮：Python 侧计数 += CLICK_INCREMENT，返回新状态。"""

        def _do() -> dict:
            self._count += CLICK_INCREMENT
            return self._state()

        return self._serial.run(_do)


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


def run_headless() -> None:
    """无头跑一次（契约 §2.4 的无头义务）。**照抄这段时请换掉中间那句业务。**

    收到无头信号意味着此刻没有人在看屏幕：客户端在定时路径上背着用户拉起我们，
    等一个退出码，并把 stdout / stderr 收进运行记录。这条路上要守三件事：

    1. **不弹窗**。这里根本不调 ``msui.shell.run`` —— 它会开窗，还会走单实例
       守卫。守卫在用户手动开着本工具时抢不到锁，会把那扇窗**带到前台**然后
       返回，等于在没人看的时候弹窗；而且它返回后退出码仍是 0，客户端据此记
       「成功」，可这一趟什么都没做。见 MSLaunchpad#214。
    2. **UTF-8 stdio**。Windows 上标准输出默认跟着系统 ANSI 代码页走（简体中文
       机器上是 GBK），中文写进 ``stdout.log`` 会变成乱码，或者直接抛
       UnicodeEncodeError 把这一趟弄成「失败」。
    3. **退出码报告结果**。正常返回 = 0 = 成功；未配置退 3；其余非 0 算失败。

    Counter 是纯交互式计数器（``miniprog.toml`` 里 ``category = "gui"``），没有
    「到点该产出的东西」。契约说得清楚：能不能定时跑看的是就绪文件与无头义务，
    与 category 无关。所以这一趟只做一件**能被核对**的事——往数据目录追加一行
    运行记录。真实业务工具应该把 ``_append_run_log`` 换成自己该干的活（生成
    快照、归档记录），另外三件事原样保留。
    """
    _force_utf8_stdio()

    # 自己判一次单实例（契约 §2.4 第 4 条）。这条路**不调 msui.shell.run**，
    # 所以也绕过了它的守卫 —— 用户手动开着 Counter 时定时到点，不判的话两个
    # 进程会同时写同一份 data。抢不到就退 4，客户端记「跳过：上一次仍在运行」，
    # 不发通知（什么都没坏，只是这次没跑）。退 0 是最坏的：客户端会记「成功」
    # 并清零错过计数，而这一趟什么都没做。
    if not single_instance.acquire(TOOL_ID):
        print("已经有一个 Counter 在跑，这一趟不跑", file=sys.stderr)
        raise SystemExit(EXIT_ALREADY_RUNNING)

    target = data_dir()
    if target is None:
        # 契约的退出码 3：**未配置**。不是失败——客户端记成「未配置」而不是
        # 「失败」，用户看到的提示是「请先打开小程序设置参数」。
        print(f"没有拿到数据目录（{TOOL_DATA_DIR_ENV}），这一趟不算数", file=sys.stderr)
        raise SystemExit(EXIT_NOT_CONFIGURED)

    line = _append_run_log(target)
    print(f"Counter v{__version__} 无头跑完一次：{line}")


def _force_utf8_stdio() -> None:
    """把 stdout / stderr 改成 UTF-8（无头义务第 2 条）。

    单独一个函数是为了能被测试直接调；``reconfigure`` 是 Python 3.7 起的
    ``TextIOWrapper`` 方法，测试里替身可能没有它，所以先判断再调。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def _append_run_log(target: Path) -> str:
    """把这一次运行追加进数据目录的 ``headless-runs.log``，返回写进去的那一行。

    样板用的「可核对的业务」：真跑过之后这个文件必然多一行。只看退出码分不出
    「真的跑了」与「什么都没做就退了 0」——MSLaunchpad#214 说的正是后一种。
    """
    target.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"{stamp} 增量 {CLICK_INCREMENT}"
    with (target / HEADLESS_RUN_LOG_NAME).open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(line + "\n")
    return line


def make_smoke_script(api: CounterApi, serve_dir: Path):
    """造冒烟脚本（照 msui README §2 的 APP_SMOKE 分支，跑在 pywebview 后台线程）。

    断言八件事：桥通（按钮文字来自 Python 的增量）、点击 +N 显示正确且
    计数确在 Python 侧、样式吃进去（check_token_style：主按钮背景 ==
    --brand）、版式地基生效（body 24px 内边距、.display 居中 48px、+N 按钮
    在操作行里真的居中）、落地 css 横幅钉的就是 MSUI_PINNED、窗口标题带本仓
    版本号、主题切换按钮（见 :func:`_check_theme_toggle`）、无障碍状态/窄窗防溢出
    与桥异常重试恢复。
    失败收集、finally 销毁窗口、watchdog 超时兜底都由 SmokeDriver 代办。
    """

    def smoke_script(drive: SmokeDriver, window) -> None:
        # 1. 桥通：初始渲染后按钮文字 = "+<CLICK_INCREMENT>"（值从 Python 下发）
        got = drive.wait_js(
            window,
            "document.getElementById('add').textContent",
            f"+{CLICK_INCREMENT}",
        )
        drive.check(got == f"+{CLICK_INCREMENT}", f"按钮文字未从 Python 增量推导：{got!r}")

        # 2. 点一次（真实 DOM 事件 → js_api 桥 → Python 计数 → 页面重绘）
        window.evaluate_js("document.getElementById('add').click()")
        shown = drive.wait_js(
            window,
            "document.getElementById('count').textContent",
            str(CLICK_INCREMENT),
        )
        drive.check(
            shown == str(CLICK_INCREMENT),
            f"点击一次后页面显示 {shown!r}，期望 {str(CLICK_INCREMENT)!r}",
        )
        python_count = api.get_state()["data"]["count"]
        drive.check(
            python_count == CLICK_INCREMENT,
            f"Python 侧计数为 {python_count}，期望 {CLICK_INCREMENT}",
        )

        # 3. 样式吃进去了：主按钮实测背景色 == --brand token 解出的 rgb
        drive.check_token_style(window, "button.primary", "backgroundColor", "brand")

        # 4. 版式地基生效：内容不贴窗框（body 非零内边距）、大读数居中吃 48px 档
        pad = drive.wait_js(window, "getComputedStyle(document.body).paddingLeft", "24px")
        drive.check(pad == "24px", f"body 左内边距该是 24px（--space-5），实测 {pad!r}")
        readout = drive.wait_js(
            window,
            "(() => { const d = getComputedStyle(document.querySelector('.display'));"
            " return d.textAlign + ' ' + d.fontSize; })()",
            "center 48px",
        )
        drive.check(readout == "center 48px", f".display 该居中吃 48px 档，实测 {readout!r}")
        # 按钮真的居中了。断言的是**用户能看见的那条不变量**——按钮的水平中心
        # 与它所在操作行的水平中心重合——而不是 justify-content 的字面值：后者
        # 只证明「CSS 里写了这句」，前者才证明「渲染出来真是居中的」。左对齐时
        # 两个中心差着大半个行宽，这条当场红。1px 容差留给亚像素取整。
        centered = drive.wait_js(
            window,
            "(() => { const row = document.querySelector('.actions');"
            " const btn = document.getElementById('add');"
            " if (!row || !btn) return 'missing';"
            " const r = row.getBoundingClientRect(), b = btn.getBoundingClientRect();"
            " const off = (b.left + b.width / 2) - (r.left + r.width / 2);"
            " return Math.abs(off) <= 1 ? 'centered' : 'off:' + off.toFixed(1); })()",
            "centered",
        )
        drive.check(centered == "centered", f"+N 按钮该在操作行里居中，实测 {centered!r}")

        # 5. 落地样式的版本横幅钉住本仓吃的 msui 版本（横幅只证明 css 落地，
        #    「页面吃进去了」由上面 check_token_style 证明，两条各管一半）
        banner = (serve_dir / "tokens.css").read_text(encoding="utf-8").splitlines()[0]
        drive.check(
            banner == f"/* msui {MSUI_PINNED} */",
            f"tokens.css 横幅该是 '/* msui {MSUI_PINNED} */'，实测 {banner!r}",
        )

        # 6. 窗口标题跟随 __version__
        drive.check(
            f"v{__version__}" in window.title,
            f"窗口标题该含 v{__version__}，实测 {window.title!r}",
        )
        # 7. 主题切换按钮（三个已发版小程序同一套写法）
        theme = _check_theme_toggle(drive, window)

        # 8. 无障碍状态、窄窗防溢出/防遮挡与桥异常重试闭环
        a11y = drive.wait_js(
            window,
            "(() => {"
            " const cnt = document.getElementById('count');"
            " const add = document.getElementById('add');"
            " const err = document.getElementById('error');"
            " if (!cnt || !add || !err) return 'missing';"
            " if (cnt.hasAttribute('aria-busy')) return 'still-busy';"
            f" if (add.getAttribute('aria-label') !== '计数加 {CLICK_INCREMENT}') return 'bad-label:' + add.getAttribute('aria-label');"
            " if (getComputedStyle(err).display !== 'none') return 'err-visible';"
            " const r = add.getBoundingClientRect();"
            " if (r.width < 95 || r.height < 35) return 'small-btn:' + Math.round(r.width) + 'x' + Math.round(r.height);"
            " return 'ok'; })()",
            "ok",
        )
        drive.check(a11y == "ok", f"无障碍状态与主按钮尺寸不达标，实测 {a11y!r}")

        # 窄窗（min_size 460×360）与超长计数不横向溢出、标题实际文字矩形与右上角主题按钮不相交
        window.resize(460, 360)
        narrow = drive.wait_js(
            window,
            "(() => {"
            " if (document.documentElement.clientWidth > 470) return 'not-resized';"
            " const h1 = document.querySelector('h1');"
            " const btn = document.querySelector('[data-theme-toggle]');"
            " const cnt = document.getElementById('count');"
            " if (!h1 || !btn || !cnt) return 'missing';"
            " const savedCnt = cnt.textContent;"
            " const savedTitle = h1.textContent;"
            " const intersects = (a, b) =>"
            "   !(a.right <= b.left || a.left >= b.right || a.bottom <= b.top || a.top >= b.bottom);"
            " const checkTitleRects = () => {"
            "   const range = document.createRange();"
            "   range.selectNodeContents(h1);"
            "   const br = btn.getBoundingClientRect();"
            "   const rects = [...range.getClientRects()];"
            "   if (!rects.length) return 'no-title-rect';"
            "   return rects.some((r) => intersects(r, br)) ? 'title-overlap' : 'ok';"
            " };"
            " try {"
            "   cnt.textContent = '999999999999999999999';"
            "   if (document.documentElement.scrollWidth > document.documentElement.clientWidth)"
            "     return 'overflow';"
            "   const shortRes = checkTitleRects();"
            "   if (shortRes !== 'ok') return 'short:' + shortRes;"
            "   h1.textContent = '计数器与共享底座联调测试超长标题示例用于验证窄窗避让';"
            "   const longRes = checkTitleRects();"
            "   if (longRes !== 'ok') return 'long:' + longRes;"
            "   return 'fit';"
            " } finally {"
            "   cnt.textContent = savedCnt;"
            "   h1.textContent = savedTitle;"
            " } })()",
            "fit",
        )
        drive.check(narrow == "fit", f"窄窗防溢出与标题文字避让未达标，实测 {narrow!r}")
        window.resize(560, 520)

        # 桥异常兜底与幂等恢复：模拟 click 在后端已累加但回包异常 → 展示错误条 →
        # 点「同步状态」只调幂等 get_state 恢复权威值（绝不重放 click 双倍累加）
        window.evaluate_js(
            "(() => {"
            " window.__origClick = window.pywebview.api.click;"
            " window.__origGetState = window.pywebview.api.get_state;"
            " window.pywebview.api.click = async () => {"
            "   await window.__origClick();"
            "   throw new Error('smoke-simulated-after-mutate');"
            " };"
            " document.getElementById('add').click();"
            "})()"
        )
        err_shown = drive.wait_js(
            window,
            "(() => {"
            " const err = document.getElementById('error');"
            " const txt = document.getElementById('error-text');"
            " const btn = document.getElementById('retry');"
            " const add = document.getElementById('add');"
            " return err && txt && btn && add && getComputedStyle(err).display !== 'none'"
            "   && txt.textContent.trim().length > 0 && btn.textContent === '同步状态'"
            "   && add.disabled && !btn.disabled"
            "   ? 'shown' : 'hidden'; })()",
            "shown",
        )
        drive.check(err_shown == "shown", f"click 异常时应展示内联错误条、禁用 #add 并开放同步入口，实测 {err_shown!r}")

        window.evaluate_js(
            "(() => {"
            " window.__clickReplays = 0;"
            " window.pywebview.api.click = () => { window.__clickReplays += 1; return window.__origClick(); };"
            " document.getElementById('retry').click();"
            "})()"
        )
        recovered = drive.wait_js(
            window,
            "(() => {"
            " const err = document.getElementById('error');"
            " const cnt = document.getElementById('count');"
            " const add = document.getElementById('add');"
            " return err && cnt && add && getComputedStyle(err).display === 'none' && !add.disabled"
            f"   && cnt.textContent === '{2 * CLICK_INCREMENT}' ? 'recovered' : cnt.textContent; }})()",
            "recovered",
        )
        drive.check(recovered == "recovered", f"点击同步状态后应恢复权威计数、隐藏错误条并重新启用 #add，实测 {recovered!r}")
        replays = window.evaluate_js("window.__clickReplays")
        drive.check(replays == 0, f"同步恢复不应重放 click，实测重放次数 {replays!r}")
        python_after_sync = api.get_state()["data"]["count"]
        drive.check(
            python_after_sync == 2 * CLICK_INCREMENT,
            f"同步恢复后 Python 侧计数应保持 {2 * CLICK_INCREMENT}（无双倍累加），实测 {python_after_sync}",
        )

        # 共享在途互斥：在途时 #add 与 #retry 同被禁用，期间重复点击被拦下，完成后释放
        window.evaluate_js(
            "(() => {"
            " window.__deferredCalls = 0;"
            " window.pywebview.api.click = () => {"
            "   window.__deferredCalls += 1;"
            "   return new Promise((resolve) => { window.__resolveDeferred = resolve; });"
            " };"
            " document.getElementById('add').click();"
            " document.getElementById('add').click();"
            "})()"
        )
        mutex_state = drive.wait_js(
            window,
            "(() => {"
            " const add = document.getElementById('add');"
            " const retry = document.getElementById('retry');"
            " return add.disabled && retry.disabled && window.__deferredCalls === 1 ? 'locked' : 'open'; })()",
            "locked",
        )
        drive.check(mutex_state == "locked", f"请求在途时应共享禁用 #add 与 #retry，实测 {mutex_state!r}")

        window.evaluate_js(
            "(() => {"
            " window.__origClick().then((res) => window.__resolveDeferred(res));"
            "})()"
        )
        unlocked = drive.wait_js(
            window,
            "(() => {"
            " const add = document.getElementById('add');"
            " const retry = document.getElementById('retry');"
            " const cnt = document.getElementById('count');"
            " return !add.disabled && !retry.disabled"
            f"   && cnt.textContent === '{3 * CLICK_INCREMENT}' ? 'unlocked' : 'stuck'; }})()",
            "unlocked",
        )
        drive.check(unlocked == "unlocked", f"请求完成后应释放互斥锁并更新读数，实测 {unlocked!r}")

        # 严格载荷校验 + get_state busy 短退避恢复：
        # busy="false" 字符串应视为非法载荷进入错误流；随后 get_state 首次回 busy:true 应退避恢复
        window.evaluate_js(
            "(() => {"
            " window.pywebview.api.click = () => Promise.resolve({ busy: 'false', data: { count: 999, increment: 3 } });"
            " document.getElementById('add').click();"
            "})()"
        )
        bad_payload = drive.wait_js(
            window,
            "(() => {"
            " const err = document.getElementById('error');"
            " const cnt = document.getElementById('count');"
            " const add = document.getElementById('add');"
            " return err && add && getComputedStyle(err).display !== 'none' && add.disabled"
            f"   && cnt.textContent === '{3 * CLICK_INCREMENT}' ? 'rejected' : cnt.textContent; }})()",
            "rejected",
        )
        drive.check(bad_payload == "rejected", f"非法载荷（busy='false'）应进入待同步错误态并禁用 #add，实测 {bad_payload!r}")

        window.evaluate_js(
            "(() => {"
            " window.__busyGetCalls = 0;"
            " window.pywebview.api.get_state = () => {"
            "   window.__busyGetCalls += 1;"
            "   if (window.__busyGetCalls === 1) return Promise.resolve({ busy: true });"
            "   return window.__origGetState();"
            " };"
            " document.getElementById('retry').click();"
            "})()"
        )
        backoff_ok = drive.wait_js(
            window,
            "(() => {"
            " const err = document.getElementById('error');"
            " const add = document.getElementById('add');"
            " return err && add && getComputedStyle(err).display === 'none' && !add.disabled"
            "   && window.__busyGetCalls === 2 ? 'backed-off' : 'calls:' + window.__busyGetCalls; })()",
            "backed-off",
        )
        drive.check(backoff_ok == "backed-off", f"get_state 遇 busy:true 应短退避自动恢复并重新启用 #add，实测 {backoff_ok!r}")

        window.evaluate_js(
            "(() => {"
            " window.pywebview.api.click = window.__origClick;"
            " window.pywebview.api.get_state = window.__origGetState;"
            " delete window.__origClick; delete window.__origGetState;"
            " delete window.__clickReplays; delete window.__deferredCalls;"
            " delete window.__resolveDeferred; delete window.__busyGetCalls;"
            "})()"
        )

        print(
            f"冒烟：title={window.title!r} 显示={shown!r} 横幅={banner!r}"
            f" padding={pad!r} display={readout!r} 主题={theme!r}",
            flush=True,
        )

    return smoke_script


# 主题按钮的选择器（msui 标准按钮靠 data-theme-toggle 认，不靠 id）。
_THEME_BTN = "document.querySelector('[data-theme-toggle]')"

# 主题切换按钮的页面探针。一次取齐「用户看得见的状态」：当前主题、按钮写的
# 动作（aria-label 与 title）、露出的是太阳还是月亮、localStorage 里记的值。
# 按钮由 msui 的 theme.js 接管（msui 0.11.0 起）：偏好存 localStorage 的 theme 键，
# 'light' = 浅色、'' = 用户选了深色、没存过按浅色。本仓 run() 没给 storage_dir，
# 关窗即清，所以每次开窗都是没存过 → 浅色。
_THEME_STATE_JS = (
    "(() => { const btn = " + _THEME_BTN + ";"
    " if (!btn) return 'missing';"
    " const shown = (sel) => { const el = btn.querySelector(sel);"
    "   return !!el && getComputedStyle(el).display !== 'none'; };"
    " let stored; try { const v = localStorage.getItem('theme'); stored = v === null ? 'none' : (v || 'empty'); }"
    " catch (e) { stored = 'no-storage'; }"
    " return [document.documentElement.dataset.theme || 'dark',"
    "   btn.getAttribute('aria-label'), btn.title,"
    "   shown('.sun') && !shown('.moon') ? 'sun' : (shown('.moon') && !shown('.sun') ? 'moon' : 'both-or-none'),"
    "   stored].join('|'); })()"
)
_THEME_OPEN = "light|切换到深色|切换到深色|moon|none"  # 开窗：没存过 → 浅色
_THEME_DARK = "dark|切换到浅色|切换到浅色|sun|empty"  # 点一下：深色，存 ''
_THEME_LIGHT = "light|切换到深色|切换到深色|moon|light"  # 再点：浅色，存 'light'

# 钉在右上角：position fixed，离窗口上沿、右沿各一个 --space-3。
_THEME_PLACEMENT_JS = (
    "(() => { const btn = " + _THEME_BTN + ";"
    " if (!btn || !btn.matches('button.icon')) return 'missing';"
    " const gap = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--space-3'));"
    " const r = btn.getBoundingClientRect();"
    " const top = r.top, right = document.documentElement.clientWidth - r.right;"
    " const ok = Math.abs(top - gap) <= 0.5 && Math.abs(right - gap) <= 0.5;"
    " return getComputedStyle(btn).position + '|' + (ok ? 'corner' :"
    "   'top=' + top.toFixed(1) + ',right=' + right.toFixed(1) + ',want=' + gap); })()"
)

# 不进文档流：把按钮从 DOM 里摘掉前后各量一次 body 下其余每个顶层块的位置与
# 尺寸，两次一模一样才算——比的是「不加按钮时的版式」本身，而不是
# position 的字面值（fixed 写了但被 margin / 兄弟选择器带歪的，这里照样红）。
_THEME_OUT_OF_FLOW_JS = (
    "(() => { const btn = " + _THEME_BTN + ";"
    " if (!btn) return 'missing';"
    " const snap = () => JSON.stringify([...document.body.children]"
    "   .filter((el) => el !== btn && el.tagName !== 'SCRIPT')"
    "   .map((el) => { const r = el.getBoundingClientRect();"
    "     return [el.tagName, r.left, r.top, r.width, r.height]; }));"
    " const withBtn = snap(); const parent = btn.parentNode, next = btn.nextSibling;"
    " btn.remove(); const without = snap(); parent.insertBefore(btn, next);"
    " return withBtn === without ? 'same' : 'moved: ' + withBtn + ' vs ' + without; })()"
)

_BODY_COLORS_JS = (
    "(() => { const b = getComputedStyle(document.body);"
    " return b.color + ' on ' + b.backgroundColor; })()"
)


def _check_theme_toggle(drive: SmokeDriver, window) -> str:
    """主题切换按钮：在、钉在右上角、不占文档流；开窗浅色，点一下变深色，再点回浅色。

    深色那一步除了看 ``data-theme`` 翻过去，还用 ``check_token_style`` 核对
    body 的字色、底色真的是当前那套 ``--text`` / ``--win``，且与浅色时不同——只翻
    属性而 tokens-light.css 的 ``<link>`` 丢了的话，两套颜色一样，这条红。
    回浅色后颜色必须与开窗时一字不差。
    """
    state = drive.wait_js(window, _THEME_STATE_JS, _THEME_OPEN)
    drive.check(state == _THEME_OPEN, f"开窗时该是浅色、按钮写「切换到深色」露月亮、没存偏好，实测 {state!r}")

    placed = drive.wait_js(window, _THEME_PLACEMENT_JS, "fixed|corner")
    drive.check(placed == "fixed|corner", f"主题按钮该 fixed 钉在右上角（各留 --space-3），实测 {placed!r}")

    flow = drive.wait_js(window, _THEME_OUT_OF_FLOW_JS, "same")
    drive.check(flow == "same", f"主题按钮占了文档流，其余元素位置变了：{flow}")

    light_colors = window.evaluate_js(_BODY_COLORS_JS)

    window.evaluate_js(_THEME_BTN + ".click()")
    state = drive.wait_js(window, _THEME_STATE_JS, _THEME_DARK)
    drive.check(state == _THEME_DARK, f"点一下该切到深色、按钮改写「切换到浅色」露太阳、存 ''，实测 {state!r}")
    drive.check_token_style(window, "body", "color", "text")
    drive.check_token_style(window, "body", "backgroundColor", "win")
    dark_colors = window.evaluate_js(_BODY_COLORS_JS)
    drive.check(dark_colors != light_colors, f"切到深色后 body 配色没变（tokens-light.css 没吃进去？）：{dark_colors!r}")

    window.evaluate_js(_THEME_BTN + ".click()")
    state = drive.wait_js(window, _THEME_STATE_JS, _THEME_LIGHT)
    drive.check(state == _THEME_LIGHT, f"再点一下该回浅色、存 'light'，实测 {state!r}")
    back = window.evaluate_js(_BODY_COLORS_JS)
    drive.check(back == light_colors, f"回浅色后配色该与开窗时一致：开窗 {light_colors!r}，回来 {back!r}")
    return f"{light_colors} → {dark_colors}"


def main() -> None:
    # 无头信号判在最前面（契约 §2.4）：晚一步就会先 copy_assets、先建窗口对象，
    # 而这一趟根本不该有窗口。冒烟（APP_SMOKE）走的是**另一条**路——它跑的是
    # 测试脚本不是业务，两者不能合并成一个条件。
    if os.environ.get(HEADLESS_SIGNAL_ENV) == "1":
        run_headless()
        return

    serve_dir = copy_assets(page_dir())  # 每次启动覆盖落样式，页面永远跟着装的这版 msui 走
    api = CounterApi()
    driver = (
        SmokeDriver(make_smoke_script(api, serve_dir))
        if os.environ.get("APP_SMOKE") == "1"
        else None
    )
    run(
        serve_dir / "index.html",
        js_api=api,
        title=f"Counter v{__version__}",
        # 连点图标只开一扇窗（msui 起 0.7.0 必填）。值就是 miniprog.toml 的 id，
        # 别另起名字——守卫按它建全局唯一的锁，撞名的两个小程序会互相顶掉窗口。
        single_instance=TOOL_ID,
        hidden=driver is not None,
        on_ready=driver,
    )
    if driver is not None:
        driver.exit()  # 有失败：逐条打印后退出码 1；全绿：打印「冒烟通过」


if __name__ == "__main__":
    main()
