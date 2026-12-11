"""Test isolation for the fleet tools (T379).

`fleetd report` / `fleetd spawn` resolve the card's reporter as
`--reporter` > `$DSH_SESSION_ID` > `state.commanderSessionId`. The DSH host
injects `DSH_SESSION_ID` into EVERY tool process it starts, so running the
suite from a DSH session would otherwise hand every "reporter defaults to the
commander" assertion the id of whoever happened to run pytest.

Drop the inherited value for the whole test session. A test that needs it sets
it explicitly (`unittest.mock.patch.dict(os.environ, ...)` / `monkeypatch`).
"""
import os

import pytest

os.environ.pop("DSH_SESSION_ID", None)


@pytest.fixture(autouse=True)
def _no_ambient_reporter_env(monkeypatch):
    monkeypatch.delenv("DSH_SESSION_ID", raising=False)
    yield
