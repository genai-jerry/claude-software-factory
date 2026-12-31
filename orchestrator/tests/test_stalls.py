"""Idle issues the reconciler restarts (reconcile.stalled_role) and the
restart's own stand-down when the issue moved on (Router, expect_state)."""

from __future__ import annotations

import datetime as dt

from factory_orchestrator.reconcile import (
    limit_resets_at,
    stalled_role,
    sweep_repo,
    usage_limit_error,
)
from factory_orchestrator.router import RepoConfig, Router

from .test_graph import APPROVERS, ConfiguredRepo, issue
from .test_reconcile import make_ledger

NOW = dt.datetime(2026, 10, 30, 15, 0, tzinfo=dt.UTC)
INTERRUPTED = "Interrupted: the orchestrator restarted while this run was in progress."
LIMIT = usage_limit_error("You've hit your session limit · resets 2:50pm (UTC)")


def run(role, outcome="success", error=None, mins_ago=60, rid=None):
    return {"id": rid or f"{role}-{mins_ago}", "role": role, "outcome": outcome,
            "error": error, "finished_at": NOW - dt.timedelta(minutes=mins_ago)}


class Expedited(ConfiguredRepo):
    """Epic #5 is expedited; its tasks find it through `task(5)`."""


def world(task_labels, epic_labels=("factory:design-approved", "factory:expedite")):
    return Expedited({5: issue(5, "Epic", list(epic_labels)),
                      14: issue(14, "task(5): retry reads", list(task_labels))})


def stalled(w, runs, epics=True):
    i = w.issues[14]
    return stalled_role(w, i, w.labels_of(14), runs, epics, None, NOW)


def test_usage_limit_is_named_and_its_reset_read():
    assert "Claude usage limit reached" in LIMIT and "resets 2:50pm (UTC)" in LIMIT
    assert usage_limit_error("Claude exited 1.") is None
    finished = dt.datetime(2026, 10, 30, 14, 43, tzinfo=dt.UTC)
    assert limit_resets_at(LIMIT, finished) == finished.replace(hour=14, minute=50)
    late = dt.datetime(2026, 10, 30, 23, 0, tzinfo=dt.UTC)
    assert limit_resets_at(LIMIT, late).day == 31


def test_an_interrupted_qa_is_restarted_after_the_grace():
    # beacon-api#63: QA cut off by a restart, then nothing for hours.
    w = world(["factory:in-test"])
    assert stalled(w, [run("qa", "error", INTERRUPTED, mins_ago=30)]) == ("qa", "factory:in-test")
    assert stalled(w, [run("qa", "error", INTERRUPTED, mins_ago=2)]) is None


def test_a_usage_limit_waits_for_the_reset():
    w = world(["factory:in-review"])
    before = [run("reviewer", "error", LIMIT, mins_ago=20)]   # finished 14:40, resets 14:50
    assert stalled(w, before) == ("reviewer", "factory:in-review")
    not_yet = [{**before[0], "finished_at": NOW.replace(hour=14, minute=45)}]
    assert stalled_role(w, w.issues[14], w.labels_of(14), not_yet, True, None,
                        NOW.replace(hour=14, minute=48)) is None


def test_genuine_failures_retry_twice_then_wait_for_a_human():
    w = world(["factory:in-test"])
    two = [run("qa", "error", "Claude exited 1.", 30, "b"),
           run("qa", "error", "Claude exited 1.", 60, "a")]
    assert stalled(w, two) == ("qa", "factory:in-test")
    three = [run("qa", "error", "Claude exited 1.", 15, "c"), *two]
    assert stalled(w, three) is None


def test_an_expedited_task_past_ready_is_started():
    # beacon-connectors#14: in review for ten hours, no reviewer ever ran.
    w = world(["factory:in-review"])
    assert stalled(w, [run("implementer", mins_ago=600)]) == ("reviewer", "factory:in-review")
    assert stalled(w, [run("implementer", mins_ago=5)]) is None  # chain may still be moving


def test_ready_to_ship_ships_only_onto_an_epic_branch():
    w = world(["factory:ready-to-ship"])
    assert stalled(w, [run("qa")]) == ("release", "factory:ready-to-ship")
    assert stalled(w, [run("qa")], epics=False) is None


