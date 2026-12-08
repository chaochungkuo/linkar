"""Keep test execution locks and global state out of the user's Linkar home."""
import pytest


@pytest.fixture(autouse=True)
def isolated_linkar_home(tmp_path, monkeypatch):
    monkeypatch.setenv("LINKAR_HOME", str(tmp_path / "isolated-linkar-home"))
