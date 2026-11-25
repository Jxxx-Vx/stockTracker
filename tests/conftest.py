import shutil
from pathlib import Path

import pytest

from tracker import fundamentals, startup

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A throwaway STOCKTRACKER_HOME holding the four-ticker test watchlist."""
    shutil.copy(FIXTURES / "watchlist_test.toml", tmp_path / "watchlist.toml")
    monkeypatch.setenv("STOCKTRACKER_HOME", str(tmp_path))
    return tmp_path


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "launches: the test may call tracker.startup.launch_research or open_url (replaced by recorders)"
    )


@pytest.fixture(autouse=True)
def no_launches(request, monkeypatch):
    """No test starts a research run or opens a browser: both are replaced by recorders, and a test that isn't
    marked `launches` must not call them at all."""
    calls = []
    monkeypatch.setattr(startup, "launch_research", lambda *args, **kwargs: calls.append(("research", args, kwargs)))
    monkeypatch.setattr(startup, "open_url", lambda *args, **kwargs: calls.append(("browser", args, kwargs)))
    yield calls
    if request.node.get_closest_marker("launches") is None:
        assert calls == [], f"the test started research or opened a browser: {calls}"


@pytest.fixture(autouse=True)
def no_fundamentals_lookups(monkeypatch):
    """No test asks Yahoo for fundamentals: a snapshot built without `fundamentals_for` gets empty values."""
    monkeypatch.setattr(fundamentals, "yf_fundamentals", lambda symbol: fundamentals.empty())


@pytest.fixture(autouse=True)
def no_real_keys(monkeypatch, tmp_path_factory):
    """No test sees the machine's API keys or the repo's .env: the key variables are cleared and .env points at
    a file that doesn't exist. A test that needs keys passes them in or sets them itself."""
    from tracker.providers import env

    for name in env.KEY_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(env, "ENV_FILE", tmp_path_factory.mktemp("noenv") / ".env")
