"""GitHub skill history: off without a token, names resolved, cached, failures are quiet."""
from types import SimpleNamespace

import pytest
from pydantic import SecretStr

from rita.services import skill_history_service as svc


@pytest.fixture
def github(monkeypatch):
    calls: list[str] = []
    cfg = SimpleNamespace(token=SecretStr("t"), repo="o/r", branch="main", cache_seconds=3600)
    monkeypatch.setattr(svc, "get_settings", lambda: SimpleNamespace(skill_history=cfg))
    monkeypatch.setattr(svc, "_cache", {})

    def fake_get(url, token):
        calls.append(url)
        if "/git/trees/" in url:
            return {"tree": [{"path": "project-office/skills/skill-add-rita-feature.md"}]}
        return [{"sha": "abcdef123456", "commit": {
            "author": {"date": "2026-11-29T10:00:00Z"}, "message": "subject\n\nbody"}}]

    monkeypatch.setattr(svc, "_get", fake_get)
    return SimpleNamespace(calls=calls, cfg=cfg, monkeypatch=monkeypatch)


def test_resolves_names_and_reads_commits(github):
    out = svc.skill_histories(["project-office/skills/add-rita-feature.md"])
    h = out["project-office/skills/add-rita-feature.md"]
    assert h.path == "project-office/skills/skill-add-rita-feature.md"
    assert h.last_updated == "20261129"
    assert h.recent_commits == [{"hash": "abcdef1", "message": "subject"}]


def test_cached(github):
    svc.skill_histories(["a.md"])
    n = len(github.calls)
    svc.skill_histories(["a.md"])
    assert len(github.calls) == n


def test_no_token_no_call(github):
    github.cfg.token = SecretStr("")
    assert svc.skill_histories(["a.md"]) == {}
    assert github.calls == []


def test_failure_returns_empty(github):
    def boom(url, token):
        raise OSError("down")

    github.monkeypatch.setattr(svc, "_get", boom)
    assert svc.skill_histories(["a.md"]) == {}
