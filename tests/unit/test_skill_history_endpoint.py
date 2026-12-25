"""Skill File Versions: one row per skill file, and no "n/a" row."""


def test_rows_are_unique_and_skip_na(client):
    rows = client.get("/api/experience/ops/agent-builds").json()["metrics"]["skill_version_history"]
    names = [r["skill_file"] for r in rows]
    assert "n/a" not in names
    assert len(names) == len(set(names))
