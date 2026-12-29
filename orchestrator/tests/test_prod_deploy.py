"""Merged is not deployed: a repo that reports its production deploy (`production_status` in
.github/factory-branches.json) ships an epic only when that deploy succeeds. On 2026-12-29 two of
a release's four deploys were cancelled before they started, and both epics read `factory:deployed`.
"""
from __future__ import annotations

import datetime as dt
import json
from types import SimpleNamespace

import pytest

from factory_orchestrator import graph as graph_module
from factory_orchestrator.graph import Processor, settle_deploys
from factory_orchestrator.router import RepoConfig, Router

from .fake_repo import FakeRepo
from .test_promotion import FACTORY, issue, merged, promotion_pr

CTX = "beacon/production"
SHA, LATER = "a" * 40, "b" * 40
RUN = "https://github.com/o/infra/actions/runs/7"
STAGING, SHIPPED = ["factory:in-staging"], ["factory:deployed"]


class DeployRepo(FakeRepo):
    """FakeRepo with a policy file, commit statuses, ancestry and dated comments."""

    def __init__(self, *a, reports=True, **kw):
        super().__init__(*a, **kw)
        self.files = {".github/factory-branches.json": json.dumps({"production_status": CTX})} if reports else {}
        self.by_sha: dict[str, list[dict]] = {}
        self.contains: set[tuple[str, str]] = set()
        self.now = dt.datetime.now(dt.UTC)

    def get_file(self, path, ref=None):
        return self.files.get(path)

    def commit_statuses(self, sha):
        return self.by_sha.get(sha, [])

    def contains_commit(self, sha, ancestor):
        return (sha, ancestor) in self.contains

    def create_comment(self, number, body):
        self.comments.setdefault(number, []).append({"body": body, "created_at": self.now.isoformat()})

    def deploy(self, sha, state, url=RUN):
        self.by_sha.setdefault(sha, []).insert(0, {"context": CTX, "state": state, "target_url": url})

    def said(self, n=34):
        return [c["body"] for c in self.comments.get(n, [])]


def api_repo(**kw):
    return DeployRepo({34: issue(34, "An epic", STAGING), 40: issue(40, "task(34): a task", STAGING)},
                      owner="o", repo="api", **kw)


def engine_for(*repos, claimed=True):
    ports = {(r.owner, r.repo): r for r in repos}
    return SimpleNamespace(
        port=lambda o, n: ports[(o, n)], estate=lambda: tuple(f"{o}/{n}" for o, n in ports),
        repo_config=lambda p: RepoConfig(), cfg=SimpleNamespace(engine_name="orchestrator"),
        app=SimpleNamespace())


@pytest.fixture(autouse=True)
def _claimed(monkeypatch):
    monkeypatch.setattr(graph_module.claim, "claim_check", lambda *a: True)
    monkeypatch.setattr(graph_module, "factory_checkout", lambda engine: FACTORY)


def merge(engine, world, number=110, sha=SHA, body=""):
    pr = promotion_pr(number, "release(34): promote staging to main", body=body) | {"merge_commit_sha": sha}
    Router(world, RepoConfig(), port_for=engine.port, estate=engine.estate(),
           factory_checkout=FACTORY).route("pull_request", merged(world, pr))


def status(engine, world, state="success", context=CTX):
    Processor(engine, None)("status", {"repository": {"full_name": f"{world.owner}/{world.repo}"},
                                       "sha": SHA, "state": state, "context": context})


def test_the_merge_waits_for_the_deploy_and_its_status_ships():
    w = api_repo()
    e = engine_for(w)
    merge(e, w)
    assert w.labels_of(34) == STAGING and w.labels_of(40) == STAGING
    assert "production deploy is starting" in w.said()[-1]

    w.deploy(SHA, "success")
    status(e, w, context="ci")          # another context is not the deploy's
    assert w.labels_of(34) == STAGING
    status(e, w)
    assert w.labels_of(34) == SHIPPED and w.labels_of(40) == SHIPPED
    assert "<!-- factory-next:factory:deployed -->" in w.said()[-1]


