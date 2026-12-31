"""Reconciliation: catch automatic steps that were missed while offline.

Webhook delivery is not guaranteed (the service may be down past GitHub's
redelivery window). The sweep runs at startup and on a timer, looking only
for states that imply a *pending automatic step* — an approved gate whose
follow-up role never ran, an approved release never fanned out — and
re-queues a synthetic event through the same idempotent path as a real
delivery. Router idempotence (dispatch receipts, said-once markers) and the
run ledger make a sweep that finds nothing cost nothing.
"""

from __future__ import annotations

import datetime as dt
import logging
import re
import uuid
from collections.abc import Callable
from typing import Any

from . import sim_results
from .credentials import NEEDS_TOKEN, UNAVAILABLE_MARK
from .fast_track_merge import FAST_TRACK, fast_track_pr, merge_fast_track
from .github_app import RepoPort, parse_json_or_empty
from .guards import repeating, report_repeat_stop
from .ledger import Ledger
from .router import (
    AGENT_MARK,
    FAST_TRACK_DONE,
    IN_PROGRESS,
    RepoConfig,
    expedited_next,
    is_expedited,
)

log = logging.getLogger("factory-orchestrator.reconcile")

# state label -> the role that should have followed it
PENDING_STEP = {
    "factory:spec-approved": "planner",
    "factory:design-approved": "dispatch",
}
# Labels that start a role when applied. Fast-track / profile issues sit idle
# if GitHub delivered the webhook to the Console and never to this process.
START_LABELS = ("factory:fast-track", "factory:profile")
# An expedited task at factory:ready has no gate left in front of it: the
# marker on its epic already approved the implementation start (FACTORY.md
# §4a). Nobody is going to click, so a missed factory:ready delivery parks it
# for good rather than merely delaying a notification — the one state where a
# lost webhook is silent *and* terminal.
EXPEDITED_READY = "factory:ready"
RELEASE_APPROVED = "factory:release-approved"
DISPATCH_MARK = "<!-- factory-release-dispatched -->"

# -- stalled issues -----------------------------------------------------------
# An issue can sit idle where a role should be working it: a run failed or was
# cut off by a restart, a Claude usage limit stopped it, or an expedited chain
# ended without starting the next stage (expedite applied after the task was
# past factory:ready). No webhook is ever coming for any of these, so the sweep
# restarts the role, at most once per stalled run (the guid names that run).

#: The states each role starts from. A run that failed with its issue still
#: in one of them did not do its job, and a restart is safe.
ROLE_STARTS = {
    "intake": {"factory:intake"},
    "planner": {"factory:spec-approved"},
    "testplanner": {"factory:planned"},
    "architect": {"factory:planned"},
    "dispatch": {"factory:design-approved"},
    "implementer": {"factory:ready"},
    "reviewer": {"factory:in-review"},
    "qa": {"factory:in-test"},
    "release": {"factory:ready-to-ship"},
    # The fast lane has one label from start to finish, so the label alone does
    # not say whether the run did its job: `fast_track_delivered` does.
    "fasttrack": {FAST_TRACK},
}
#: Failures a restart may answer, per role and issue, before a human must look.
#: Restarts and usage limits are not the role's fault and do not count.
MAX_RETRIES = 2
RETRY_AFTER = dt.timedelta(minutes=10)
#: An expedited chain starts the next stage within seconds, so an issue idle
#: this long after its last run is a chain that broke, not one still moving.
STALL_AFTER = dt.timedelta(minutes=20)
#: When a usage limit names no reset time this engine can read.
LIMIT_WAIT = dt.timedelta(minutes=30)
#: How often the sweep tries again a run that waits for its owner's subscription
#: token. Compass starts it as soon as the token is saved; this is the backstop.
NEEDS_TOKEN_RETRY = dt.timedelta(minutes=30)

