"""End-to-end graph tests with a stubbed role runner against the fake repo."""

import json
import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver

from factory_orchestrator.config import load_config
from factory_orchestrator.credentials import Credential
from factory_orchestrator.graph import Engine, Processor, build_graph
from factory_orchestrator.ledger import Ledger
from factory_orchestrator.role_runner import RoleOutcome

from .fake_repo import FakeRepo
from .test_config import BASE

APPROVERS = {"release_scope": ["boss"], "spec": ["boss"],
             "design": ["boss"], "implementation": ["boss"]}


class ConfiguredRepo(FakeRepo):
    """FakeRepo with factory config files and an orchestrator claim."""

    files = {
        ".github/factory-orchestrator.json": json.dumps({"engine": "langgraph"}),
        ".github/factory-approvers.json": json.dumps(APPROVERS),
    }

    def get_file(self, path, ref=None):
        return self.files.get(path)


class FakeApp:
    def __init__(self, world):
        self.world = world
        self.console = None
        self.mints = []

    def installation_token(self, owner, repo, *, min_remaining=120.0, force_refresh=False):
        # Records what each caller asked for so the tests can assert that a
        # token is obtained at the point of use, not carried across a run.
        self.mints.append({"repo": f"{owner}/{repo}", "min_remaining": min_remaining,
                           "force_refresh": force_refresh})
        return "ghs_test"

    def cache_token(self, owner, repo, token, *, expires_at=None):
        self.cached = (owner, repo, token, expires_at)

    def invalidate(self, owner, repo):
        pass

    def repo_client(self, owner, repo):
        return self.world


class FakeCredentials:
    """Compass's credential endpoint: the owner's own token for every run, unless
    a test sets `wait` (a 409's NeedsToken) or `down` (Compass unreachable)."""

    def __init__(self, token="sk-ant-oat01-owner-token"):
        self.token = token
        self.wait = None
        self.down = None
        self.asked = []

    def for_issue(self, owner, repo, issue):
        self.asked.append(f"{owner}/{repo}#{issue}")
        if self.wait is not None:
            raise self.wait
        if self.down is not None:
            raise self.down
        return Credential(env={"CLAUDE_CODE_OAUTH_TOKEN": self.token},
                          user={"login": "owner", "name": "Owner"})

    def for_ask(self, ask_id, **_):
        return Credential(env={"CLAUDE_CODE_OAUTH_TOKEN": self.token})


class ScriptedRunner:
    """Stands in for headless Claude Code: role behaviours as functions."""

    def __init__(self, world, behaviours):
        self.world = world
        self.behaviours = behaviours
        self.calls = []

    def run(self, *, owner, repo, role, issue, model, github_token, **_):
        self.calls.append({"role": role, "issue": issue, "model": model,
                           "attachments": _.get("attachment_issues"),
                           "agent_env": _.get("agent_env")})
        behave = self.behaviours.get(role)
        if behave:
            behave(self.world, issue)
        return RoleOutcome(status="success", transcript=f"ran {role} on #{issue}", exit_code=0)


def make_engine(tmp_path, world, behaviours):
    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/l.db"})
    ledger = Ledger(cfg.database_url)
    runner = ScriptedRunner(world, behaviours)
    engine = Engine(cfg, ledger, FakeApp(world), runner, probe=lambda m: True,
                    transcript_dir=str(tmp_path / "tr"),
                    port_factory=lambda o, r: world, credentials=FakeCredentials())
    (tmp_path / "tr").mkdir(exist_ok=True)
    return engine, ledger, runner


def graph_with(tmp_path, world, behaviours):
    engine, ledger, runner = make_engine(tmp_path, world, behaviours)
    saver = SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False))
    return build_graph(engine, checkpointer=saver), engine, ledger, runner


def issue(n, title, labels, **kw):
    return {"number": n, "title": title, "labels": [{"name": x} for x in labels],
            "user": {"type": kw.get("user", "User")}, "state": "open",
            "milestone": kw.get("milestone")}


