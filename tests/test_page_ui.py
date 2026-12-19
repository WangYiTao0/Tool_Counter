"""页面无障碍、异常兜底与局部布局回归测试（静态解析 HTML/CSS，不依赖开窗）。"""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re

PAGES = Path(__file__).resolve().parent.parent / "pages"


def _parse_css_rules(css_text: str) -> dict[str, dict[str, str]]:
    """解析顶层 CSS 规则块为 {选择器: {属性名: 属性值}}（去注释后逐块提取）。"""
    stripped = re.sub(r"/\*.*?\*/", "", css_text, flags=re.S)
    rules: dict[str, dict[str, str]] = {}
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", stripped):
        selectors = [s.strip() for s in match.group(1).split(",") if s.strip()]
        decls: dict[str, str] = {}
        for item in match.group(2).split(";"):
            if ":" not in item:
                continue
            prop, val = item.split(":", 1)
            decls[prop.strip().lower()] = val.strip()
        for sel in selectors:
            rules.setdefault(sel, {}).update(decls)
    return rules


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tags.append((tag, dict(attrs)))


def _parse_index() -> list[tuple[str, dict[str, str | None]]]:
    parser = _TagCollector()
    parser.feed((PAGES / "index.html").read_text(encoding="utf-8"))
    return parser.tags


def _by_id(tags: list[tuple[str, dict[str, str | None]]], elem_id: str) -> tuple[str, dict[str, str | None]]:
    for tag, attrs in tags:
        if attrs.get("id") == elem_id:
            return tag, attrs
    raise AssertionError(f"pages/index.html 缺少 id={elem_id!r} 的元素")


def test_viewport_meta_present():
    tags = _parse_index()
    metas = [attrs for tag, attrs in tags if tag == "meta" and attrs.get("name") == "viewport"]
    assert metas, "pages/index.html 缺少 <meta name='viewport'> 声明"
    assert "width=device-width" in (metas[0].get("content") or "")


def test_count_output_has_live_region_and_loading_state():
    tag, attrs = _by_id(_parse_index(), "count")
    assert tag == "output"
    assert attrs.get("aria-live") == "polite"
    assert attrs.get("aria-atomic") == "true"
    assert attrs.get("aria-label")
    assert attrs.get("aria-busy") == "true"


def test_primary_button_has_explicit_type_and_accessible_name():
    tag, attrs = _by_id(_parse_index(), "add")
    assert tag == "button"
    assert attrs.get("type") == "button"
    assert "disabled" in attrs
    assert attrs.get("aria-label")


def test_inline_error_notice_and_retry_button_present():
    tags = _parse_index()
    err_tag, err_attrs = _by_id(tags, "error")
    classes = set((err_attrs.get("class") or "").split())
    assert err_tag == "p"
    assert {"notice", "error"} <= classes
    assert err_attrs.get("role") == "alert"
    assert "hidden" in err_attrs

    retry_tag, retry_attrs = _by_id(tags, "retry")
    assert retry_tag == "button"
    assert retry_attrs.get("type") == "button"


def test_layout_css_covers_focus_and_overflow_guards():
    rules = _parse_css_rules((PAGES / "layout.css").read_text(encoding="utf-8"))
    visible_outline_re = re.compile(
        r"^[1-9]\d*(?:\.\d+)?px\s+(?:solid|dashed|dotted|double)\s+var\(--[a-z0-9-]+\)$"
    )
    valid_offset_re = re.compile(r"^-?[1-9]\d*(?:\.\d+)?(?:px|rem|em)$")

    for focus_sel in (
        ".theme-toggle:focus-visible",
        ".counter-help-btn:focus-visible",
        ".counter-action:focus-visible",
        ".error-retry:focus-visible",
    ):
        assert focus_sel in rules, f"pages/layout.css 缺少焦点规则块：{focus_sel}"
        decls = rules[focus_sel]
        outline = decls.get("outline", "")
        assert visible_outline_re.fullmatch(outline), (
            f"{focus_sel} 必须声明可见线型与 token 色的 outline（如 '2px solid var(--focus-ring)'），实测 {outline!r}"
        )
        assert "var(--focus-ring)" in outline, (
            f"{focus_sel} 应统一使用 var(--focus-ring)，实测 {outline!r}"
        )
        offset = decls.get("outline-offset", "")
        assert valid_offset_re.fullmatch(offset), (
            f"{focus_sel} 必须声明合法非零长度的 outline-offset（如 '2px'），实测 {offset!r}"
        )

    assert ".counter-title" in rules and rules[".counter-title"].get("padding-right"), (
        ".counter-title 必须声明右侧避让内边距"
    )
    assert rules.get(".counter-readout", {}).get("overflow-wrap") == "anywhere", (
        ".counter-readout 必须声明 overflow-wrap: anywhere"
    )