INTERRUPTED_MARK = "Interrupted: the orchestrator restarted"
_LIMIT_RE = re.compile(r"You'?ve hit your (?:[\w-]+ )?limit[^\n]*", re.IGNORECASE)
_RESET_RE = re.compile(r"resets\s+(\d{1,2})(?::(\d{2}))?\s*([ap]m)\s*\(UTC\)", re.IGNORECASE)
LIMIT_MARK = "Claude usage limit reached"


def usage_limit_error(transcript: str | None) -> str | None:
    """The failure reason for a run Claude's usage limit stopped, or None."""
    m = _LIMIT_RE.search(transcript or "")
    if not m:
        return None
    return (f"{LIMIT_MARK}: \"{m.group(0).strip()}\". The run stopped early. "
            "The factory starts this role again on its own once the limit resets.")


def limit_resets_at(error: str, finished: dt.datetime) -> dt.datetime:
    """When the limit in `error` resets: its UTC clock time after `finished`."""
    m = _RESET_RE.search(error or "")
    if not m:
        return finished + LIMIT_WAIT
    hour = int(m.group(1)) % 12 + (12 if m.group(3).lower() == "pm" else 0)
    at = finished.replace(hour=hour, minute=int(m.group(2) or 0), second=0, microsecond=0)
    return at if at > finished else at + dt.timedelta(days=1)


def as_utc(v: Any) -> dt.datetime | None:
    if v is None:
        return None
    if isinstance(v, str):
        v = dt.datetime.fromisoformat(v)
    return v if v.tzinfo else v.replace(tzinfo=dt.UTC)


def run_kind(run: dict[str, Any]) -> str:
    """success | waiting | unavailable | interrupted | limit | failed | other, for one
    finished run. `waiting`: it waits for its owner's subscription token (409 from
    Compass). `unavailable`: Compass could not be asked whose token to use. Neither
    ever reached Claude, so neither counts as the role failing."""
    outcome, error = run.get("outcome"), run.get("error") or ""
    if outcome == "success":
        return "success"
    if outcome == NEEDS_TOKEN:
        return "waiting"
    if outcome == "error" and error.startswith(UNAVAILABLE_MARK):
        return "unavailable"
    if outcome not in ("error", "timeout"):
        return "other"  # no_op: the role chose to change nothing
    if INTERRUPTED_MARK in error:
        return "interrupted"
    if LIMIT_MARK in error or _LIMIT_RE.search(error):
        return "limit"
    return "failed"


def fast_track_delivered(port: RepoPort, n: int) -> bool:
    """True when the fast lane already opened this issue's PR, whatever its run's outcome.

    A run can push, open the PR and then hit the clock. Another run would do the
    change twice. A failed read counts as delivered: the next sweep asks again,
    while a second PR cannot be taken back.
    """
    try:
        return (fast_track_pr(port, n) is not None
                or any(FAST_TRACK_DONE in (c.get("body") or "") for c in port.list_comments(n)))
    except Exception:  # noqa: BLE001
        log.warning("could not tell whether %s/%s#%s has its fast-track PR", port.owner, port.repo, n,
                    exc_info=True)
        return True


