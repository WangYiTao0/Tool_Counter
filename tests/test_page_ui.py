"""页面无障碍、异常兜底与局部布局回归测试（静态解析 HTML/CSS，不依赖开窗）。"""
from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path

PAGES = Path(__file__).resolve().parent.parent / "pages"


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
    css = (PAGES / "layout.css").read_text(encoding="utf-8")
    for required in (
        ".theme-toggle:focus-visible",
        ".counter-action:focus-visible",
        ".error-retry:focus-visible",
        ".counter-title",
        ".counter-readout",
        "overflow-wrap: anywhere",
    ):
        assert required in css, f"pages/layout.css 缺少预期规则：{required}"