def flip(world, n, frm, to):
    world.remove_label(n, frm)
    world.add_labels(n, [to])
    world.create_comment(n, f"moved to {to}\n\n<!-- factory-agent -->")


def test_intake_run_moves_issue_and_checkpoints(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, ledger, runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    payload = {"action": "opened", "issue": world.issues[5],
               "repository": {"full_name": "o/r"}}
    cfgc = {"configurable": {"thread_id": "o/r#5"}}
    Processor(engine, graph)("issues", payload)
    assert "factory:spec-ready" in world.labels_of(5)
    assert "factory:in-progress" not in world.labels_of(5)
    assert [c["role"] for c in runner.calls] == ["intake"]
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert len(runs) == 1 and runs[0]["outcome"] == "success"
    bodies = [c["body"] for c in world.comments.get(5, [])]
    assert any("is running" in b and f"/runs/{runs[0]['id']}" in b for b in bodies)
    state = graph.get_state(cfgc)
    assert state.values["completed"][0]["status"] == "success"
    events = (engine.transcript_dir / f"{runs[0]['id']}.events.jsonl").read_text()
    assert "resolving model" in events
    assert "starting" in events
    assert "finished" in events


def test_claim_refusal_drops_event(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    world.files = {**ConfiguredRepo.files,
                   ".github/factory-orchestrator.json": json.dumps({"engine": "github-actions"})}
    graph, engine, ledger, runner = graph_with(tmp_path, world, {})
    Processor(engine, graph)("issues", {"action": "opened", "issue": world.issues[5],
                                        "repository": {"full_name": "o/r"}})
    assert runner.calls == []
    assert "factory:intake" not in world.labels_of(5)


def test_planner_chains_architect(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        "architect": lambda w, n: flip(w, n, "factory:planned", "factory:design-ready"),
    })
    payload = {"action": "created", "issue": world.issues[5],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert [c["role"] for c in runner.calls] == ["planner", "architect"]
    assert "factory:design-ready" in world.labels_of(5)


def test_planner_not_reaching_planned_does_not_chain(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        # planner blocks instead of planning
        "planner": lambda w, n: (w.add_labels(n, ["factory:blocked"]),
                                 w.create_comment(n, "stuck\n\n<!-- factory-agent -->")),
    })
    payload = {"action": "created", "issue": world.issues[5],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert [c["role"] for c in runner.calls] == ["planner"]


def test_g0_release_fans_out_intakes(tmp_path):
    ms = {"number": 7, "title": "v0.4", "html_url": "u"}
    world = ConfiguredRepo({
        1: issue(1, "release(7): v0.4", ["factory:release", "factory:release-ready"],
                 user="Bot", milestone=ms),
        5: issue(5, "A", ["factory:backlog"], milestone=ms),
        6: issue(6, "B", ["factory:backlog"], milestone=ms),
    })
    graph, engine, ledger, runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    payload = {"action": "created", "issue": world.issues[1],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert sorted(c["issue"] for c in runner.calls) == [5, 6]
    assert all(c["role"] == "intake" for c in runner.calls)
    assert "factory:spec-ready" in world.labels_of(5)
    assert "factory:spec-ready" in world.labels_of(6)
    receipt = [c["body"] for c in world.comments[1]]
    assert any("factory-release-dispatched" in b for b in receipt)
    # a second identical event must not fan out twice (dispatch receipt)
    Processor(engine, graph)("issue_comment", payload)
    assert len(runner.calls) == 2


def test_silent_role_is_failed_and_reported(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {})  # intake does nothing
    Processor(engine, graph)("issues", {"action": "opened", "issue": world.issues[5],
                                        "repository": {"full_name": "o/r"}})
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert runs and runs[0]["outcome"] == "no_op"
    assert "changed nothing" in (runs[0]["error"] or "")
    bodies = [c["body"] for c in world.comments.get(5, [])]
    assert any("run failed" in b and f"/runs/{runs[0]['id']}" in b for b in bodies)
    assert any("changed nothing" in b for b in bodies)
    assert "factory:in-progress" not in world.labels_of(5)
    log = (tmp_path / "tr" / f"{runs[0]['id']}.log").read_text()
    assert log.startswith(runs[0]["error"])


def test_boots_identically_with_langsmith_env(tmp_path, monkeypatch):
    # LangSmith is env-only wiring: setting the variables must not change
    # behaviour when the endpoint is unreachable, and unsetting them is the
    # same code path.
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGSMITH_API_KEY", "ls-test")
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, ledger, runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    Processor(engine, graph)("issues", {"action": "opened", "issue": world.issues[5],
                                        "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["intake"]


def test_model_exhaustion_fails_run(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    engine, ledger, runner = make_engine(tmp_path, world, {})
    engine.probe = lambda m: False
    graph = build_graph(engine)
    Processor(engine, graph)("issues", {"action": "opened", "issue": world.issues[5],
                                        "repository": {"full_name": "o/r"}})
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert runs and runs[0]["outcome"] == "error"
    assert "preference chain" in runs[0]["error"]
    assert runner.calls == []
    assert "factory:in-progress" not in world.labels_of(5)


def test_role_does_not_start_without_a_compass_to_name_its_credential(tmp_path):
    """No Compass, no credential: the org token in the env is never a fallback."""
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    cfg = load_config({**BASE, "CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-org",
                       "DATABASE_URL": f"sqlite:///{tmp_path}/l.db"})
    ledger = Ledger(cfg.database_url)
    runner = ScriptedRunner(world, {})
    engine = Engine(cfg, ledger, FakeApp(world), runner, probe=lambda m: True,
                    transcript_dir=str(tmp_path / "tr"),
                    port_factory=lambda o, r: world)  # no credentials source
    (tmp_path / "tr").mkdir(exist_ok=True)
    Processor(engine, build_graph(engine))(
        "issues", {"action": "opened", "issue": world.issues[5],
                   "repository": {"full_name": "o/r"}})
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert runs and runs[0]["outcome"] == "error"
    assert (runs[0]["error"] or "").startswith("Could not get a Claude credential from Compass")
    assert runner.calls == []
    assert "factory:in-progress" not in world.labels_of(5)


# ------------------------------------------------------- token freshness
def test_role_token_must_outlive_the_role_and_guards_get_their_own(tmp_path):
    """Run 3c2bf884 spent 45 minutes and then 401'd on GET /issues/227.

    Two separate asks, because they happen 45 minutes apart: the token handed
    to the agent has to cover the whole wall clock (it is baked into the
    clone URL and the subprocess environment and cannot be replaced), and the
    guard reads that close the run ask again once the role is done.
    """
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, _ledger, _runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    Processor(engine, graph)("issues", {
        "action": "opened", "issue": world.issues[5], "repository": {"full_name": "o/r"}})

    asks = [m["min_remaining"] for m in engine.app.mints]
    assert asks[0] >= engine.cfg.role_timeout_seconds, (
        "the role's own token must cover its full wall clock")
    assert len(asks) >= 2, "the closing guard reads must ask for a token of their own"
    assert asks[1] < asks[0], "guards need less life than the role, but must still ask"


def test_dispatch_refresh_details_reach_the_token_source(tmp_path):
    """console_url and installation_id survive the queue, or a placeholder
    deployment has no way to replace a token that ages out."""
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, _ledger, _runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    registered = []
    engine.app.console = type("C", (), {
        "register": lambda _s, o, r, url, inst: registered.append((o, r, url, inst))})()
    Processor(engine, graph)("issues", {
        "action": "opened", "issue": world.issues[5], "repository": {"full_name": "o/r"},
        "inputs": {"github_token": "ghs_console", "console_url": "https://console.example",
                   "installation_id": 4242},
    })
    assert registered == [("o", "r", "https://console.example", 4242)]
    # ...and the token was adopted with whatever expiry the Console stated.
    assert engine.app.cached[2] == "ghs_console"


def test_a_dispatch_token_expiry_is_carried_not_guessed(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    graph, engine, _ledger, _runner = graph_with(
        tmp_path, world, {"intake": lambda w, n: flip(w, n, "factory:intake", "factory:spec-ready")})
    Processor(engine, graph)("issues", {
        "action": "opened", "issue": world.issues[5], "repository": {"full_name": "o/r"},
        "inputs": {"github_token": "ghs_console",
                   "github_token_expires_at": "2026-08-29T09:05:01Z"},
    })
    assert engine.app.cached[3] == "2026-08-29T09:05:01Z"


# -- a cross-repo epic's expedite fan-out -------------------------------------

class MultiRepoRunner(ScriptedRunner):
    """Records the repo each role ran against, which is the whole question here."""

    def run(self, *, owner, repo, role, issue, model, github_token, **_):
        self.calls.append({"role": role, "issue": issue, "model": model,
                           "repo": f"{owner}/{repo}"})
        return RoleOutcome(status="success", transcript=f"ran {role}", exit_code=0)


def test_expediting_a_cross_repo_epic_starts_every_repos_parked_tasks(tmp_path):
    """The reported stall: tasks in a sibling repo stayed at `factory:ready`.

    Both tasks are #8 on purpose — one per repo. A per-issue repo keyed by
    number would collapse them and run one task twice in one repo.
    """
    approvers = {**APPROVERS, "expedite": ["boss"]}

    class Repo(ConfiguredRepo):
        files = {".github/factory-orchestrator.json": json.dumps({"engine": "langgraph"}),
                 ".github/factory-approvers.json": json.dumps(approvers)}

    backend = Repo({5: issue(5, "Epic", ["factory:design-approved"]),
                    8: issue(8, "task(5) the API", ["factory:ready"], user="Bot")},
                   {}, owner="o", repo="backend")
    ui = Repo({8: {"number": 8, "title": "task(5) the screen",
                   "body": "Part of o/backend#5",
                   "labels": [{"name": "factory:ready"}],
                   "user": {"type": "Bot"}, "state": "open", "milestone": None}},
              {}, owner="o", repo="ui")
    ports = {"o/backend": backend, "o/ui": ui}

    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/l.db",
                       "CLAIMED_REPOS": "o/backend,o/ui"})
    ledger = Ledger(cfg.database_url)
    runner = MultiRepoRunner(backend, {})
    engine = Engine(cfg, ledger, FakeApp(backend), runner, probe=lambda m: True,
                    transcript_dir=str(tmp_path / "tr"),
                    port_factory=lambda o, r: ports[f"{o}/{r}"],
                    credentials=FakeCredentials())
    (tmp_path / "tr").mkdir(exist_ok=True)
    saver = SqliteSaver(sqlite3.connect(":memory:", check_same_thread=False))
    graph = build_graph(engine, checkpointer=saver)

    backend.add_labels(5, ["factory:expedite"])
    Processor(engine, graph)("issues", {
        "action": "labeled", "issue": backend.issues[5],
        "label": {"name": "factory:expedite"}, "sender": {"login": "boss"},
        "repository": {"full_name": "o/backend"}})

    assert sorted((c["repo"], c["issue"]) for c in runner.calls) == [
        ("o/backend", 8), ("o/ui", 8)]
    assert {c["role"] for c in runner.calls} == {"implementer"}
    assert "o/ui#8 → implementer" in backend.comments[5][0]["body"]


# --- System tests (FACTORY.md §4b) --------------------------------------


class SystemTestsRepo(ConfiguredRepo):
    """A repo that has turned system tests on."""

    files = {**ConfiguredRepo.files,
             ".github/factory-testing.json": json.dumps({"system_tests": True, "mode": "gate"})}


def test_planner_chains_the_test_planner_then_the_architect(tmp_path):
    """With system tests on, stage 2a runs between the two document roles."""
    world = SystemTestsRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        # The Test Planner writes documents and leaves the state alone.
        "testplanner": lambda w, n: w.create_comment(n, "plan written\n\n<!-- factory-agent -->"),
        "architect": lambda w, n: flip(w, n, "factory:planned", "factory:design-ready"),
    })
    payload = {"action": "created", "issue": world.issues[5],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert [c["role"] for c in runner.calls] == ["planner", "testplanner", "architect"]
    assert "factory:design-ready" in world.labels_of(5)


def test_no_policy_keeps_planner_architect(tmp_path):
    """Without the policy file the chain is exactly what it was."""
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        "architect": lambda w, n: flip(w, n, "factory:planned", "factory:design-ready"),
    })
    payload = {"action": "created", "issue": world.issues[5],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert [c["role"] for c in runner.calls] == ["planner", "architect"]


def test_test_planner_leaving_the_state_blocks_the_architect(tmp_path):
    """The architect hop is gated on the epic still being factory:planned."""
    world = SystemTestsRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        "testplanner": lambda w, n: flip(w, n, "factory:planned", "factory:blocked"),
        "architect": lambda w, n: None,
    })
    payload = {"action": "created", "issue": world.issues[5],
               "comment": {"body": "Approved", "user": {"login": "boss", "type": "User"},
                           "author_association": "OWNER"},
               "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("issue_comment", payload)
    assert [c["role"] for c in runner.calls] == ["planner", "testplanner"]


def test_release_chains_the_dispatcher(tmp_path):
    """Landing a task on the epic branch releases whatever it unblocked.

    A merge onto the epic branch closes no issue, so the task-closed
    re-dispatch never fires for it (FACTORY.md §2a/§4b).
    """
    world = SystemTestsRepo({
        9: issue(9, "Epic", ["factory:design-approved"]),
        12: issue(12, "task(9) Renewals", ["factory:ready-to-ship"]),
    })
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "release": lambda w, n: flip(w, n, "factory:ready-to-ship", "factory:on-epic"),
        "dispatch": lambda w, n: w.create_comment(n, "released\n\n<!-- factory-agent -->"),
    })
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": "12"},
        "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["release", "dispatch"]
    # The dispatch runs on the EPIC, not on the task the release was given.
    assert [c["issue"] for c in runner.calls] == [12, 9]