def stalled_role(port: RepoPort, issue: dict[str, Any], labels: list[str],
                 runs: list[dict[str, Any]], epics: bool,
                 port_for: Callable[[str, str], RepoPort] | None,
                 now: dt.datetime) -> tuple[str, str] | None:
    """(role, state) to restart on an idle issue, or None. `runs` newest first."""
    if not runs or IN_PROGRESS in labels or "factory:blocked" in labels:
        return None
    if any(r.get("finished_at") is None for r in runs):
        return None  # a run is live
    states = [x for x in labels if x.startswith("factory:") and x not in (
        IN_PROGRESS, "factory:expedite", "factory:blocked")]
    if len(states) != 1:
        return None  # no state, or drift: a human's call
    state, last = states[0], runs[0]
    finished = as_utc(last.get("finished_at")) or now
    kind = run_kind(last)

    if kind == "waiting":
        # Never started: the issue is where the run found it. Try again now and
        # then; Compass's own restart when the token is saved is the fast path.
        starts = ROLE_STARTS.get(last["role"])
        if starts is not None and state not in starts:
            return None
        if now - finished < NEEDS_TOKEN_RETRY:
            return None
        return last["role"], state

    if kind in ("interrupted", "limit", "failed", "unavailable") and state in ROLE_STARTS.get(last["role"], ()):
        if kind == "limit" and now < limit_resets_at(last.get("error") or "", finished):
            return None
        # After a restart the event that started the run is replayed first;
        # the grace lets it go ahead, so the restart only fills a real gap.
        if kind != "limit" and now - finished < RETRY_AFTER:
            return None
        if kind == "failed" and consecutive_failures(runs) > MAX_RETRIES:
            return None
        if last["role"] == "fasttrack" and fast_track_delivered(port, issue["number"]):
            return None
        return last["role"], state

    # Deliberately None for an epic at factory:design-approved: its Dispatcher
    # re-runs on task events, not on a timer (FACTORY.md §4a, "The engines").
    nxt = expedited_next(state, epics)
    if (nxt and not nxt.startswith("gate:") and now - finished >= STALL_AFTER
            and is_expedited(port, issue, port_for)):
        if repeating(runs, nxt):
            # Its last runs here ended where they began: running it again
            # would only say the same thing (guards.repeating).
            report_repeat_stop(port, issue["number"], nxt)
            return None
        return nxt, state
    return None


STALE_MARKER_AFTER = dt.timedelta(minutes=10)


def stale_marker(runs: list[dict[str, Any]], now: dt.datetime) -> bool:
    """True when this engine ran the issue, nothing is live, and the last run ended a while ago.

    No runs here means another engine (Actions) may own the marker: leave it.
    """
    if not runs or any(r.get("finished_at") is None for r in runs):
        return False
    ended = max((as_utc(r.get("finished_at")) for r in runs), default=None)
    return ended is not None and now - ended > STALE_MARKER_AFTER


def consecutive_failures(runs: list[dict[str, Any]]) -> int:
    """Failures of the newest run's role since it last succeeded (newest first)."""
    fails = 0
    for r in runs:
        if r["role"] != runs[0]["role"] or run_kind(r) == "success":
            break
        fails += run_kind(r) == "failed"
    return fails


GAVE_UP_MARK = "<!-- factory-gave-up:{run} -->"
ROLE_WORD = {"implementer": "Implementer", "reviewer": "Reviewer", "qa": "QA",
             "release": "Release Manager", "planner": "Planner", "architect": "Architect",
             "dispatch": "Dispatcher", "intake": "Intake Analyst", "testplanner": "Test Planner",
             "fasttrack": "Fast-Track builder"}


def gave_up_on(labels: list[str], runs: list[dict[str, Any]]) -> str | None:
    """The role the sweep has stopped restarting on this issue, or None.

    The sweep restarts a failed role at most MAX_RETRIES times and then
    leaves it — which, said nowhere, looked like a factory that had simply
    gone quiet: people pressed Start and the same run failed the same way
    (beacon-api#202, 5–6 Nov 2026). This names the case so it can be said.
    """
    if not runs or IN_PROGRESS in labels or "factory:blocked" in labels:
        return None
    if any(r.get("finished_at") is None for r in runs):
        return None
    last = runs[0]
    states = [x for x in labels if x.startswith("factory:") and x not in (
        IN_PROGRESS, "factory:expedite", "factory:blocked")]
    if len(states) != 1 or states[0] not in ROLE_STARTS.get(last["role"], ()):
        return None
    if run_kind(last) != "failed" or consecutive_failures(runs) <= MAX_RETRIES:
        return None
    return last["role"]


def _how_it_ended(run: dict[str, Any]) -> str:
    error = run.get("error") or ""
    if error.startswith("Ran out of turns"):
        return "ran out of turns"
    if run.get("outcome") == "timeout":
        return "ran out of time"
    if error.startswith("Tests failed"):
        return "its tests were failing"
    return "failed"


