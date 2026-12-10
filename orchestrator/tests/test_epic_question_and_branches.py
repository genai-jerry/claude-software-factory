"""Two ways a cross-repo epic stalled on 6 Dec 2026 (beacon-api#1190).

A. The Dispatcher asked the person a question on the epic and left it
   unblocked, so the reply restarted nothing. A Dispatcher question now holds
   the epic at `factory:blocked` (guards.block_on_questions), and the reply
   resumes the Dispatcher.
B. A sibling repo (beacon-voice) had no `factory/epic-<n>`, so its task's PR
   went to the integration branch, which merges only at gate GS — while GS
   waited for that task to be on its epic branch. The engine now makes sure
   every affected repo whose policy wants epic branches has one, at gate G2
   and again before the Dispatcher runs.
"""

from __future__ import annotations

import json
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

from factory_orchestrator.config import load_config
from factory_orchestrator.graph import Engine, Processor, build_graph
from factory_orchestrator.guards import block_on_questions
from factory_orchestrator.ledger import Ledger
from factory_orchestrator.next_step import asks_for_answers
from factory_orchestrator.router import RepoConfig, Router

from .fake_repo import FakeRepo
from .test_config import BASE
from .test_graph import (
    APPROVERS,
    ConfiguredRepo,
    FakeApp,
    FakeCredentials,
    ScriptedRunner,
    graph_with,
    issue,
)

EPICS_ON = {"staging": "staging", "required": True, "auto_create": True, "epics": True}
AGENT = "<!-- factory-agent -->"
QUESTION = ("**The last task cannot start: it waits on the call scripts, whose PR targets "
            "staging.**\n\n**Questions for you:**\n"
            "1. Merge the call scripts into staging now, or drop the dependency?\n\n" + AGENT)
SUMMARY = ("**2 tasks can start; 1 waits on them.**\n- Waiting: the endpoint.\n"
           "Is anything else needed? Nothing.\n\n" + AGENT)


# -- A. a Dispatcher question blocks the epic ---------------------------------

def _epic(labels=("factory:design-approved", "factory:expedite"), comments=()):
    return FakeRepo({5: issue(5, "Epic", list(labels))}, {5: [dict(c) for c in comments]})


def test_only_an_explicit_question_list_counts():
    assert asks_for_answers(QUESTION)
    assert not asks_for_answers(SUMMARY)
    assert not asks_for_answers("**Questions for you:**\n\nnothing listed")


def test_a_dispatcher_question_blocks_the_epic():
    w = _epic()
    w.create_comment(5, QUESTION)
    assert block_on_questions(w, 5, "dispatch", before_comments=0)
    assert "factory:blocked" in w.labels_of(5)
    assert "factory:design-approved" in w.labels_of(5)


def test_a_summary_without_questions_does_not_block():
    w = _epic()
    w.create_comment(5, SUMMARY)
    assert not block_on_questions(w, 5, "dispatch", before_comments=0)
    assert "factory:blocked" not in w.labels_of(5)


def test_an_older_question_is_not_this_runs_question():
    w = _epic(comments=[{"body": QUESTION}])
    w.create_comment(5, SUMMARY)
    assert not block_on_questions(w, 5, "dispatch", before_comments=1)


def test_only_the_dispatcher_on_a_design_approved_epic():
    w = _epic(labels=("factory:in-staging",))
    w.create_comment(5, QUESTION)
    assert not block_on_questions(w, 5, "dispatch", before_comments=0)  # no resume there
    w = _epic()
    w.create_comment(5, QUESTION)
    assert not block_on_questions(w, 5, "reviewer", before_comments=0)
    assert "factory:blocked" not in w.labels_of(5)


def test_a_dispatch_run_that_asks_ends_blocked_and_the_reply_resumes_it(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:design-approved", "factory:expedite"])})
    graph, engine, ledger, runner = graph_with(
        tmp_path, world, {"dispatch": lambda w, n: w.create_comment(n, QUESTION)})
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "dispatch", "issue_number": "5"},
        "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["dispatch"]
    assert "factory:blocked" in world.labels_of(5)
    assert ledger.list_runs(repo="o/r", issue=5)[0]["outcome"] == "success"

    r = Router(world, RepoConfig(approvers=APPROVERS)).route("issue_comment", {
        "action": "created", "issue": world.issues[5],
        "repository": {"default_branch": "main"},
        "comment": {"body": "Merge it into staging now.",
                    "user": {"login": "boss", "type": "User"}, "author_association": "OWNER"}})
    assert r.role == "dispatch"
    assert "factory:blocked" not in world.labels_of(5)


# -- B. the epic branch in every affected repo --------------------------------

class Policy(FakeRepo):
    files: dict = {}

    def get_file(self, path, ref=None):
        return self.files.get(path)


class EpicsRepo(Policy):
    files = {".github/factory-branches.json": json.dumps(EPICS_ON)}