def test_release_does_not_chain_a_dispatch_past_the_build(tmp_path):
    """An epic past its build phase has nothing left for a dispatcher."""
    world = SystemTestsRepo({
        9: issue(9, "Epic", ["factory:epic-ready"]),
        12: issue(12, "task(9) Renewals", ["factory:ready-to-ship"]),
    })
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "release": lambda w, n: flip(w, n, "factory:ready-to-ship", "factory:on-epic"),
        "dispatch": lambda w, n: None,
    })
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": "12"},
        "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["release"]


def test_a_second_event_on_an_issue_does_not_rechain_the_first(tmp_path):
    # beacon-api#62-#64: the thread's `completed` list kept the first event's
    # runs, so the second event's chain step saw two planners and started two
    # architects (and on a third event, three).
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:spec-approved"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        "architect": lambda w, n: flip(w, n, "factory:planned", "factory:design-ready"),
    })
    dispatch = {"inputs": {"role": "planner", "issue_number": 5},
                "repository": {"full_name": "o/r"}}
    Processor(engine, graph)("workflow_dispatch", dispatch)
    assert [c["role"] for c in runner.calls] == ["planner", "architect"]
    world.remove_label(5, "factory:design-ready")
    world.add_labels(5, ["factory:spec-approved"])
    Processor(engine, graph)("workflow_dispatch", dispatch)
    assert [c["role"] for c in runner.calls] == ["planner", "architect"] * 2


