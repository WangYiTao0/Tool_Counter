"""Counter 无人值守冒烟脚本（``APP_SMOKE=1`` 时由 :mod:`counter` 延迟导入）。

把 8 项端到端检查拆成独立的 ``_check_*`` 辅助函数，让主入口 :mod:`counter`
保持精简、只聚焦 MSLaunchpad 接入契约与 msui 界面契约本身。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from msui.testing import SmokeDriver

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


def _check_bridge_and_click(
    drive: SmokeDriver,
    window: Any,
    api: Any,
    click_increment: int,
) -> str:
    """1 & 2. 桥通（按钮文字来自 Python 增量）且点击一次后前后端计数一致。"""
    got = drive.wait_js(
        window,
        "document.getElementById('add').textContent",
        f"+{click_increment}",
    )
    drive.check(got == f"+{click_increment}", f"按钮文字未从 Python 增量推导：{got!r}")

    window.evaluate_js("document.getElementById('add').click()")
    shown = drive.wait_js(
        window,
        "document.getElementById('count').textContent",
        str(click_increment),
    )
    drive.check(
        shown == str(click_increment),
        f"点击一次后页面显示 {shown!r}，期望 {str(click_increment)!r}",
    )
    python_count = api.get_state()["data"]["count"]
    drive.check(
        python_count == click_increment,
        f"Python 侧计数为 {python_count}，期望 {click_increment}",
    )
    return shown


def _check_style_and_layout(drive: SmokeDriver, window: Any) -> tuple[str, str]:
    """3 & 4. 共享样式吃进去、版式地基生效（24px 内边距、48px 居中大读数、+N 按钮居中）。"""
    drive.check_token_style(window, "button.primary", "backgroundColor", "brand")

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
    return pad, readout


def _check_version_and_banner(
    drive: SmokeDriver,
    window: Any,
    serve_dir: Path,
    *,
    msui_pinned: str,
    version: str,
) -> str:
    """5 & 6. 落地 tokens.css 横幅钉住 msui 版本，窗口标题跟随本仓版本号。"""
    banner = (serve_dir / "tokens.css").read_text(encoding="utf-8").splitlines()[0]
    drive.check(
        banner == f"/* msui {msui_pinned} */",
        f"tokens.css 横幅该是 '/* msui {msui_pinned} */'，实测 {banner!r}",
    )
    drive.check(
        f"v{version}" in window.title,
        f"窗口标题该含 v{version}，实测 {window.title!r}",
    )
    return banner


def _check_theme_toggle(drive: SmokeDriver, window: Any) -> str:
    """7. 主题切换按钮：在、钉在右上角、不占文档流；开窗浅色，点一下变深色，再点回浅色。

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


def _check_a11y_and_narrow_layout(
    drive: SmokeDriver,
    window: Any,
    click_increment: int,
) -> None:
    """8a. 无障碍状态、主按钮尺寸、窄窗（460×360）防溢出与标题文字避让。"""
    a11y = drive.wait_js(
        window,
        "(() => {"
        " const cnt = document.getElementById('count');"
        " const add = document.getElementById('add');"
        " const err = document.getElementById('error');"
        " if (!cnt || !add || !err) return 'missing';"
        " if (cnt.hasAttribute('aria-busy')) return 'still-busy';"
        f" if (add.getAttribute('aria-label') !== '计数加 {click_increment}') return 'bad-label:' + add.getAttribute('aria-label');"
        " if (getComputedStyle(err).display !== 'none') return 'err-visible';"
        " const r = add.getBoundingClientRect();"
        " if (r.width < 95 || r.height < 35) return 'small-btn:' + Math.round(r.width) + 'x' + Math.round(r.height);"
        " return 'ok'; })()",
        "ok",
    )
    drive.check(a11y == "ok", f"无障碍状态与主按钮尺寸不达标，实测 {a11y!r}")

    window.resize(460, 360)
    try:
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
    finally:
        window.resize(560, 520)


def _check_bridge_error_recovery(
    drive: SmokeDriver,
    window: Any,
    api: Any,
    click_increment: int,
) -> None:
    """8b. 桥异常兜底与幂等恢复：click 回包异常后禁用 #add，点同步只调 get_state 不重放 click。"""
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
        f"   && cnt.textContent === '{2 * click_increment}' ? 'recovered' : cnt.textContent; }})()",
        "recovered",
    )
    drive.check(recovered == "recovered", f"点击同步状态后应恢复权威计数、隐藏错误条并重新启用 #add，实测 {recovered!r}")
    replays = window.evaluate_js("window.__clickReplays")
    drive.check(replays == 0, f"同步恢复不应重放 click，实测重放次数 {replays!r}")
    python_after_sync = api.get_state()["data"]["count"]
    drive.check(
        python_after_sync == 2 * click_increment,
        f"同步恢复后 Python 侧计数应保持 {2 * click_increment}（无双倍累加），实测 {python_after_sync}",
    )


def _check_inflight_mutex(drive: SmokeDriver, window: Any, click_increment: int) -> None:
    """8c. 共享在途互斥：请求在途时同禁用 #add 与 #retry，重复点击被拦下，完成后释放。"""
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
        f"   && cnt.textContent === '{3 * click_increment}' ? 'unlocked' : 'stuck'; }})()",
        "unlocked",
    )
    drive.check(unlocked == "unlocked", f"请求完成后应释放互斥锁并更新读数，实测 {unlocked!r}")


