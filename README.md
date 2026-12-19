# Tool_Counter

## 本仓是什么

本仓是**三份契约的官方活样例**：一个计数器小程序（数字、增加、清零、恢复默认按钮与顶栏「帮助 / 更新」弹窗），
除了演示「怎么接入 MSLaunchpad」与「怎么用 msui 做界面」之外没有别的用途。
想接入的同事把本仓当成能直接照抄的标准答案，而不是从契约文字里自己拼装第一版。

三份契约各指一处，本 README 不复述细则：

1. **MSLaunchpad 接入契约**（怎么打包、发布、被客户端分发）——见 MSLaunchpad 仓的
   [`docs/接入契约.md`](https://github.com/WangYiTao0/MSLaunchpad/blob/master/docs/接入契约.md)。
   对应本仓：`miniprog.toml`、`build.py` + `Tool_Counter.spec`、
   `.github/workflows/publish.yml`。
2. **msui 界面契约**（怎么开窗、页面与共享样式怎么组织、js_api 桥怎么写）——见
   [msui 仓 README](https://github.com/WangYiTao0/msui)（五步从零到跑起来）。
   对应本仓：`requirements.txt` 里那行钉版本 wheel URL、`counter.py` 的
   三步启动与 `CounterApi` 桥、`pages/`、`tests/test_style_gate.py`。

3. **mskit 后端底座契约**——见 [mskit README](https://github.com/WangYiTao0/mskit)。
   本仓钉公开 wheel：mskit 0.3.0 + msui 0.19.0。

## 四项基础功能

- 界面日志只显示中文摘要；独立的技术日志通道保留异常堆栈。两者都写入按天日志，保留 30 天，启动与跨天自动清理。
- 日志区「导出诊断日志」与 CLI `diag` 复用 `Runtime.export()`，默认导出到用户桌面（桌面不可用/不可写时自动降级到数据目录的 `diag/`），GUI 导出后自动在文件管理器中高亮选中。
  包里是 `summary.json`、`timeline.txt`、最近 7 份按天日志（`logs/`）与操作轨迹（`actions/`），日志上限 5 MiB；不会打包计数配置文件或其他业务文件。
  用户主目录与系统用户名自动脱敏；接入真实业务时须向 `extra_secrets` 传入可能出现的姓名、工号、密钥。
  原始日志仍保留技术详情，发给维护人员应使用导出的脱敏包。
- 启动业务前安装主线程和后台线程异常钩子；桥异常落日志并返回安全中文提示。
  启动或未捕获异常另向 stderr 输出中文提示，Windows 手动启动还使用不依赖主窗口的原生提示框。
  定时任务、CLI 与无人值守冒烟不弹错误框；CLI 意外失败时即使使用 `--json`，也会向 stderr 输出安全摘要，stdout 仍为单条 JSON。
- 顶部 `.app-version` 与窗口标题从 `pyproject.toml` 取版本，冻结产物随包携带同一份文件。

数据目录优先取 CLI `--data-dir`，其次 `MSLAUNCHPAD_DATA_DIR`。直接启动的日志回退到用户主目录下
`.tool-counter/`，不写源码目录或 exe 旁。定时任务仍须由客户端明确提供数据目录；CLI 未指定目录时
保留原有临时计数行为（每次进程从零开始），日志仍落回退目录。`status` 也会留下启动日志。

```sh
python counter.py diag --help
python counter.py diag --data-dir /tmp/counter-demo --json
python counter.py diag --data-dir /tmp/counter-demo --out /tmp/counter-demo.zip --json
```

`--out` 指定 zip 文件路径，省略时自动生成不重名文件；指定已有文件会覆盖它。
`--json` 只向 stdout 输出一条 JSON；退出码 0 表示成功，1 表示执行失败，2 表示参数错误，3 表示未配置（如 `headless-run` 缺少数据目录或已保存的增量配置无效）。CLI 不导入或启动 pywebview。

## 本仓演示的范式

- **业务在 Python、页面只管展示**：计数状态与 `CLICK_INCREMENT` 都在
  `counter.py` 的 `CounterApi` 里，页面经 pywebview 的 js_api 桥来调，
  应答走 `msui.bridge.Serializer` 的忙碌信封（连点丢弃、不排队）。清零与
  「恢复默认」前走非阻塞确认弹窗（`ui.js` 的 `msui.confirmAction`，恢复默认会
  同时清除 `headless.json` 就绪标记），顶栏「帮助 / 更新」走 `ui.js` 的
  `msui.openHelpModal`，绝不用原生 `alert` / `confirm`。
- **样式与公共脚本零手写**：`pages/index.html` 只写语义化标签，启动时由
  `copy_assets` 落地 7 份 msui 公共资源（`tokens.css` / `base.css` /
  `tokens-light.css` / `theme.js` / `runlog.js` / `zoom.js` / `ui.js`，均不入仓，
  见 `pages/.gitignore`）：样式与浅色配色全来自前三份 CSS，深浅切换归 `theme.js`，
  日志区归 `runlog.js`，页面快捷键缩放归 `zoom.js`，确认/帮助弹窗与 toast 归 `ui.js`。
  唯一一份自有样式 `pages/layout.css`（入仓）只放本页少量新类名布局与焦点补齐（右上角主题按钮
  定位、标题避让、超大计数换行、主按钮热区与小窗焦点环），不重定义 `base.css` 选择器，
  浅色配色全部来自 msui 官方 `tokens-light.css`。主题默认浅色；`run()` 没给 `storage_dir`，所以偏好
  关窗即清，每次开窗都是浅色；
  `tests/test_style_gate.py` 的三条闸门盯着对比度（深浅两套）、游离色值、
  自有 css 不许重定义 base.css 选择器。
- **图标**：`assets/make_icon.py` 生成 exe 用的 `assets/icon.ico`（四档，spec 的
  EXE 挂上），入仓即可；图标仅作小程序自身的 exe / 窗口图标，不在总程序工具列表展示。
- **打包对 msui 零资源配置**：`Tool_Counter.spec` 的 `datas` 只声明本仓自己的
  `pages/` 与版本真源 `pyproject.toml`，msui 的样式与元数据由包自带 hook 收齐。
- **无人值守冒烟**：`APP_SMOKE=1` 隐藏开窗、自动点一次按钮核对显示/样式/
  msui 版本横幅、主题按钮从浅色切深色再切回后自关（照 msui examples 的做法扩展了断言）。

## 本地开发

```sh
uv venv .venv
uv pip install --python .venv/bin/python -r requirements.txt pytest
.venv/bin/python -m pytest          # 闸门测试
APP_SMOKE=1 .venv/bin/python counter.py   # 隐藏冒烟（不上屏）
.venv/bin/python counter.py         # 真开窗看一眼
```

## 发版清单

1. 只改 `pyproject.toml` 的版本并更新 `CHANGELOG.md`，单独提交升版；
   想让新版本在界面上一眼可辨时，再改 `CLICK_INCREMENT` 常量。
2. `git commit`，打**本仓** tag，格式 **`v<版本号>`**（如 `v1.3.0`）并推送。
   注意发布仓那边形如 `counter-v1.3.0` 的 release 标签由发布脚本/工作流自动拼出，
   两层格式别混（见接入契约 §2）。
3. **默认本地打包发布**：在 Studio VM 运行 `MSLaunchpad/build_windows/local_publish.py miniprogram`
   完成本地测试、打包、路径/PDB 扫描并上传发布仓；`.github/workflows/publish.yml`
   仅保留 `workflow_dispatch` 手动兜底（需在 GitHub Actions 页面选择对应 `v<版本号>` Tag 手动运行，
   不再由推送 tag 自动启动）。
4. 建 release 时一律带预发布标记，发出去的是**测试版**（接入契约 §4）。
   产物发到发布仓后，**提醒维护者**在本机签 catalog（`mslaunchpad-publish`，先
   `--dry-run` 看一眼再真发）——发布流程不会自动更新 catalog。签完只有开了「开发者模式」
   的电脑能收到这个测试版，业务电脑不变。
5. 维护者在真实环境测完，在 MSLaunchpad 仓里跑 `mslaunchpad-promote counter <版本>`
   转正（去掉预发布标记、重签 catalog，不重新打包，接入契约 §4.6），业务电脑下次打开
   才收到。测试没过就不转正，修好后发一个更高版本的测试版。