def report_gave_up(port: RepoPort, n: int, role: str, runs: list[dict[str, Any]]) -> int:
    """Say on the issue that the factory stopped retrying, ask what to do,
    and hold the issue at factory:blocked until someone answers. Once per
    failed run: the mark names it."""
    mark = GAVE_UP_MARK.format(run=runs[0]["id"])
    try:
        if any(mark in (c.get("body") or "") for c in port.list_comments(n)):
            return 0
    except Exception:  # noqa: BLE001 - better silent than posted twice
        log.warning("could not read comments on %s/%s#%s", port.owner, port.repo, n, exc_info=True)
        return 0
    failed = []
    for r in runs:
        if r["role"] != role or run_kind(r) == "success":
            break
        if run_kind(r) == "failed":
            failed.append(r)
    endings: dict[str, int] = {}
    for r in failed:
        endings[_how_it_ended(r)] = endings.get(_how_it_ended(r), 0) + 1
    said = ", ".join(f"{k} ({v}×)" if v > 1 else k for k, v in endings.items())
    who = ROLE_WORD.get(role, role)
    body = (
        f"**The factory has stopped retrying the {who}.** Its last {len(failed)} runs on this "
        f"task ended without finishing: {said}. Another run the same way would most likely end "
        "the same way, so it is waiting for you.\n\n"
        "Whatever the last run did but could not push is kept, with its conversation, so a "
        "new run continues from where it stopped rather than starting over.\n\n"
        "**Questions for you:**\n"
        f"1. Should the {who} try again from where it stopped? Reply to let it.\n"
        "2. Is the task too big for one run? If so, split it, or say what it can leave out.\n\n"
        f"{mark}\n{AGENT_MARK}")
    try:
        port.create_comment(n, body)
        port.add_labels(n, ["factory:blocked"])
        log.info("gave up on %s for %s/%s#%s after %d failures", role, port.owner, port.repo,
                 n, len(failed))
        return 1
    except Exception:  # noqa: BLE001 - the next sweep tries again
        log.warning("could not report giving up on %s/%s#%s", port.owner, port.repo, n,
                    exc_info=True)
        return 0


def _queue_restart(ledger: Ledger, port: RepoPort, n: int, role: str, state: str,
                   run_id: str) -> int:
    payload = {
        "inputs": {"role": role, "issue_number": n, "expect_state": state},
        "sender": {"login": "factory-reconciler"},
        "repository": {"full_name": f"{port.owner}/{port.repo}",
                       "owner": {"login": port.owner}, "name": port.repo},
    }
    # Keyed on the run that left the issue idle, so every pass of the sweep
    # queues it once. A newer run, failed or not, is a new key.
    fresh = ledger.record_delivery(f"restart-{run_id}", "workflow_dispatch", payload)
    if fresh:
        log.info("queued %s restart on %s/%s#%s (idle at %s after run %s)",
                 role, port.owner, port.repo, n, state, run_id)
    return 1 if fresh else 0


