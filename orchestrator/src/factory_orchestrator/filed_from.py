"""Link the issues a run filed back to the issue it was working on.

A role that hits a defect outside its own issue files it as a new issue
(FACTORY.md "Events the factory itself raises"). That issue is opened by the
factory's GitHub App, so Compass cannot tell whose work it is. Every run uses
the Claude subscription of the person who started the work (credentials.py),
so a filed issue with no link to that person waits for an owner forever.

FACTORY.md asks the role to write `Filed from <owner>/<repo>#<n>` in the
body. This is the safety net for when it doesn't. After each run, any issue
the App opened in the run's repo during the run that has no `Filed from`
line, and whose body names the run's issue, gets that line appended. Compass
follows it to the owner (work-owner.ts).

Naming the run's issue is required so that two runs on the same repo at the
same time can't claim each other's issues. `Part of` is deliberately not
used: it makes an issue a sub-issue of an epic, which the router acts on
(bugs hold the staging gate). `Filed from` says only whose work it is.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any

log = logging.getLogger(__name__)

FILED_FROM = re.compile(r"^\s*Filed from\s+(?:[\w.-]+/[\w.-]+)?#\d+\s*$", re.I | re.M)


def filed_from_line(repo_full: str, issue: int) -> str:
    return f"Filed from {repo_full}#{issue}"


def names_issue(body: str, repo_full: str, issue: int) -> bool:
    """The body refers to this issue: `#12`, `owner/repo#12` or its URL."""
    owner, _, repo = repo_full.partition("/")
    short = rf"(?<![\w/#])#{issue}(?!\d)"
    long = rf"(?<![\w.-]){re.escape(repo_full)}#{issue}(?!\d)"
    url = rf"github\.com/{re.escape(owner)}/{re.escape(repo)}/(?:issues|pull)/{issue}(?!\d)"
    return any(re.search(p, body, re.I) for p in (short, long, url))


def _is_app(issue: dict[str, Any]) -> bool:
    user = issue.get("user") or {}
    return user.get("type") == "Bot" or str(user.get("login") or "").endswith("[bot]")


def _created(issue: dict[str, Any]) -> dt.datetime | None:
    raw = issue.get("created_at")
    if not isinstance(raw, str):
        return None
    try:
        at = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=dt.UTC)


def link_filed_issues(port: Any, *, repo_full: str, issue: int, since: dt.datetime) -> list[int]:
    """Append `Filed from` to the issues this run filed; the numbers it linked.

    Best-effort: a port without the calls (older test fakes) or a GitHub error
    links nothing and never fails the run.
    """
    lister = getattr(port, "list_issues_since", None)
    updater = getattr(port, "update_issue_body", None)
    if lister is None or updater is None:
        return []
    linked: list[int] = []
    try:
        candidates = lister(since.isoformat())
    except Exception:  # noqa: BLE001 - bookkeeping, never the run
        log.warning("filed-from: could not list new issues in %s", repo_full, exc_info=True)
        return []
    for it in candidates:
        n = it.get("number")
        body = it.get("body") or ""
        created = _created(it)
        if (not isinstance(n, int) or n == issue or "pull_request" in it or not _is_app(it)
                or created is None or created < since or FILED_FROM.search(body)
                or not names_issue(body, repo_full, issue)):
            continue
        try:
            updater(n, f"{body.rstrip()}\n\n{filed_from_line(repo_full, issue)}\n")
            linked.append(n)
        except Exception:  # noqa: BLE001
            log.warning("filed-from: could not link %s#%s", repo_full, n, exc_info=True)
    if linked:
        log.info("filed-from: linked %s to %s#%s", linked, repo_full, issue)
    return linked