def _task(n, epic_repo="acme/api", labels=(), number=5):
    return {"number": n, "title": f"task({number}): call scripts",
            "body": f"Part of {epic_repo}#{number}", "state": "open",
            "user": {"type": "Bot"}, "milestone": None,
            "labels": [{"name": x} for x in labels]}


def _estate(voice_cls=EpicsRepo, voice_issues=None):
    api = EpicsRepo({5: issue(5, "Epic", ["factory:design-ready"])}, owner="acme", repo="api")
    api.open_prs["acme:factory/5-design"] = [{"number": 9, "base": {"ref": "main"}}]
    voice = voice_cls(voice_issues if voice_issues is not None else {44: _task(44)},
                      owner="acme", repo="voice")
    ports = {"acme/api": api, "acme/voice": voice}
    router = Router(api, RepoConfig(approvers=APPROVERS, branches=EPICS_ON),
                    port_for=lambda o, n: ports[f"{o}/{n}"], estate=("acme/api", "acme/voice"))
    return api, voice, router


def _approve(api):
    return ("issue_comment", {
        "action": "created", "issue": api.issues[5],
        "repository": {"default_branch": "main"},
        "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                    "author_association": "OWNER"}})


def test_g2_cuts_the_epic_branch_in_a_sibling_repo_with_only_tasks():
    # beacon-voice: a task, no design PR of its own, and no epic branch.
    api, voice, router = _estate()
    r = router.route(*_approve(api))
    assert r.role == "dispatch"
    assert "factory/epic-5" in api.branches
    assert "factory/epic-5" in voice.branches


def test_g2_leaves_a_sibling_without_the_policy_alone():
    api, voice, router = _estate(voice_cls=Policy)
    router.route(*_approve(api))
    assert "factory/epic-5" not in voice.branches


def test_g2_leaves_a_sibling_the_epic_does_not_touch_alone():
    # task(5) over there belongs to some other repo's epic #5.
    api, voice, router = _estate(voice_issues={44: _task(44, epic_repo="acme/other")})
    router.route(*_approve(api))
    assert "factory/epic-5" not in voice.branches


def test_g2_moves_a_sibling_design_pr_onto_the_new_branch():
    api, voice, router = _estate(voice_issues={})
    voice.open_prs["acme:factory/5-design"] = [
        {"number": 70, "base": {"ref": "staging"}, "body": "Links: epic acme/api#5"}]
    router.route(*_approve(api))
    assert "factory/epic-5" in voice.branches
    assert voice.merged_bases[70] == "factory/epic-5"


def test_g2_still_approves_when_a_sibling_refuses_the_branch():
    class Refuses(EpicsRepo):
        def create_branch(self, name, from_branch):
            raise RuntimeError("protected name")

    api, voice, router = _estate(voice_cls=Refuses)
    r = router.route(*_approve(api))
    assert r.role == "dispatch"
    assert "factory/epic-5" not in voice.branches


def test_before_dispatch_a_sibling_gets_its_branch_while_no_task_has_started():
    api, voice, router = _estate(voice_issues={44: _task(44, labels=["factory:ready"])})
    assert router.ensure_sibling_epic_branches(5) == ["acme/voice"]
    assert "factory/epic-5" in voice.branches


def test_before_dispatch_a_started_task_keeps_its_routing():
    # Built against staging already: a branch cut now would strand it (§6b).
    api, voice, router = _estate(voice_issues={
        44: _task(44, labels=["factory:in-review"]), 46: _task(46)})
    assert router.ensure_sibling_epic_branches(5) == []
    assert "factory/epic-5" not in voice.branches


def test_a_dispatch_run_makes_sure_of_the_sibling_branch_first(tmp_path):
    class Home(ConfiguredRepo):
        files = {**ConfiguredRepo.files,
                 ".github/factory-branches.json": json.dumps(EPICS_ON)}

    api = Home({5: issue(5, "Epic", ["factory:design-approved"])}, owner="acme", repo="api")
    voice = EpicsRepo({44: _task(44)}, owner="acme", repo="voice")
    ports = {"acme/api": api, "acme/voice": voice}
    seen = {}

    class Runner(ScriptedRunner):
        def run(self, **kw):
            seen["voice_branch"] = "factory/epic-5" in voice.branches
            return super().run(**kw)

    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/l.db",
                       "CLAIMED_REPOS": "acme/api,acme/voice"})
    engine = Engine(cfg, Ledger(cfg.database_url), FakeApp(api),
                    Runner(api, {"dispatch": lambda w, n: w.create_comment(n, SUMMARY)}),
                    probe=lambda m: True, transcript_dir=str(tmp_path / "tr"),
                    port_factory=lambda o, r: ports[f"{o}/{r}"],
                    credentials=FakeCredentials())
    (tmp_path / "tr").mkdir(exist_ok=True)
    graph = build_graph(engine, checkpointer=SqliteSaver(
        sqlite3.connect(":memory:", check_same_thread=False)))
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "dispatch", "issue_number": "5"},
        "repository": {"full_name": "acme/api"}})
    assert seen == {"voice_branch": True}
    assert "factory:blocked" not in api.labels_of(5)
