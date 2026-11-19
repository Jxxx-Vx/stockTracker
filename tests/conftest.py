import shutil
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway STOCKTRACKER_HOME holding the four-ticker test watchlist."""
    shutil.copy(FIXTURES / "watchlist_test.toml", tmp_path / "watchlist.toml")
    monkeypatch.setenv("STOCKTRACKER_HOME", str(tmp_path))
    return tmp_path
