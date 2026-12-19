"""smoke.py 冒烟脚本控制流、异常 finally 还原与断言失败路径单测。"""
from __future__ import annotations

import pytest

import smoke


class _FakeApi:
    def __init__(self, increment: int = 3) -> None:
        self.count = 0
        self.increment = increment

    def click(self) -> dict:
        self.count += self.increment
        return {"busy": False, "data": {"count": self.count, "increment": self.increment}}

    def reset(self) -> dict:
        self.count = 0
        return {"busy": False, "data": {"count": self.count, "increment": self.increment}}

    def get_state(self) -> dict:
        return {"busy": False, "data": {"count": self.count, "increment": self.increment}}


class _FakeWindow:
    def __init__(self, api: _FakeApi, *, title: str, theme_changes: bool = True) -> None:
        self.api = api
        self.title = title
        self.theme_changes = theme_changes
        self.dark = False
        self.resizes: list[tuple[int, int]] = []
        self.js_calls: list[str] = []

    def resize(self, width: int, height: int) -> None:
        self.resizes.append((width, height))

    def evaluate_js(self, script: str):
        self.js_calls.append(script)
        if script == smoke._BODY_COLORS_JS:
            if self.dark and self.theme_changes:
                return "rgb(240, 240, 240) on rgb(18, 18, 18)"
            return "rgb(17, 17, 17) on rgb(255, 255, 255)"
        if script == smoke._THEME_BTN + ".click()":
            self.dark = not self.dark
            return None
        if script == "document.getElementById('add').click()":
            self.api.click()
            return None
        if "smoke-simulated-after-mutate" in script:
            self.api.click()
            return None
        if script == "window.__clickReplays":
            return 0
        if "data-msui-confirm-ok" in script:
            self.api.reset()
            return None
        return None


class _FakeDrive:
    def __init__(self, *, fail_on_expected: str | None = None, fail_exc: Exception | None = None) -> None:
        self.failures: list[str] = []
        self.token_checks: list[tuple[str, str, str]] = []
        self.waited: list[object] = []
        self._fail_on_expected = fail_on_expected
        self._fail_exc = fail_exc

    def wait_js(self, _window, _script: str, expected, **_kwargs):
        self.waited.append(expected)
        if self._fail_on_expected is not None and expected == self._fail_on_expected:
            assert self._fail_exc is not None
            raise self._fail_exc
        return expected

    def check(self, ok: bool, message: str) -> bool:
        if not ok:
            self.failures.append(message)
        return ok

    def check_token_style(self, _window, selector: str, css_property: str, token: str) -> bool:
        self.token_checks.append((selector, css_property, token))
        return True


def test_make_smoke_script_happy_path_runs_all_checks_and_restores_state(tmp_path, capsys):
    """正常路径走完 8 项检查：样式校验、窄窗缩放还原、桥桩清理与汇总打印均到位。"""
    (tmp_path / "tokens.css").write_text("/* msui 0.14.0 */\n:root {}\n", encoding="utf-8")
    api = _FakeApi(increment=3)
    window = _FakeWindow(api, title="Counter v1.2.3")
    drive = _FakeDrive()

    script = smoke.make_smoke_script(
        api, tmp_path, click_increment=3, msui_pinned="0.14.0", version="1.2.3",
    )
    script(drive, window)

    assert drive.failures == []
    assert drive.token_checks == [
        ("button.primary", "backgroundColor", "brand"),
        ("body", "color", "text"),
        ("body", "backgroundColor", "win"),
    ]
    assert window.resizes == [(460, 360), (560, 520)]
    assert any("delete window.__origClick" in call for call in window.js_calls)
    assert any("delete window.__busyGetCalls" in call for call in window.js_calls)
    assert api.count == 0
    out = capsys.readouterr().out
    assert "冒烟：" in out and "Counter v1.2.3" in out and "/* msui 0.14.0 */" in out


def test_narrow_layout_exception_still_restores_window_size():
    """窄窗检查抛异常时，finally 仍必须把窗口尺寸还原为 560x520。"""
    window = _FakeWindow(_FakeApi(), title="Counter v1.2.3")
    drive = _FakeDrive(fail_on_expected="fit", fail_exc=RuntimeError("narrow-boom"))

    with pytest.raises(RuntimeError, match="narrow-boom"):
        smoke._check_a11y_and_narrow_layout(drive, window, 3)

    assert window.resizes == [(460, 360), (560, 520)]


@pytest.mark.parametrize(
    "failing_hook",
    [
        "_check_bridge_error_recovery",
        "_check_inflight_mutex",
        "_check_strict_payload_and_backoff",
    ],
)
def test_bridge_check_exception_still_restores_bridge_stubs(tmp_path, monkeypatch, failing_hook):
    """桥异常/互斥/退避任一检查抛异常时，finally 必须执行 _restore_bridge_stubs 且不继续后续检查。"""
    (tmp_path / "tokens.css").write_text("/* msui 0.14.0 */\n", encoding="utf-8")
    api = _FakeApi(increment=3)
    window = _FakeWindow(api, title="Counter v1.2.3")
    drive = _FakeDrive()
    runtime_called = False

    def _boom(*_args, **_kwargs):
        raise RuntimeError(f"boom:{failing_hook}")

    def _mark_runtime(*_args, **_kwargs):
        nonlocal runtime_called
        runtime_called = True

    monkeypatch.setattr(smoke, failing_hook, _boom)
    monkeypatch.setattr(smoke, "_check_runtime_basics", _mark_runtime)

    script = smoke.make_smoke_script(
        api, tmp_path, click_increment=3, msui_pinned="0.14.0", version="1.2.3",
    )
    with pytest.raises(RuntimeError, match=f"boom:{failing_hook}"):
        script(drive, window)

    assert runtime_called is False
    restore_calls = [c for c in window.js_calls if "delete window.__origClick" in c]
    assert len(restore_calls) == 1
    assert "delete window.__origGetState" in restore_calls[0]
    assert "delete window.__busyGetCalls" in restore_calls[0]


def test_version_banner_and_theme_color_mismatch_record_failures(tmp_path):
    """tokens.css 横幅、标题版本或深浅色配色异常时，drive.failures 准确记录失败项。"""
    (tmp_path / "tokens.css").write_text("/* msui 0.0.0 */\n", encoding="utf-8")
    window = _FakeWindow(_FakeApi(), title="Counter without-ver", theme_changes=False)
    drive = _FakeDrive()

    smoke._check_version_and_banner(drive, window, tmp_path, msui_pinned="0.14.0", version="1.2.3")
    smoke._check_theme_toggle(drive, window)

    assert len(drive.failures) == 3
    assert any("tokens.css 横幅" in msg for msg in drive.failures)
    assert any("窗口标题该含 v1.2.3" in msg for msg in drive.failures)
    assert any("body 配色没变" in msg for msg in drive.failures)