def test_a_cross_repo_tasks_release_re_dispatches_its_epic(tmp_path):
    """beacon-connectors#10 landed, but beacon-web#23, which it unblocked, never
    left the shelf: the epic was looked up in the task's repo, not its own."""
    api = ConfiguredRepo({34: issue(34, "Epic", ["factory:design-approved"])},
                         {}, owner="o", repo="api")
    conn = ConfiguredRepo({10: {"number": 10, "title": "task(34): the adapter",
                                "body": "Part of o/api#34",
                                "labels": [{"name": "factory:ready-to-ship"}],
                                "user": {"type": "Bot"}, "state": "open", "milestone": None}},
                          {}, owner="o", repo="conn")
    ports = {"o/api": api, "o/conn": conn}

    class Runner(ScriptedRunner):
        def run(self, *, owner, repo, role, issue, **_):
            self.calls.append({"role": role, "issue": issue, "repo": f"{owner}/{repo}"})
            w = ports[f"{owner}/{repo}"]
            if role == "release":
                flip(w, issue, "factory:ready-to-ship", "factory:on-epic")
            else:
                w.create_comment(issue, "released\n\n<!-- factory-agent -->")
            return RoleOutcome(status="success", transcript="ok", exit_code=0)

    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/l.db",
                       "CLAIMED_REPOS": "o/api,o/conn"})
    runner = Runner(api, {})
    engine = Engine(cfg, Ledger(cfg.database_url), FakeApp(api), runner,
                    probe=lambda m: True, transcript_dir=str(tmp_path / "tr"),
                    port_factory=lambda o, r: ports[f"{o}/{r}"],
                    credentials=FakeCredentials())
    (tmp_path / "tr").mkdir(exist_ok=True)
    graph = build_graph(engine, checkpointer=SqliteSaver(
        sqlite3.connect(":memory:", check_same_thread=False)))
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": 10},
        "repository": {"full_name": "o/conn"}})
    assert [(c["role"], c["repo"], c["issue"]) for c in runner.calls] == [
        ("release", "o/conn", 10), ("dispatch", "o/api", 34)]