def test_a_deploy_that_finished_before_the_merge_event_ships_at_once():
    w = api_repo()
    w.deploy(SHA, "success")
    merge(engine_for(w), w)
    assert w.labels_of(34) == SHIPPED


@pytest.mark.parametrize("state", ["failure", "error"])
def test_a_failed_deploy_is_said_once_and_a_second_try_ships(state):
    w = api_repo()
    e = engine_for(w)
    merge(e, w)
    w.deploy(SHA, state)
    status(e, w, state)
    settle_deploys(e, "o/api")
    assert w.labels_of(34) == STAGING
    failed = [b for b in w.said() if "did not succeed" in b]
    assert len(failed) == 1 and RUN in failed[0] and "deploy api to production again" in failed[0]
    w.deploy(SHA, "success", RUN + "1")
    settle_deploys(e, "o/api")
    assert w.labels_of(34) == SHIPPED


def test_a_cancelled_deploy_reports_nothing_and_the_epic_says_so_once():
    w = api_repo()
    e = engine_for(w)
    merge(e, w)
    settle_deploys(e, "o/api")
    assert not [b for b in w.said() if "No result yet" in b]
    w.comments[34][0]["created_at"] = (w.now - dt.timedelta(hours=1)).isoformat()
    settle_deploys(e, "o/api")
    settle_deploys(e, "o/api")
    assert len([b for b in w.said() if "No result yet" in b]) == 1
    assert w.labels_of(34) == STAGING


def test_a_later_deploy_that_carries_the_merge_ships_it():
    w = api_repo()
    e = engine_for(w)
    merge(e, w)
    w.branch_shas["main"] = LATER
    w.deploy(LATER, "success")
    settle_deploys(e, "o/api")
    assert w.labels_of(34) == STAGING      # a head that does not contain the merge proves nothing
    w.contains.add((LATER, SHA))
    settle_deploys(e, "o/api")
    assert w.labels_of(34) == SHIPPED


def test_every_repo_has_to_deploy_whichever_finishes_first():
    api = api_repo()
    web = DeployRepo({34: issue(34, "An unrelated web issue", ["factory:ready"])}, owner="o", repo="web")
    e = engine_for(api, web)
    web.open_prs["any"] = [{"number": 38, "title": "release(34): promote staging to main",
                            "body": "Ships o/api#34.", "head": {"ref": "staging"}, "base": {"ref": "main"}}]
    merge(e, api)
    assert "also ships from web" in api.said()[-1]
    api.deploy(SHA, "success")
    status(e, api)
    assert api.labels_of(34) == STAGING    # web's promotion PR is still open
    web.open_prs["any"] = []
    merge(e, web, 38, LATER, "Ships o/api#34.")
    assert api.labels_of(34) == STAGING    # merged, not deployed
    web.deploy(LATER, "success")
    status(e, web)                         # the sibling's status settles the epic in api
    assert api.labels_of(34) == SHIPPED and web.labels_of(34) == ["factory:ready"]


def test_a_repo_that_reports_still_holds_when_the_last_merge_is_one_that_does_not():
    api = api_repo()
    web = DeployRepo({}, owner="o", repo="web", reports=False)
    e = engine_for(api, web)
    merge(e, api)
    merge(e, web, 38, LATER, "Ships o/api#34.")
    assert api.labels_of(34) == STAGING
    api.deploy(SHA, "success")
    settle_deploys(e, "o/api")
    assert api.labels_of(34) == SHIPPED


def test_an_epic_on_staging_that_was_never_promoted_is_not_shipped():
    w = api_repo()
    w.branch_shas["main"] = LATER
    w.deploy(LATER, "success")
    e = engine_for(w)
    status(e, w)
    settle_deploys(e, "o/api")
    assert w.labels_of(34) == STAGING and not w.said()


def test_a_repo_without_the_key_ships_on_the_merge():
    w = api_repo(reports=False)
    merge(engine_for(w), w)
    assert w.labels_of(34) == SHIPPED