def test_help_modal_and_nonblocking_confirm_wired_without_native_dialogs():
    """页面引入 ui.js，顶栏提供帮助/更新弹窗入口，清零/恢复默认走 msui.confirmAction，严禁原生 alert/confirm。"""
    html = (PAGES / "index.html").read_text(encoding="utf-8")
    tags = _parse_index()

    scripts = [attrs.get("src") for tag, attrs in tags if tag == "script" and attrs.get("src")]
    assert "ui.js" in scripts, "pages/index.html 必须引入 ui.js"

    help_tag, help_attrs = _by_id(tags, "help-btn")
    assert help_tag == "button"
    assert help_attrs.get("type") == "button"

    defaults_tag, defaults_attrs = _by_id(tags, "reset-defaults")
    assert defaults_tag == "button"
    assert defaults_attrs.get("type") == "button"
    assert "disabled" in defaults_attrs

    assert "msui.openHelpModal(" in html
    assert "msui.confirmAction(" in html
    # 严禁原生阻塞 confirm() / alert()
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
    script_body = "\n".join(inline_scripts)
    assert not re.search(r"\b(?:window\.)?(?:confirm|alert)\s*\(", script_body), (
        "pages/index.html 严禁调用原生 confirm() 或 alert()"
    )


def test_zoom_js_wired_and_user_copy_avoids_dev_jargon():
    """页面引入 zoom.js 并绑定缩放快捷键，面向用户的文案避免研发黑话。"""
    html = (PAGES / "index.html").read_text(encoding="utf-8")
    tags = _parse_index()
    scripts = [attrs.get("src") for tag, attrs in tags if tag == "script" and attrs.get("src")]
    assert "zoom.js" in scripts, "pages/index.html 必须引入 zoom.js"
    assert "msuiZoom.bindShortcuts(" in html

    # 仅扫描页面文本与脚本字面量（排除 HTML/JS 注释）
    no_comments = re.sub(r"<!--.*?-->", "", html, flags=re.DOTALL)
    no_comments = re.sub(r"(?m)^\s*//.*$", "", no_comments)
    for jargon in ("非阻塞确认", "原子写盘", "原子保存", "ConfigStore", "atomic_write_json", "headless.json", "契约 §2.3"):
        assert jargon not in no_comments, f"面向业务用户的页面文案不应出现研发黑话：{jargon!r}"


def test_footnote_block_spacing_and_runlog_aria_label():
    """页脚 <small> 使用块级类名留出顶距不与日志框贴边，运行日志区具备 aria-label。"""
    tags = _parse_index()
    rules = _parse_css_rules((PAGES / "layout.css").read_text(encoding="utf-8"))

    runlogs = [
        attrs for tag, attrs in tags
        if tag == "section" and "runlog" in (attrs.get("class") or "").split()
    ]
    assert runlogs, "pages/index.html 缺少 class='runlog' 的日志区 <section>"
    assert (runlogs[0].get("aria-label") or "").strip(), "运行日志区 <section class='runlog'> 缺少非空 aria-label"

    smalls = [attrs for tag, attrs in tags if tag == "small"]
    assert smalls, "pages/index.html 缺少底部 <small> 说明"
    classes = set((smalls[0].get("class") or "").split())
    assert "counter-footnote" in classes, "底部 <small> 应挂 counter-footnote 类以生效块级顶距"

    footnote_decls = rules.get(".counter-footnote", {})
    assert footnote_decls.get("display") == "block", ".counter-footnote 必须声明 display: block"
    assert re.fullmatch(r"var\(--space-[1-6]\)", footnote_decls.get("margin-top", "")), (
        f".counter-footnote 必须使用 --space-* token 声明 margin-top，实测 {footnote_decls.get('margin-top')!r}"
    )


def test_error_state_version_fallback_backend_reason_and_busy_feedback():
    """首屏失败时版本徽章回退文案、透传后端中文失败原因、确认操作遇忙有提示。"""
    html = (PAGES / "index.html").read_text(encoding="utf-8")
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, flags=re.DOTALL | re.IGNORECASE)
    script_body = "\n".join(inline_scripts)

    assert "版本暂不可用" in script_body, "首屏失败时版本徽章应回退为“版本暂不可用”"
    assert "data.ok === false" in script_body and "data.error" in script_body, (
        "parseStateReply 应识别后端 ok=false 并透传中文 error 字段"
    )
    assert "showError(name, parsed.error)" in script_body, (
        "call() 应将后端返回的中文失败原因传给 showError()"
    )
    assert 'outcome === "busy"' in script_body and 'msui.toast(busyMsg, "warn")' in script_body, (
        "弹窗确认后遇忙应通过 toast 给出明确提示"
    )
