import pytest

import memory


@pytest.fixture(autouse=True)
def isolated_db(tmp_path, monkeypatch):
    """Aucun test n'écrit dans la vraie base data/leanna.db."""
    monkeypatch.setattr(memory, "DB_PATH", tmp_path / "test.db")
