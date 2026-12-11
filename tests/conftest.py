"""全局测试夹具：默认隔离诊断包导出桌面目录，避免污染真实用户桌面。"""
import pytest


@pytest.fixture(autouse=True)
def _isolate_diag_desktop(monkeypatch):
    """默认禁用真实桌面解析，让未显式指定输出路径的测试落到临时 data_dir/diag。"""
    monkeypatch.setattr("mskit.diag.desktop_dir", lambda: None)