def test_nothing_is_restarted_that_a_human_owns():
    assert stalled(world(["factory:in-review"], ["factory:design-approved"]),
                   [run("implementer", mins_ago=600)]) is None          # not expedited
    assert stalled(world(["factory:in-test", "factory:blocked"]),
                   [run("qa", "error", INTERRUPTED)]) is None
    assert stalled(world(["factory:in-test", "factory:in-progress"]),
                   [run("qa", "error", INTERRUPTED)]) is None
    live = [{**run("qa"), "finished_at": None}]
    assert stalled(world(["factory:in-test"]), live) is None
    assert stalled(world(["factory:in-test"]), []) is None


def test_a_failed_run_that_moved_the_issue_is_not_repeated():
    # The reviewer flipped the label, then died: re-running it would review twice.
    w = world(["factory:in-test"], ["factory:design-approved"])
    assert stalled(w, [run("reviewer", "error", INTERRUPTED)]) is None


def test_the_sweep_queues_one_restart_per_stalled_run(tmp_path):
    w = world(["factory:in-test"])
    ledger = make_ledger(tmp_path)
    ledger.finish_run(ledger.start_run(repo="o/r", issue=5, role="dispatch", trigger="t"),
                      outcome="success")
    rid = ledger.start_run(repo="o/r", issue=14, role="qa", trigger="t")
    ledger.finish_run(rid, outcome="error", error=INTERRUPTED)
    with ledger.engine.begin() as cx:  # pretend it all ended half an hour ago
        from factory_orchestrator.ledger import runs
        cx.execute(runs.update().values(
            finished_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=30)))
    assert sweep_repo(w, ledger) == 1
    assert sweep_repo(w, ledger) == 0
    [d] = ledger.claim_pending()
    assert d["event"] == "workflow_dispatch"
    assert d["payload"]["inputs"] == {"role": "qa", "issue_number": 14,
                                      "expect_state": "factory:in-test"}


def _dispatch(w, expect):
    return Router(w, RepoConfig(approvers=APPROVERS)).route("workflow_dispatch", {
        "inputs": {"role": "qa", "issue_number": 14, "expect_state": expect},
        "repository": {"full_name": "o/r"}})


def test_a_restart_stands_down_when_the_issue_moved_on():
    assert _dispatch(world(["factory:in-test"]), "factory:in-test").role == "qa"
    assert _dispatch(world(["factory:ready-to-ship"]), "factory:in-test").role == "none"
    assert _dispatch(world(["factory:in-test", "factory:in-progress"]),
                     "factory:in-test").role == "none"
    w = world(["factory:in-test"])
    assert Router(w, RepoConfig(approvers=APPROVERS)).route("workflow_dispatch", {
        "inputs": {"role": "qa", "issue_number": 14},
        "repository": {"full_name": "o/r"}}).role == "qa"  # an operator's dispatch: unchanged




def test_an_expedited_epic_whose_dispatcher_succeeded_is_not_restarted():
    # beacon-api#1190, 6 Dec 2026: the epic sat at factory:design-approved
    # for four hours after a Dispatcher run that asked a question and
    # succeeded. By design the sweep does not restart it: the expedite map
    # has no row for design-approved (the work is on the tasks, FACTORY.md
    # §4a), the Dispatcher re-runs on task events instead, and it is exempt
    # from the repeat guard, so a restart here would re-run it every
    # STALL_AFTER for as long as any epic is being built. A question holds
    # the epic at factory:blocked instead (guards.block_on_questions), and
    # the reply resumes the Dispatcher.
    w = world(["factory:in-review"])
    epic = w.issues[5]
    runs = [run("dispatch", mins_ago=240, rid="d2"), run("dispatch", mins_ago=300, rid="d1")]
    assert stalled_role(w, epic, w.labels_of(5), runs, True, None, NOW) is None
    # A Dispatcher that failed outright is still restarted.
    failed = [run("dispatch", "error", "Claude exited 1.", mins_ago=30)]
    assert stalled_role(w, epic, w.labels_of(5), failed, True, None, NOW) == (
        "dispatch", "factory:design-approved")