def sweep_repo(port: RepoPort, ledger: Ledger,
               port_for: Callable[[str, str], RepoPort] | None = None) -> int:
    """Queue synthetic events for missed steps; returns how many were queued.

    `port_for` opens a port on any repo this engine is installed on. Only the
    expedite check needs it, and only for a cross-repo epic (FACTORY.md §7):
    a task in a sibling repo carries no marker of its own, so deciding whether
    it is expedited means reading an epic in another repo. Without it that
    read cannot happen and the task reads as un-expedited — which for every
    other sweep would be harmless, but here means the one state where a lost
    delivery is silent *and* terminal never gets swept at all.
    """
    queued = 0
    full = f"{port.owner}/{port.repo}"
    epics = RepoConfig(branches=parse_json_or_empty(
        port.get_file(".github/factory-branches.json"))).epics
    release_cfg = parse_json_or_empty(port.get_file(".github/factory-release.json"))
    now = dt.datetime.now(dt.UTC)
    for issue in port.list_issues(state="open"):
        if issue.get("pull_request") is not None:
            continue
        labels = [(l if isinstance(l, str) else l.get("name"))
                  for l in issue.get("labels", [])]
        n = issue["number"]
        runs = ledger.list_runs(repo=full, issue=n, limit=20)

        if IN_PROGRESS in labels and stale_marker(runs, now):
            # The marker outlived its run: clearing it failed at the end of
            # the run. Left on, it refuses every Approved on the issue.
            log.warning("clearing a stale %s on %s#%s", IN_PROGRESS, full, n)
            port.remove_label(n, IN_PROGRESS)
            labels = [l for l in labels if l != IN_PROGRESS]

        # A fast-lane fix whose checks were still running after its run
        # (FACTORY.md §5): merge it onto the integration branch once green.
        if (FAST_TRACK in labels and IN_PROGRESS not in labels and "factory:blocked" not in labels
                and any(x.get("role") == "fasttrack" and x.get("outcome") == "success" for x in runs)):
            try:
                merge_fast_track(port, n, release_cfg)
            except Exception:  # noqa: BLE001 - one PR must not stop the sweep
                log.warning("fast-track merge of %s#%s failed", full, n, exc_info=True)

        stalled = stalled_role(port, issue, labels, runs, epics, port_for, now)
        if stalled:
            # A waiting run's row is refreshed on each attempt rather than
            # replaced, so its key names the attempt as well as the row.
            key = runs[0]["id"]
            if runs[0].get("outcome") == NEEDS_TOKEN:
                finished = as_utc(runs[0].get("finished_at"))
                key = f"{key}-{int(finished.timestamp()) if finished else 0}"
            queued += _queue_restart(ledger, port, n, *stalled, run_id=key)
        elif (given_up := gave_up_on(labels, runs)):
            if given_up != "fasttrack" or not fast_track_delivered(port, n):
                report_gave_up(port, n, given_up, runs)
        elif not runs:
            for label, _role in PENDING_STEP.items():
                if label in labels:
                    queued += _queue_labeled(ledger, port, issue, label)
                    break
            else:
                for label in START_LABELS:
                    if label in labels:
                        queued += _queue_labeled(ledger, port, issue, label)
                        break
                else:
                    # Last, because it is the only one that has to read the
                    # epic to decide: an unexpedited factory:ready is waiting
                    # on a human by design and must never be swept.
                    if (EXPEDITED_READY in labels and IN_PROGRESS not in labels
                            and "factory:blocked" not in labels
                            and is_expedited(port, issue, port_for)):
                        queued += _queue_labeled(ledger, port, issue, EXPEDITED_READY)

        if RELEASE_APPROVED in labels and "factory:release" in labels:
            comments = port.list_comments(n)
            if not any(DISPATCH_MARK in (c.get("body") or "") for c in comments):
                queued += _queue_labeled(ledger, port, issue, RELEASE_APPROVED)
    if queued:
        log.info("reconcile %s: queued %d missed step(s)", full, queued)
    # Simulated cases (FACTORY.md §4b): the simulated run's verdicts for the integration branch's
    # head, in case its status event was missed or never subscribed. Recorded once per run.
    try:
        sim_results.record(port, port_for=port_for)
    except Exception:  # noqa: BLE001 - one repo's result must not stop the sweep
        log.warning("recording the simulated run of %s failed", full, exc_info=True)
    return queued


def _queue_labeled(ledger: Ledger, port: RepoPort, issue: dict, label: str) -> int:
    payload = {
        "action": "labeled",
        "issue": issue,
        "label": {"name": label},
        "sender": {"login": "factory-reconciler"},
        "repository": {"full_name": f"{port.owner}/{port.repo}",
                       "owner": {"login": port.owner}, "name": port.repo},
    }
    # A deterministic guid per (issue, label, current label set) would suppress
    # legitimate re-sweeps after state moved on; a fresh guid is safe because
    # the router itself is idempotent for these events.
    fresh = ledger.record_delivery(f"reconcile-{uuid.uuid4()}", "issues", payload)
    return 1 if fresh else 0
