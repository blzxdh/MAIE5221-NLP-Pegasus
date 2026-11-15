import pytest


@pytest.fixture(autouse=True)
def _isolated_data_dir(tmp_path, monkeypatch):
    """每个测试使用独立的临时数据目录，不污染 ./data。"""
    monkeypatch.setenv("MAS_DATA_DIR", str(tmp_path / "data"))
    yield


@pytest.fixture
def make_symlink():
    """仅在 Windows 缺少创建符号链接权限时跳过，其他创建错误照常失败。"""
    def create(link, target, *, target_is_directory=False):
        try:
            link.symlink_to(target, target_is_directory=target_is_directory)
        except OSError as error:
            if getattr(error, "winerror", None) == 1314:
                pytest.skip("Windows account cannot create symbolic links; run link security checks on Linux")
            raise
    return create
