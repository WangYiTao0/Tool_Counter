# Tool_Counter

本仓为 MS-Launchpad 接入契约、msui 界面契约与 mskit 底座契约的官方活样板小程序（`id = "counter"`，`dev_only = true`）。详细说明见 [README.md](README.md)；跨仓规范见上级 `MS-Launchpad-Project/CLAUDE.md` 与三份上游契约正本（`MSLaunchpad/docs/接入契约.md`、`msui/README.md`、`mskit/README.md`）。

## 关键约定

- **版本唯一真源**：仅维护 `pyproject.toml` 的 `[project].version`，严禁在源码中另行硬编码 `__version__`；冻结产物随 `Tool_Counter.spec` 携带同一份 `pyproject.toml`，由 `tests/test_version.py` 与 `.github/workflows/publish.yml` 共同守门。
- **底座钉版本**：升级 `msui` / `mskit` 时须同步更新 `requirements.txt` wheel URL 与 `counter.py` 的 `MSUI_PINNED` / `MSKIT_PINNED`（由 `tests/test_pins.py` 对账）。
- **页面与样式**：`pages/` 遵守 `msui` 样式闸门，仅用 `var(--token)`；`tokens.css` / `base.css` / `tokens-light.css` / `theme.js` / `runlog.js` / `zoom.js` / `ui.js` 由启动期 `copy_assets` 落地，不入仓。
- **状态与三端一致**：GUI（`CounterApi`）、无头定时（`MSLAUNCHPAD_SCHEDULED=1`）与 CLI（`status` / `click` / `reset` / `headless-run` / `diag`）共用 `ConfigStore` + 跨进程状态锁 + 统一 `Runtime` 日志/脱敏诊断包。
- **行尾与发版**：仓内文本文件保持 LF；默认由 Studio VM 本地 `local_publish.py miniprogram` 打包发布，`.github/workflows/publish.yml` 仅作手动 `workflow_dispatch` 兜底。

## 常用验证命令

```sh
uv venv .venv && uv pip install --python .venv/bin/python -r requirements.txt pytest
.venv/bin/python -m pytest
```