class StagingTestsRepo(ConfiguredRepo):
    """A repo with epic branches whose cases run on staging (run_on: staging)."""

    files = {**ConfiguredRepo.files,
             ".github/factory-testing.json": json.dumps(
                 {"system_tests": True, "mode": "gate", "run_on": "staging"}),
             ".github/factory-branches.json": json.dumps(
                 {"staging": "staging", "required": True, "auto_create": True, "epics": True})}


class NoEpicBranchTestsRepo(ConfiguredRepo):
    """System tests on, no epic branch: the cases first run on staging."""

    files = {**ConfiguredRepo.files,
             ".github/factory-testing.json": json.dumps({"system_tests": True, "mode": "gate"}),
             ".github/factory-branches.json": json.dumps(
                 {"staging": "staging", "required": True, "auto_create": True, "epics": False})}


def test_release_onto_staging_re_dispatches_when_cases_run_there(tmp_path):
    """With run_on staging the integration merge is what makes the cases
    runnable, so a release that lands a task on staging re-dispatches the
    epic that is already past its build (FACTORY.md §4b)."""
    world = StagingTestsRepo({
        9: issue(9, "Epic", ["factory:in-staging"]),
        12: issue(12, "task(9) Renewals", ["factory:ready-to-ship"]),
    })
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "release": lambda w, n: flip(w, n, "factory:ready-to-ship", "factory:in-staging"),
        "dispatch": lambda w, n: w.create_comment(n, "released\n\n<!-- factory-agent -->"),
    })
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": "12"},
        "repository": {"full_name": "o/r"}})
    assert [(c["role"], c["issue"]) for c in runner.calls] == [("release", 12), ("dispatch", 9)]


