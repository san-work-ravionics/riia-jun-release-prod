"""Recent commits of each skill file, read from GitHub (Agent Builds → Skill File Versions).

The skill files live in the management repo, which is not on the server. This is the one
approved outbound call from application code (org.md §3, GitHub skill history): read-only,
cached, and off when no token is configured. Any failure returns nothing and the caller
keeps what metrics.json holds.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import structlog

from rita.config import get_settings

log = structlog.get_logger()

_API = "https://api.github.com/repos/"
_TIMEOUT = 5
_RETRY_AFTER = 300  # seconds before trying again after a failure


@dataclass(slots=True, frozen=True)
class SkillFileHistory:
    path: str
    last_updated: str | None        # YYYYMMDD
    recent_commits: list[dict]      # [{hash, message}], newest first


_cache: dict[frozenset[str], tuple[float, dict[str, SkillFileHistory]]] = {}


def resolve(name: str, tracked: set[str]) -> str:
    """The repo path a run log's skill name refers to (names were written several ways)."""
    base = Path(name).name.removesuffix(".md")
    candidates = [
        name,
        f"project-office/skills/{base}.md",
        f"project-office/skills/skill-{base}.md",
        f".claude/commands/{base}.md",
    ]
    return next((c for c in candidates if c in tracked), name)


def _get(url: str, token: str):
    req = urllib.request.Request(url, headers={
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "User-Agent": "rita-skill-history",
    })
    with urllib.request.urlopen(req, timeout=_TIMEOUT) as r:  # noqa: S310 - fixed https host
        return json.loads(r.read())


def _fetch(names: frozenset[str], repo: str, branch: str, token: str) -> dict[str, SkillFileHistory]:
    tree = _get(f"{_API}{repo}/git/trees/{branch}?recursive=1", token)
    tracked = {item["path"] for item in tree["tree"]}
    paths = {name: resolve(name, tracked) for name in names}

    def history(path: str) -> SkillFileHistory:
        query = urllib.parse.urlencode({"path": path, "sha": branch, "per_page": 3})
        commits = _get(f"{_API}{repo}/commits?{query}", token)
        return SkillFileHistory(
            path=path,
            last_updated=commits[0]["commit"]["author"]["date"][:10].replace("-", "") if commits else None,
            recent_commits=[
                {"hash": c["sha"][:7], "message": c["commit"]["message"].split("\n", 1)[0]}
                for c in commits
            ],
        )

    with ThreadPoolExecutor(max_workers=8) as pool:
        by_path = {h.path: h for h in pool.map(history, sorted(set(paths.values())))}
    return {name: by_path[path] for name, path in paths.items()}


def skill_histories(names: Iterable[str]) -> dict[str, SkillFileHistory]:
    """Name → history for each given skill file name; empty when off or GitHub fails."""
    cfg = get_settings().skill_history
    token = cfg.token.get_secret_value()
    key = frozenset(names)
    if not token or not key:
        return {}
    now = time.monotonic()
    cached = _cache.get(key)
    if cached and now < cached[0]:
        return cached[1]
    try:
        result = _fetch(key, cfg.repo, cfg.branch, token)
        expires = now + cfg.cache_seconds
    except Exception as exc:  # network, auth or payload problem: the page must still load
        log.warning("skill_history.fetch_failed", error=type(exc).__name__, detail=str(exc))
        result, expires = {}, now + _RETRY_AFTER
    _cache[key] = (expires, result)
    return result
