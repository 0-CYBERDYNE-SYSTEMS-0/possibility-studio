import pytest


@pytest.fixture(autouse=True)
def reviews_off_by_default(monkeypatch):
    monkeypatch.setenv("STUDIO_REVIEW_ENABLED", "0")
