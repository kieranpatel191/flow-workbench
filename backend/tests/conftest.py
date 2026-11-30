"""所有测试都用临时的工作台目录，不碰本机真实的 flow-studio 数据。"""

import pytest


@pytest.fixture(autouse=True)
def _isolated_studio_home(tmp_path, monkeypatch):
    monkeypatch.setenv("FLOW_STUDIO_HOME", str(tmp_path / "studio-home"))
