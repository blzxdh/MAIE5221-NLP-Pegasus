import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    """每个测试使用独立的临时数据目录，不污染 ./data。"""
    monkeypatch.setenv("MAS_DATA_DIR", str(tmp_path / "data"))
    yield
