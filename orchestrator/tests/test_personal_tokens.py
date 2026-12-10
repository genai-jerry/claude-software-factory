"""Personal subscription tokens: every Claude run uses the token of the person
who started the work, fetched from Compass per run, and waits without one."""

from __future__ import annotations

import datetime as dt
import json

import httpx
import pytest

from factory_orchestrator.credentials import (
    NEEDS_TOKEN,
    UNAVAILABLE_MARK,
    CompassCredentials,
    CredentialUnavailable,
    NeedsToken,
)
from factory_orchestrator.graph import Processor, build_graph
from factory_orchestrator.guards import NEEDS_TOKEN_MARK, repeating
from factory_orchestrator.reconcile import (
    NEEDS_TOKEN_RETRY,
    RETRY_AFTER,
    consecutive_failures,
    run_kind,
    stalled_role,
    sweep_repo,
)

from .test_graph import ConfiguredRepo, flip, issue, make_engine
from .test_role_runner import build_observer_runner, build_runner

WAIT = NeedsToken("token", "Waiting for Jerry Kurian to add their subscription token",
                  {"login": "jerry", "name": "Jerry Kurian"})
NO_OWNER = NeedsToken("owner", "This work has no owner in Compass")


# ------------------------------------------------------------ the client
def client_with(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_client_asks_compass_for_the_issue_and_keeps_only_the_token():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={
            "env": {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-jerry",
                    "ANTHROPIC_API_KEY": "sk-ant-api-other", "PATH": "/evil"},
            "user": {"login": "jerry", "name": "Jerry"}})
    creds = CompassCredentials("dispatch-tok", lambda o, r: "https://compass.example/",
                               client=client_with(handler))
    got = creds.for_issue("o", "r", 5)
    assert got.env == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-jerry"}
    assert got.user["login"] == "jerry"
    assert "sk-ant" not in repr(got)
    req = seen[0]
    assert req.url.path == "/api/orchestrator/credential"
    assert dict(req.url.params) == {"repo": "o/r", "issue": "5"}
    assert req.headers["authorization"] == "Bearer dispatch-tok"
    # Nothing is cached: the next run asks again.
    creds.for_issue("o", "r", 5)
    assert len(seen) == 2


