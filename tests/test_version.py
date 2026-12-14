"""版本号单一真源闸门：pyproject.toml 是全仓唯一的版本号出处。

防止双源维护冲突：
- 源码模块禁止硬编码 `__version__` / `VERSION` 字符串常量；
- 运行时 `counter.app_version()` / `counter.__version__` 与 `pyproject.toml` 一致，且满足 SemVer；
- `Tool_Counter.spec` 随包携带 `pyproject.toml`，冻结产物读取同一真源；
- `.github/workflows/publish.yml` 在装依赖与打包前校验 `v<pyproject.toml 版本>` 与 `miniprog.toml` id。
"""
from __future__ import annotations

import ast
import re
import tomllib
from pathlib import Path

import counter

REPO_ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)(?:-[0-9A-Za-z.-]+)?$")


def _read_pyproject_version() -> str:
    data = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    version = data["project"]["version"]
    assert isinstance(version, str) and version.strip(), "pyproject.toml 缺少合法的 project.version"
    return version


def _active_workflow_lines(text: str) -> list[str]:
    return [line for line in text.splitlines() if not line.lstrip().startswith("#")]


def test_pyproject_version_is_valid_semver_and_matches_runtime():
    version = _read_pyproject_version()
    assert SEMVER_RE.match(version), f"pyproject.toml 版本不是合法 SemVer：{version!r}"
    assert counter.app_version() == version
    assert counter.__version__ == version


def test_no_hardcoded_version_assignments_in_source_modules():
    """静态 AST 校验：禁止在源码顶层硬编码 __version__ / VERSION 字符串常量。"""
    for name in ("counter.py", "smoke.py", "build.py"):
        tree = ast.parse((REPO_ROOT / name).read_text(encoding="utf-8"), filename=name)
        for node in tree.body:
            targets: list[str] = []
            if isinstance(node, ast.Assign):
                targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                targets = [node.target.id]
            for target in targets:
                assert target not in {"__version__", "VERSION"}, (
                    f"{name} 顶层硬编码了 {target}，违背 pyproject.toml 单一版本真源约定"
                )


def test_spec_bundles_pyproject_toml_as_single_version_source():
    spec_text = (REPO_ROOT / "Tool_Counter.spec").read_text(encoding="utf-8")
    assert 'os.path.join(SPECPATH, "pyproject.toml")' in spec_text


def test_publish_workflow_verifies_pyproject_version_before_install_and_build():
    workflow = (REPO_ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8")
    active = "\n".join(_active_workflow_lines(workflow))

    # 校验步骤直接读 pyproject.toml 真源并严格核对 v<version> 与 miniprog.toml id
    assert 'Path("pyproject.toml")' in active
    assert '["project"]["version"]' in active
    assert 'expected_tag = f"v{version}"' in active
    assert "raw_tag == expected_tag" in active
    assert 'Path("miniprog.toml")' in active
    assert 'meta["id"] == tool_id' in active
    assert ".TrimStart(" not in active, "禁止使用 .TrimStart('v')，应仅剥离单个前导 v 并严格匹配 v<version>"

    # 版本校验必须早于 Install deps 与 Build
    check_pos = active.find("name: Check tag matches version")
    install_pos = active.find("name: Install deps")
    build_pos = active.find("name: Build (onedir)")
    assert 0 <= check_pos < install_pos < build_pos, (
        f"publish.yml 步骤顺序异常：check={check_pos}, install={install_pos}, build={build_pos}"
    )

    # publish.yml 的 TOOL_ID 与 miniprog.toml 的 id 保持一致
    meta = tomllib.loads((REPO_ROOT / "miniprog.toml").read_text(encoding="utf-8"))
    match = re.search(r"^\s*TOOL_ID:\s*([^\s#]+)", active, re.MULTILINE)
    assert match and match.group(1) == meta["id"]