def test_release_onto_staging_re_dispatches_without_an_epic_branch(tmp_path):
    """The same under epics:false, where the cases have always run on staging."""
    world = NoEpicBranchTestsRepo({
        9: issue(9, "Epic", ["factory:in-staging"]),
        12: issue(12, "task(9) Renewals", ["factory:ready-to-ship"]),
    })
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "release": lambda w, n: flip(w, n, "factory:ready-to-ship", "factory:in-staging"),
        "dispatch": lambda w, n: w.create_comment(n, "released\n\n<!-- factory-agent -->"),
    })
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": "12"},
        "repository": {"full_name": "o/r"}})
    assert [(c["role"], c["issue"]) for c in runner.calls] == [("release", 12), ("dispatch", 9)]


def test_release_past_the_build_does_not_re_dispatch_when_cases_run_on_the_epic(tmp_path):
    """Without the policy an epic on staging has nothing left for a Dispatcher."""
    world = SystemTestsRepo({
        9: issue(9, "Epic", ["factory:in-staging"]),
        12: issue(12, "task(9) Renewals", ["factory:ready-to-ship"]),
    })
    world.files = {**world.files, ".github/factory-branches.json": json.dumps(
        {"staging": "staging", "required": True, "auto_create": True, "epics": True})}
    graph, engine, ledger, runner = graph_with(tmp_path, world, {
        "release": lambda w, n: flip(w, n, "factory:ready-to-ship", "factory:on-epic"),
        "dispatch": lambda w, n: None,
    })
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "release", "issue_number": "12"},
        "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["release"]


