"""落地副本对账：copy_assets 落进 pages/ 的每一份都得挡在 git 外、挡在产物外。

期望值取 ``msui.resources.ASSET_NAMES``（msui 自己说它落哪几份），不在这里
写死——0.10.0 起多了 tokens-light.css，写死两份的测试会继续绿，而副本已经
以未跟踪文件出现、一次整目录 add 就进了仓。升级 msui 时这里红了，就去补
pages/.gitignore 与 Tool_Counter.spec，别把期望改回写死的清单。
"""
from __future__ import annotations

import re
from pathlib import Path

from msui.resources import ASSET_NAMES

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_pages_gitignore_lists_every_landed_asset():
    ignored = {
        line.strip()
        for line in (REPO_ROOT / "pages" / ".gitignore").read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    }
    missing = set(ASSET_NAMES) - ignored
    assert not missing, f"pages/.gitignore 缺：{sorted(missing)}"


def test_spec_filters_every_landed_asset_out_of_the_bundle():
    spec = (REPO_ROOT / "Tool_Counter.spec").read_text(encoding="utf-8")
    m = re.search(r"parts\[-1\] in \(([^)]*)\)", spec)
    assert m, "Tool_Counter.spec 里找不到 _is_landed_asset 的文件名元组"
    filtered = set(re.findall(r'"([^"]+)"', m.group(1)))
    missing = set(ASSET_NAMES) - filtered
    assert not missing, f"Tool_Counter.spec 的副本过滤缺：{sorted(missing)}"


def test_readme_lists_every_landed_asset():
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    missing = [name for name in ASSET_NAMES if name not in readme]
    assert not missing, f"README.md 遗漏落地资源：{missing}"


def test_readme_publish_matches_workflow_trigger():
    workflow = (REPO_ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")

    # 提取 publish.yml 中顶层 on: 块的触发器键名，核对仅保留 workflow_dispatch 手动兜底。
    on_block = re.search(r"(?m)^on:\s*\n((?:[ \t]+.*\n?)*)", workflow)
    assert on_block, "publish.yml 缺少顶层 on: 触发器配置"
    triggers = re.findall(r"(?m)^[ \t]{2}([A-Za-z0-9_-]+):", on_block.group(1))
    assert triggers == ["workflow_dispatch"], f"publish.yml 触发器已变更：{triggers}"

    assert "workflow_dispatch" in readme, "README.md 应说明 publish.yml 为 workflow_dispatch 手动兜底"
    assert "local_publish.py" in readme, "README.md 应说明默认本地发版脚本 local_publish.py"
    assert not re.search(r"tag\s*触发\s*CI", readme, re.IGNORECASE), (
        "README.md 仍含过期的 tag 自动触发 CI 步骤"
    )