def _check_strict_payload_and_backoff(
    drive: SmokeDriver,
    window: Any,
    click_increment: int,
) -> None:
    """8d. 严格载荷校验（拒绝 busy='false'）与 get_state 遇 busy:true 短退避恢复。"""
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
        f"   && cnt.textContent === '{3 * click_increment}' ? 'rejected' : cnt.textContent; }})()",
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


def _restore_bridge_stubs(window: Any) -> None:
    """还原冒烟期间替换过的 js_api 探针并清理临时全局变量。"""
    window.evaluate_js(
        "(() => {"
        " if (window.__origClick) window.pywebview.api.click = window.__origClick;"
        " if (window.__origGetState) window.pywebview.api.get_state = window.__origGetState;"
        " delete window.__origClick; delete window.__origGetState;"
        " delete window.__clickReplays; delete window.__deferredCalls;"
        " delete window.__resolveDeferred; delete window.__busyGetCalls;"
        "})()"
    )


def _check_runtime_basics(drive: SmokeDriver, window: Any, api: Any, version: str) -> None:
    shown = drive.wait_js(window, "document.querySelector('.app-version').textContent", f"v{version}")
    drive.check(shown == f"v{version}", f"页面版本不一致：{shown!r}")

    window.evaluate_js("document.getElementById('help-btn').click()")
    help_open = drive.wait_js(
        window,
        "(() => { const d = document.querySelector('[data-msui-help-dialog]');"
        " return !!d && d.open && d.textContent.includes('使用步骤'); })()",
        True,
    )
    drive.check(help_open is True, "点击帮助/更新按钮未打开帮助弹窗")
    window.evaluate_js("window.msui && window.msui.closeHelpModal()")

    window.evaluate_js("document.getElementById('reset').click()")
    confirm_open = drive.wait_js(
        window,
        "(() => { const d = document.querySelector('[data-msui-confirm-dialog]'); return !!d && d.open; })()",
        True,
    )
    drive.check(confirm_open is True, "点击清零未弹出非阻塞确认弹窗")
    window.evaluate_js("document.querySelector('[data-msui-confirm-ok]').click()")
    zero = drive.wait_js(window, "document.getElementById('count').textContent", "0")
    drive.check(zero == "0" and api.get_state()["data"]["count"] == 0, "清零未同步到页面与后端")
    logged = drive.wait_js(
        window,
        "document.querySelector('[data-runlog-list]').textContent.includes('计数已清零')",
        True,
    )
    drive.check(logged is True, "界面日志区未显示清零记录")

    window.evaluate_js("document.getElementById('reset-defaults').click()")
    restore_confirm = drive.wait_js(
        window,
        "(() => { const d = document.querySelector('[data-msui-confirm-dialog]'); return !!d && d.open; })()",
        True,
    )
    drive.check(restore_confirm is True, "点击恢复默认未弹出非阻塞确认弹窗")
    window.evaluate_js("document.querySelector('[data-msui-confirm-ok]').click()")
    restored = drive.wait_js(
        window,
        "document.querySelector('[data-runlog-list]').textContent.includes('已恢复默认配置')",
        True,
    )
    drive.check(restored is True, "界面日志区未显示恢复默认记录")

    window.evaluate_js("document.querySelector('[data-msui-export-log]').click()")
    exported = drive.wait_js(
        window,
        "(() => { const el = document.querySelector('[data-msui-export-status]');"
        " return !!el && el.textContent.includes('已导出诊断日志：'); })()",
        True,
    )
    drive.check(exported is True, "界面导出按钮未显示成功结果")


def make_smoke_script(
    api: Any,
    serve_dir: Path,
    *,
    click_increment: int,
    msui_pinned: str,
    version: str,
):
    """造冒烟脚本（照 msui README §2 的 APP_SMOKE 分支，跑在 pywebview 后台线程）。

    依次执行 8 项检查：桥通与点击、样式与版式地基、版本横幅与标题、主题切换、
    无障碍与窄窗防溢出、桥异常幂等恢复、共享在途互斥、非法载荷与短退避恢复。
    失败收集、finally 销毁窗口、watchdog 超时兜底都由 SmokeDriver 代办。
    """

    def smoke_script(drive: SmokeDriver, window: Any) -> None:
        shown = _check_bridge_and_click(drive, window, api, click_increment)
        pad, readout = _check_style_and_layout(drive, window)
        banner = _check_version_and_banner(
            drive,
            window,
            serve_dir,
            msui_pinned=msui_pinned,
            version=version,
        )
        theme = _check_theme_toggle(drive, window)
        _check_a11y_and_narrow_layout(drive, window, click_increment)

        try:
            _check_bridge_error_recovery(drive, window, api, click_increment)
            _check_inflight_mutex(drive, window, click_increment)
            _check_strict_payload_and_backoff(drive, window, click_increment)
        finally:
            _restore_bridge_stubs(window)
        _check_runtime_basics(drive, window, api, version)

        print(
            f"冒烟：title={window.title!r} 显示={shown!r} 横幅={banner!r}"
            f" padding={pad!r} display={readout!r} 主题={theme!r}",
            flush=True,
        )

    return smoke_script