def test_a_fix_for_an_epic_on_staging_may_write_the_integration_branch(tmp_path):
    """A release run handed a task whose epic is already on staging (a fix,
    §4b run_on staging) re-integrates under the approval that put the epic
    there; one handed a task of an epic still building may not."""
    from factory_orchestrator.graph import staging_policy
    world = StagingTestsRepo({
        9: issue(9, "Epic", ["factory:in-staging"]),
        8: issue(8, "Other epic", ["factory:design-approved"]),
        12: issue(12, "task(9): fix ST-4", ["factory:ready-to-ship"]),
        13: issue(13, "task(8): renewals", ["factory:ready-to-ship"]),
        14: issue(14, "Epic ready", ["factory:epic-ready"]),
    })
    engine, _ledger, _runner = make_engine(tmp_path, world, {})
    assert staging_policy(engine, world, "release", 12) == ("staging", True)
    assert staging_policy(engine, world, "release", 13) == ("staging", False)
    assert staging_policy(engine, world, "release", 14) == ("staging", True)
    # The epic itself still opens the branch only at gate GS; on staging the
    # Release Manager's work is the promotion PR, not another integration.
    assert staging_policy(engine, world, "release", 9) == ("staging", False)
    assert staging_policy(engine, world, "dispatch", 12) == ("staging", False)


def test_a_run_is_told_whose_images_to_fetch(tmp_path):
    """The run's own issue, and its epic for a task — the runner fetches those."""
    world = ConfiguredRepo({
        5: issue(5, "Add renewals", ["factory:design-approved"]),
        62: {**issue(62, "task(5): compute counts", ["factory:ready"]), "body": "Part of #5"},
    })
    graph, engine, ledger, runner = graph_with(
        tmp_path, world, {"implementer": lambda w, n: flip(w, n, "factory:ready", "factory:in-review")})
    payload = {"action": "dispatch", "repository": {"full_name": "o/r"},
               "inputs": {"role": "implementer", "issue_number": "62"}}
    Processor(engine, graph)("workflow_dispatch", payload)
    assert [c["role"] for c in runner.calls] == ["implementer"]
    assert runner.calls[0]["attachments"] == [("o/r", 62), ("o/r", 5)]


def test_a_status_event_records_the_simulated_run_and_runs_no_role(tmp_path, monkeypatch):
    from factory_orchestrator import sim_results

    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:in-staging"])})
    graph, engine, ledger, runner = graph_with(tmp_path, world, {})
    seen = []
    monkeypatch.setattr(sim_results, "record",
                        lambda port, **kw: seen.append((f"{port.owner}/{port.repo}", kw["sha"], kw["context"])) or 1)
    for state in ("pending", "success"):
        Processor(engine, graph)("status", {"state": state, "sha": "c" * 40, "context": "beacon/sim-scenarios",
                                            "repository": {"full_name": "o/r"}})
    assert seen == [("o/r", "c" * 40, "beacon/sim-scenarios")]  # only the finished one
    assert runner.calls == []