# ---------------------------------------------------------------- the fast lane
TIMEOUT = "Role 'fasttrack' exceeded the 2700s wall clock."


def fast(labels=("factory:fast-track",)):
    return ConfiguredRepo({15: issue(15, "Make the booking test stable", list(labels))})


def fast_stalled(w, runs):
    return stalled_role(w, w.issues[15], w.labels_of(15), runs, False, None, NOW)


def test_a_fast_track_run_that_timed_out_is_started_again():
    # beacon-api, 28 Dec 2026: two fixes hit the clock and sat for two days.
    late = [run("fasttrack", "timeout", TIMEOUT, mins_ago=30)]
    assert fast_stalled(fast(), late) == ("fasttrack", "factory:fast-track")
    assert fast_stalled(fast(), [run("fasttrack", "timeout", TIMEOUT, mins_ago=2)]) is None
    assert fast_stalled(fast(), [run("fasttrack")]) is None                    # it succeeded
    assert fast_stalled(fast(()), late) is None                                # label taken off
    assert fast_stalled(fast(("factory:fast-track", "factory:blocked")), late) is None


def test_a_fast_track_run_that_opened_its_pr_is_not_repeated():
    late = [run("fasttrack", "timeout", TIMEOUT, mins_ago=30)]
    said = fast()
    said.create_comment(15, "Opened a PR\n<!-- factory-fast-track-done -->")
    assert fast_stalled(said, late) is None
    opened = fast()
    opened.list_pulls = lambda: [{"number": 16, "head": {"ref": "factory/15-stable"}, "body": "Closes #15"}]
    assert fast_stalled(opened, late) is None
    unreadable = fast()

    def down():
        raise RuntimeError("GitHub is down")
    unreadable.list_pulls = down
    assert fast_stalled(unreadable, late) is None


def _fast_ledger(tmp_path, times):
    from factory_orchestrator.ledger import runs
    ledger = make_ledger(tmp_path)
    for _ in range(times):
        ledger.finish_run(ledger.start_run(repo="o/r", issue=15, role="fasttrack", trigger="t"),
                          outcome="timeout", error=TIMEOUT)
    with ledger.engine.begin() as cx:
        cx.execute(runs.update().values(finished_at=dt.datetime.now(dt.UTC) - dt.timedelta(minutes=30)))
    return ledger


def test_the_sweep_restarts_a_timed_out_fast_track_once_per_run(tmp_path):
    w, ledger = fast(), _fast_ledger(tmp_path, 1)
    assert sweep_repo(w, ledger) == 1
    assert sweep_repo(w, ledger) == 0
    [d] = ledger.claim_pending()
    assert d["payload"]["inputs"] == {"role": "fasttrack", "issue_number": 15,
                                      "expect_state": "factory:fast-track"}


def test_after_three_failures_the_fast_lane_asks_a_person(tmp_path):
    w, ledger = fast(), _fast_ledger(tmp_path, 3)
    assert sweep_repo(w, ledger) == 0
    [body] = [c["body"] for c in w.comments[15]]
    assert "stopped retrying the Fast-Track builder" in body and "ran out of time (3×)" in body
    assert "factory:blocked" in w.labels_of(15)


def _reply(w, assoc="MEMBER"):
    return Router(w, RepoConfig()).route("issue_comment", {
        "issue": w.issues[15], "repository": {"full_name": "o/r"},
        "comment": {"body": "Yes, try again", "author_association": assoc,
                    "user": {"login": "someone", "type": "User"}}})


def test_a_reply_on_a_held_fast_track_starts_it_again():
    held = ("factory:fast-track", "factory:blocked")
    w = fast(held)
    assert _reply(w).role == "fasttrack"
    assert "factory:blocked" not in w.labels_of(15)
    outsider = fast(held)
    assert _reply(outsider, "NONE").role == "none"
    assert "factory:blocked" in outsider.labels_of(15)
    done = fast(held)
    done.create_comment(15, "<!-- factory-fast-track-done -->")
    assert _reply(done).role == "none"
