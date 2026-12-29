"""Production deploys (FACTORY.md §4, `factory:deployed`): merged is not yet deployed.

A repo whose deploy reports on the commit it deployed names that commit status in
`.github/factory-branches.json`:

    "production_status": "<status context>"

For such a repo the promotion merge only starts the deploy. The epic is told so, in a comment
that carries `<!-- factory-prod-merge: <owner>/<repo> <sha> -->`, and stays at
`factory:in-staging` until that commit, or the default branch's head when it contains the
commit, has a green status. Then the epic and its tasks move to `factory:deployed`.

* A failed deploy is said on the epic once per run; the epic stays where it is. Deploying
  again, or a later release that carries the commit, settles it.
* No result after `NO_RESULT_AFTER` is said once too: a deploy that was cancelled before it
  started, or never asked for, reports nothing.

Two callers: a `status` event, and the reconcile sweep, so a missed event costs one interval.
A repo without the key ships on the merge, as before.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
from typing import Any

from .github_app import RepoPort, parse_json_or_empty

log = logging.getLogger("factory-orchestrator.prod-deploy")

AGENT_MARK = "<!-- factory-agent -->"
MERGE_MARK = "<!-- factory-prod-merge: {repo} {sha} -->"
_MERGE = re.compile(r"<!-- factory-prod-merge: ([\w.-]+/[\w.-]+) ([0-9a-f]{7,40}) -->")
#: A release of every service deploys one at a time, a few minutes each.
NO_RESULT_AFTER = dt.timedelta(minutes=45)


def context_of(port: RepoPort) -> str | None:
    """The status context the repo's production deploy reports on, or None when it reports none."""
    branches = parse_json_or_empty(port.get_file(".github/factory-branches.json"))
    value = branches.get("production_status")
    return value if isinstance(value, str) and value else None


def merges(comments: list[dict[str, Any]]) -> dict[str, tuple[str, dt.datetime | None]]:
    """Each repo's latest promotion merge recorded on the epic: repo -> (sha, when)."""
    out: dict[str, tuple[str, dt.datetime | None]] = {}
    for c in comments:
        for repo, sha in _MERGE.findall(c.get("body") or ""):
            out[repo] = (sha, _when(c.get("created_at")))
    return out


def _when(value: str | None) -> dt.datetime | None:
    try:
        return dt.datetime.fromisoformat((value or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def result(port: RepoPort, sha: str, context: str) -> tuple[str, str]:
    """(`success` | `failure` | `pending`, the run's URL) for the deploy of `sha`."""
    def newest(commit: str) -> dict[str, Any]:
        return next((s for s in port.commit_statuses(commit) if s.get("context") == context), {})

    own = newest(sha)
    if own.get("state") == "success":
        return "success", own.get("target_url") or ""
    # Deployed again from the branch, or by a later release: its head carries this commit.
    head = port.branch_sha(port.default_branch())
    if head and head != sha:
        later = newest(head)
        if later.get("state") == "success" and port.contains_commit(head, sha):
            return "success", later.get("target_url") or ""
    if own.get("state") in ("failure", "error"):
        return "failure", own.get("target_url") or ""
    return "pending", ""


def record_merge(port: RepoPort, epic: int, repo: str, sha: str, also: list[str]) -> None:
    """Say on the epic that `repo`'s code is merged and its deploy is what it waits for."""
    mark = MERGE_MARK.format(repo=repo, sha=sha)
    if any(mark in (c.get("body") or "") for c in port.list_comments(epic)):
        return
    name = repo.split("/", 1)[1]
    others = (f" This epic also ships from {' and '.join(w.split('/', 1)[1] for w in also)}, "
              "whose promotion PR is still open." if also else "")
    port.create_comment(
        epic, f"**{name} is merged and its production deploy is starting.** The epic counts as "
              f"deployed when that deploy succeeds.{others}\n\n{mark}\n{AGENT_MARK}")


def holding(port: RepoPort, epic: int, ports: dict[str, RepoPort],
            now: dt.datetime | None = None) -> list[str]:
    """The repos whose production deploy has not succeeded yet; says a failed or missing one once."""
    now = now or dt.datetime.now(dt.UTC)
    comments = port.list_comments(epic)
    held = []
    for repo, (sha, since) in merges(comments).items():
        p = ports.get(repo)
        if p is None:
            log.warning("%s is not a repo this engine drives - epic #%s keeps waiting", repo, epic)
            held.append(repo)
            continue
        context = context_of(p)
        if context is None:  # the repo stopped reporting: its merge is all there is to go by
            continue
        state, url = result(p, sha, context)
        if state == "success":
            continue
        held.append(repo)
        name = repo.split("/", 1)[1]
        if state == "failure":
            mark = f"<!-- factory-prod-failed: {repo} {sha} {url} -->"
            said = (f"**The production deploy of {name} did not succeed.** " + (f"[The run]({url}) says why. " if url else "")
                    + "This epic is merged but not deployed.\n\n**You need to:** deploy "
                      f"{name} to production again. The epic moves on by itself when that succeeds.")
        elif since is not None and now - since > NO_RESULT_AFTER:
            mark = f"<!-- factory-prod-missing: {repo} {sha} -->"
            said = (f"**No result yet for the production deploy of {name}**, "
                    f"{int(NO_RESULT_AFTER.total_seconds() // 60)} minutes after the merge. It may have been "
                    "cancelled before it started, or still be waiting its turn.\n\n**You need to:** check its deploy "
                    f"runs, and deploy {name} to production if none is running. The epic moves on by "
                    "itself when that succeeds.")
        else:
            continue
        if not any(mark in (c.get("body") or "") for c in comments):
            port.create_comment(epic, f"{said}\n\n{mark}\n{AGENT_MARK}")
    return held