def test_the_client_asks_by_ask_id_and_falls_back_to_the_one_compass():
    seen = []

    def handler(req):
        seen.append(req)
        return httpx.Response(200, json={"env": {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-asker"}})
    creds = CompassCredentials("t", lambda o, r: None, lambda: "https://only.example",
                               client=client_with(handler))
    assert creds.for_ask("ask-1").env == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-asker"}
    assert seen[0].url.host == "only.example" and dict(seen[0].url.params) == {"ask": "ask-1"}
    creds.for_ask("ask-2", console_url="https://named.example")
    assert seen[1].url.host == "named.example"
    with pytest.raises(CredentialUnavailable, match="no ask id"):
        creds.for_ask(None)


@pytest.mark.parametrize("body,missing,who,message", [
    ({"missing": "token", "user": {"login": "jerry", "name": "Jerry"},
      "message": "Waiting for Jerry to add their subscription token"},
     "token", "Jerry", "Waiting for Jerry to add their subscription token"),
    ({"missing": "owner", "message": "This work has no owner in Compass"},
     "owner", "", "This work has no owner in Compass"),
])
def test_a_409_says_who_the_work_waits_for(body, missing, who, message):
    creds = CompassCredentials("t", lambda o, r: "https://c.example",
                               client=client_with(lambda req: httpx.Response(409, json=body)))
    with pytest.raises(NeedsToken) as e:
        creds.for_issue("o", "r", 5)
    assert e.value.missing == missing and e.value.who == who and e.value.message == message


@pytest.mark.parametrize("handler", [
    lambda req: httpx.Response(502, text="bad gateway"),
    lambda req: httpx.Response(404, json={"error": "unknown repo"}),
    lambda req: httpx.Response(200, json={"env": {}}),
    lambda req: httpx.Response(200, text="not json"),
])
def test_anything_but_200_or_409_is_unavailable(handler):
    creds = CompassCredentials("t", lambda o, r: "https://c.example", client=client_with(handler))
    with pytest.raises(CredentialUnavailable) as e:
        creds.for_issue("o", "r", 5)
    assert str(e.value).startswith(UNAVAILABLE_MARK)


def test_an_unreachable_or_unknown_compass_is_unavailable():
    def boom(req):
        raise httpx.ConnectError("refused")
    with pytest.raises(CredentialUnavailable, match="could not be reached"):
        CompassCredentials("t", lambda o, r: "https://c.example",
                           client=client_with(boom)).for_issue("o", "r", 5)
    with pytest.raises(CredentialUnavailable, match="no Compass is known"):
        CompassCredentials("t", lambda o, r: None).for_issue("o", "r", 5)
    with pytest.raises(CredentialUnavailable, match="DISPATCH_TOKEN"):
        CompassCredentials("", lambda o, r: "https://c.example").for_issue("o", "r", 5)


# ------------------------------------------------------------ role runs
def opened(world, n=5):
    return {"action": "opened", "issue": world.issues[n], "repository": {"full_name": "o/r"}}


def test_each_run_fetches_its_credential_and_hands_it_to_the_runner(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Epic", ["factory:spec-ready"])})
    engine, ledger, runner = make_engine(tmp_path, world, {
        "planner": lambda w, n: flip(w, n, "factory:spec-approved", "factory:planned"),
        "architect": lambda w, n: flip(w, n, "factory:planned", "factory:design-ready"),
    })
    probed = []

    class Probe:
        def __call__(self, model):
            return True

        def bind(self, env):
            probed.append(env)
            return self
    engine.probe = Probe()
    world.remove_label(5, "factory:spec-ready")
    world.add_labels(5, ["factory:spec-approved"])
    Processor(engine, build_graph(engine))("issues", {
        "action": "labeled", "issue": world.issues[5], "label": {"name": "factory:spec-approved"},
        "sender": {"login": "boss"}, "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["planner", "architect"]
    personal = {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-owner-token"}
    assert all(c["agent_env"] == personal for c in runner.calls)
    assert engine.credentials.asked == ["o/r#5", "o/r#5"]  # once per run, never cached
    assert probed == [personal, personal]  # the model check uses it too


def test_the_credential_reaches_claude_and_nothing_else(tmp_path, monkeypatch):
    # The org token in the env (BASE sets ANTHROPIC_API_KEY) is never used.
    out_file = tmp_path / "test-env.txt"
    cfg, runner, out, _ = build_observer_runner(
        tmp_path, monkeypatch,
        test_command=f'echo "T=$CLAUDE_CODE_OAUTH_TOKEN A=$ANTHROPIC_API_KEY" >> "{out_file}"; exit 1')
    assert cfg.anthropic_api_key.reveal() == "sk-ant-secret"
    outcome = runner.run(owner="o", repo="r", role="fasttrack", issue=5, model="m",
                         github_token="t",
                         agent_env={"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-personal"})
    assert outcome.status == "error"  # red tests: Claude was resumed to fix them
    envs = [p.read_text() for p in sorted(out.glob("env-*.txt"))]
    assert len(envs) == 3
    for env in envs:  # the first session and both fix resumes
        assert "CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-personal\n" in env
        assert "ANTHROPIC_API_KEY=\n" in env
    # The test command, git and gh never see it.
    assert set(out_file.read_text().split("\n")) <= {"T= A=", ""}
    assert "sk-ant-oat01-personal" not in outcome.transcript


def test_without_a_credential_claude_gets_none(tmp_path):
    cfg, runner, out = build_runner(tmp_path)
    runner.run(owner="o", repo="r", role="intake", issue=5, model="m", github_token="t")
    env = next(out.glob("env-*.txt")).read_text()
    assert "CLAUDE_CODE_OAUTH_TOKEN=\n" in env and "ANTHROPIC_API_KEY=\n" in env
    assert runner._redact("token sk-ant-oat01-abcdefgh123 here") == "token *** here"


def test_a_missing_token_waits_once_without_touching_labels(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    engine, ledger, runner = make_engine(tmp_path, world, {})
    engine.credentials.wait = WAIT
    graph = build_graph(engine)
    Processor(engine, graph)("issues", opened(world))
    labels = world.labels_of(5)
    assert runner.calls == []
    assert labels == ["factory:intake"]  # what routing set; the run itself adds nothing
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert len(runs) == 1 and runs[0]["outcome"] == NEEDS_TOKEN
    assert runs[0]["error"] == WAIT.message and runs[0]["role"] == "intake"
    bodies = [c["body"] for c in world.comments.get(5, [])]
    waiting = [b for b in bodies if NEEDS_TOKEN_MARK in b]
    assert len(waiting) == 1
    assert "Waiting for Jerry Kurian to add their Claude subscription token" in waiting[0]
    assert "#" not in waiting[0].split("<!--")[0]  # names, not numbers
    assert not any("failed" in b for b in bodies)

    # Another attempt while it still waits: no second comment, no second row.
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "intake", "issue_number": 5}, "repository": {"full_name": "o/r"}})
    runs = ledger.list_runs(repo="o/r", issue=5)
    assert len(runs) == 1 and json.loads(runs[0]["guards"])["attempts"] == 2
    assert sum(NEEDS_TOKEN_MARK in c["body"] for c in world.comments[5]) == 1
    assert world.labels_of(5) == labels

    # The token is saved; Compass starts the role again and it runs.
    engine.credentials.wait = None
    Processor(engine, graph)("workflow_dispatch", {
        "inputs": {"role": "intake", "issue_number": 5}, "repository": {"full_name": "o/r"}})
    assert [c["role"] for c in runner.calls] == ["intake"]
    assert runner.calls[0]["agent_env"] == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-owner-token"}


def test_work_with_no_owner_says_so_once(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    engine, ledger, runner = make_engine(tmp_path, world, {})
    engine.credentials.wait = NO_OWNER
    Processor(engine, build_graph(engine))("issues", opened(world))
    assert runner.calls == []
    run = ledger.list_runs(repo="o/r", issue=5)[0]
    assert run["outcome"] == NEEDS_TOKEN and run["error"] == "This work has no owner in Compass"
    waiting = [c["body"] for c in world.comments[5] if NEEDS_TOKEN_MARK in c["body"]]
    assert len(waiting) == 1 and "no owner in Compass" in waiting[0]


def test_compass_down_is_transient_and_never_falls_back(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    engine, ledger, runner = make_engine(tmp_path, world, {})
    engine.credentials.down = CredentialUnavailable("Compass answered 502 for o/r#5")
    Processor(engine, build_graph(engine))("issues", opened(world))
    assert runner.calls == []  # the org token BASE sets is not a fallback
    run = ledger.list_runs(repo="o/r", issue=5)[0]
    assert run["outcome"] == "error" and run["error"].startswith(UNAVAILABLE_MARK)
    assert run_kind(run) == "unavailable"
    assert world.labels_of(5) == ["factory:intake"]
    assert not any("failed" in c["body"] for c in world.comments.get(5, []))


# ------------------------------------------------------------ reconcile
NOW = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)


def row(role, outcome, error=None, mins_ago=60, rid=None, **kw):
    return {"id": rid or f"{role}-{outcome}-{mins_ago}", "role": role, "outcome": outcome,
            "error": error, "finished_at": NOW - dt.timedelta(minutes=mins_ago), **kw}


def test_a_waiting_run_is_retried_on_the_sweep_and_never_counts_as_a_failure():
    w = ConfiguredRepo({11: issue(11, "Fix the export", ["factory:in-review"])})
    i = w.issues[11]
    fresh = row("reviewer", NEEDS_TOKEN, WAIT.message, mins_ago=5)
    stale = row("reviewer", NEEDS_TOKEN, WAIT.message,
                mins_ago=NEEDS_TOKEN_RETRY.total_seconds() / 60 + 1)
    assert stalled_role(w, i, w.labels_of(11), [fresh], True, None, NOW) is None
    assert stalled_role(w, i, w.labels_of(11), [stale], True, None, NOW) == \
        ("reviewer", "factory:in-review")
    # Moved on since (someone else ran it): leave it.
    assert stalled_role(w, i, ["factory:in-test"], [stale], True, None, NOW) is None
    # Waiting rows are not failures, and do not break or make a repeat streak.
    fails = [row("reviewer", "error", "Claude exited 1.", mins_ago=m) for m in (90, 120, 150)]
    assert consecutive_failures([stale, *fails]) == 3
    assert consecutive_failures([stale, stale]) == 0
    same = {"guards": json.dumps({"before": {"state": "factory:in-review"},
                                  "after_state": "factory:in-review"})}
    ok = [row("reviewer", "success", mins_ago=m, rid=f"s{m}", **same) for m in (100, 200)]
    assert repeating([stale, *ok], "reviewer") is True
    assert repeating([row("reviewer", "error", f"{UNAVAILABLE_MARK}: down", mins_ago=3), *ok],
                     "reviewer") is True


def test_an_unavailable_credential_is_retried_like_an_interrupted_run():
    w = ConfiguredRepo({11: issue(11, "Fix the export", ["factory:in-review"])})
    i = w.issues[11]
    down = f"{UNAVAILABLE_MARK}: Compass answered 503"
    soon = row("reviewer", "error", down, mins_ago=2)
    later = row("reviewer", "error", down, mins_ago=RETRY_AFTER.total_seconds() / 60 + 1)
    assert stalled_role(w, i, w.labels_of(11), [soon], True, None, NOW) is None
    assert stalled_role(w, i, w.labels_of(11), [later], True, None, NOW) == \
        ("reviewer", "factory:in-review")
    many = [row("reviewer", "error", down, mins_ago=30 + m, rid=f"d{m}") for m in range(5)]
    assert consecutive_failures(many) == 0  # never gives up over Compass being down


def test_the_sweep_requeues_a_waiting_run_once_per_attempt(tmp_path):
    world = ConfiguredRepo({5: issue(5, "Add renewals", [])})
    engine, ledger, runner = make_engine(tmp_path, world, {})
    engine.credentials.wait = WAIT
    Processor(engine, build_graph(engine))("issues", opened(world))
    rid = ledger.list_runs(repo="o/r", issue=5)[0]["id"]
    long_ago = dt.datetime.now(dt.UTC) - NEEDS_TOKEN_RETRY - dt.timedelta(minutes=1)
    ledger.update_run(rid, finished_at=long_ago)
    assert sweep_repo(world, ledger) == 1
    assert sweep_repo(world, ledger) == 0  # same attempt: queued once
    # The retry waits again: its row is refreshed, and the next sweep may queue it again.
    ledger.update_run(rid, finished_at=long_ago - dt.timedelta(minutes=5))
    assert sweep_repo(world, ledger) == 1
    assert sum(NEEDS_TOKEN_MARK in c["body"] for c in world.comments[5]) == 1


# ------------------------------------------------------------ startup
def test_the_service_starts_with_no_org_claude_token(tmp_path, monkeypatch):
    from factory_orchestrator import main

    from .test_config import BASE
    for name in ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN", "CONSOLE_DATABASE_URL",
                 "CONSOLE_MASTER_KEY"):
        monkeypatch.delenv(name, raising=False)
    for k, v in BASE.items():
        if k != "ANTHROPIC_API_KEY":
            monkeypatch.setenv(k, v)
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path}/svc.db")
    monkeypatch.setenv("FACTORY_LOCAL_PATH", str(tmp_path))
    monkeypatch.setenv("TRANSCRIPT_DIR", str(tmp_path / "tr"))
    monkeypatch.setenv("COMPASS_URL", "https://compass.example")
    cfg, ledger, engine, web, _ = main.build_service()
    assert not cfg.anthropic_api_key and not cfg.claude_code_oauth_token
    assert engine.credentials.dispatch_token == cfg.dispatch_token.reveal()
    assert engine.credentials.fallback_origin() == "https://compass.example"
    assert not hasattr(engine.probe, "env") or engine.probe.env == {}

