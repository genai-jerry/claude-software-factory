"""The pipeline as a LangGraph StateGraph.

One graph invocation per routed GitHub event, on a durable thread keyed by
the target issue (``owner/repo#issue``). The node chain mirrors the Actions
agent job step for step; what Actions does with in-run YAML workarounds
(planner→architect chaining, the gate-G0 release fan-out, re-dispatch)
becomes ordinary graph structure: a ``chain`` join node computes follow-up
work and conditional edges ``Send`` it back through ``run_role`` until
nothing is pending. At a human gate the invocation simply ends — the parked
position is the label on GitHub, and the next webhook resumes the thread.

    route ──► [Send run_role ×N] ──► chain ──► [Send …] ──► chain ──► END
      │                                ▲
      └── role=none, release approved ─┘   (fan-out from gate G0)

Checkpointing (SQLite or Postgres by DATABASE_URL) makes threads
restart-safe and inspectable; state is execution bookkeeping only — every
node re-reads GitHub before acting (engine-contract).
"""

from __future__ import annotations

import contextlib
import datetime as dt
import json
import logging
import operator
import re
import tempfile
import uuid
from itertools import zip_longest
from pathlib import Path
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Send

from . import claim, prod_deploy, sim_results
from .attachments import attachment_targets
from .config import Config
from .credentials import (
    NEEDS_TOKEN,
    CredentialUnavailable,
    NeedsToken,
    NoCredentials,
)
from .factory_ci import post_qa_status
from .fast_track_merge import merge_fast_track
from .filed_from import link_filed_issues
from .github_app import GitHubApp, RepoPort, parse_json_or_empty
from .guards import (
    block_on_questions,
    clear_in_progress,
    factory_state,
    mark_in_progress,
    no_op_reason,
    repeating,
    report_failure,
    report_next_step,
    report_repeat_stop,
    report_staging_moved,
    report_start,
    report_waiting_for_token,
    snapshot,
    verify_no_op,
)
from .issue_workspaces import MODES, STAGING, IssueKey, workspace_key
from .ledger import Ledger
from .live_log import LiveRunLog
from .models import (
    ModelResolutionError,
    Probe,
    bind_probe,
    load_models_config,
    merged_models,
    no_compass_models,
    resolve_model,
)
from .reconcile import ROLE_WORD, usage_limit_error
from .role_runner import RoleRunner
from .router import (
    EPIC_READY,
    RepoConfig,
    Router,
    epic_ref_from_body,
    expedited_ready_tasks,
    is_expedited,
    release_chain,
)
from .sim_batch import BatchRunError, how_to_start, start_batch_run
from .writing_lint import score_new_comments

log = logging.getLogger("factory-orchestrator.graph")

MAX_ROUNDS = 4  # initial + architect chain + release fan-out + slack; a backstop, not a schedule
# An expedited epic (FACTORY.md §4a) runs its whole pipeline inside one
# invocation, so it needs a much longer walk: intake → G1 → planner →
# architect → G2 → dispatch, then every task's implement → review → test →
# assemble, plus up to two rework rounds each before the cap in §8 stops them.
#
# It is a constant rather than a function of the task count on purpose: the
# fan Sends every pending task in the same round, so N tasks at the same stage
# cost one round, not N. What scales is the length of one task's worst-case
# walk, which does not depend on how many siblings it has. Still a backstop
# against a routing bug, not a schedule — an epic that hits it resumes on its
# next webhook rather than stalling.
EXPEDITE_MAX_ROUNDS = 32
# Beyond a role's own wall clock, its token still has to cover the clone that
# precedes it and the no-op guard read that follows it.
ROLE_TOKEN_SLACK = 10 * 60
# What the calls that close out a run need left on the clock. They happen
# after the role's whole wall clock has burned, so this is the check that
# actually re-mints.
GUARD_TOKEN_MIN = 5 * 60


class PipelineState(TypedDict, total=False):
    event_name: str
    payload: dict[str, Any]
    owner: str
    repo: str
    trigger: str
    pending: list[dict[str, Any]]                 # [{"role": ..., "issue": ...}]
    completed: Annotated[list[dict[str, Any]], operator.add]
    # One id per graph invocation. `completed` only ever grows — its reducer
    # appends, so returning [] does not clear it — and a thread is durable per
    # issue, so it still holds every earlier invocation's runs. `chain` reads
    # only this invocation's; without the filter a second event on the same
    # issue re-chained the first one's completions and every follow-up role
    # ran twice, then three times on the third event.
    invocation: str
    release_issue: str
    release_dispatched: bool
    expedited: bool
    round: int


class RunItem(TypedDict):
    owner: str
    repo: str
    role: str
    issue: int
    trigger: str
    invocation: str


class Engine:
    """Dependency bundle the graph nodes close over."""

    def __init__(self, cfg: Config, ledger: Ledger, app: GitHubApp,
                 runner: RoleRunner, probe: Probe,
                 transcript_dir: str | None = None,
                 port_factory=None, compass_models=None, credentials=None):
        self.cfg = cfg
        #: Whose Claude subscription each run uses, asked of Compass per run
        #: (credentials.py). Without a Compass nothing runs: there is no fallback.
        self.credentials = credentials or NoCredentials()
        #: Compass → Models: (owner, repo) -> {role: [models]}, over the repo's file.
        self.compass_models = compass_models or no_compass_models
        self.ledger = ledger
        self.app = app
        self.runner = runner
        self.probe = probe
        self.transcript_dir = Path(transcript_dir or tempfile.mkdtemp(prefix="transcripts-"))
        # Integration-branch heads a held-back batch's simulated run was started for (sim_batch.py).
        self.sim_batch_started: set[str] = set()
        self.transcript_dir.mkdir(parents=True, exist_ok=True)
        self._port_factory = port_factory or (lambda o, r: app.repo_client(o, r))

    def port(self, owner: str, repo: str) -> RepoPort:
        return self._port_factory(owner, repo)

    def estate(self) -> tuple[str, ...]:
        """The repos a cross-repo search spans: `CLAIMED_REPOS` plus every repo
        this orchestrator has been handed a delivery for — the reconciler's
        list (main.sweep_targets). `CLAIMED_REPOS` is empty in every shipped
        config, so on its own it left a cross-repo epic unable to see its
        sibling repos (beacon-web's design PR stayed unmerged after G2)."""
        seen: list[str] = []
        try:
            seen = list(self.ledger.known_repos()) if self.ledger is not None else []
        except Exception:  # noqa: BLE001 - a flaky ledger narrows the search, never fails a run
            log.warning("could not read the repos seen - cross-repo search uses CLAIMED_REPOS only")
        return tuple(sorted({*self.cfg.claimed_repos, *seen}))

    def repo_config(self, port: RepoPort) -> RepoConfig:
        return RepoConfig(
            release=parse_json_or_empty(port.get_file(".github/factory-release.json")),
            approvers=parse_json_or_empty(port.get_file(".github/factory-approvers.json")),
            branches=parse_json_or_empty(port.get_file(".github/factory-branches.json")),
            testing=parse_json_or_empty(port.get_file(".github/factory-testing.json")),
            # Only for the integration branch's name, when this repo calls it
            # something other than the org policy's value (FACTORY.md §6a).
            profile=parse_json_or_empty(port.get_file(".factory/profile.json")),
        )

    def token_for_role(self, owner: str, repo: str) -> str:
        """A GitHub token for a role that may run the whole wall clock.

        The agent gets this token in its environment and in its clone URL and
        cannot be handed a new one mid-run, so it has to be fresh at the
        start: a role waiting behind a ``max_parallel`` slot can begin close
        to an hour after the dispatch that carried the batch's token. Ask for
        the role's own timeout plus room for the clone and the closing guard
        read; :meth:`GitHubApp.installation_token` re-mints when the held
        token cannot cover that, and warns rather than fails when no token
        can (a fresh one tops out around an hour).
        """
        return self.app.installation_token(
            owner, repo, min_remaining=self.cfg.role_timeout_seconds + ROLE_TOKEN_SLACK)

    def refresh_token_before_guards(self, owner: str, repo: str) -> None:
        """Get a token for the closing guard reads, now that the role is done.

        Every call below goes through :class:`RepoClient`, which fetches the
        token as it builds each request — so the token is already obtained at
        the point of use. What it cannot know is that up to
        ``ROLE_TIMEOUT_SECONDS`` just elapsed since anyone last looked, and a
        token with a minute left passes an ordinary freshness check and then
        401s. Asking here, once, for enough life to finish the run is what
        makes the difference; the 401 retry in ``_req`` stays the backstop.
        """
        try:
            self.app.installation_token(owner, repo, min_remaining=GUARD_TOKEN_MIN)
        except Exception:  # noqa: BLE001 - the retry in _req still gets a chance
            log.warning("could not refresh the GitHub token for %s/%s after the role "
                        "ran; the guard reads will retry on 401", owner, repo,
                        exc_info=True)

    def workspace_mode(self, port: RepoPort) -> str:
        """`run` (a throwaway copy per run) unless the repo opts into `issue`."""
        runners = claim.orchestrator_settings(port).get("runners")
        mode = runners.get("workspace") if isinstance(runners, dict) else None
        return mode if mode in MODES else "run"

    def workspace_for(self, port: RepoPort, issue: int) -> IssueKey | None:
        if self.workspace_mode(port) != "issue":
            return None
        try:
            return workspace_key(port, issue)
        except Exception:  # noqa: BLE001 - an unresolved key is still this issue's copy
            log.warning("could not resolve the workspace for %s/%s#%s - using its own number",
                        port.owner, port.repo, issue, exc_info=True)
            return IssueKey(issue)

    def discard_workspaces(self, owner: str, repo: str, issue: int) -> None:
        workspaces = getattr(self.runner, "issue_workspaces", None)
        if workspaces is not None:
            workspaces.discard(owner, repo, issue)

    def max_parallel(self, port: RepoPort) -> int:
        runners = claim.orchestrator_settings(port).get("runners")
        if isinstance(runners, dict) and isinstance(runners.get("max_parallel"), int):
            return max(1, runners["max_parallel"])
        return self.cfg.max_parallel_default


# ----------------------------------------------------------------- nodes
def build_graph(engine: Engine, checkpointer=None):
    def route_node(state: PipelineState) -> dict[str, Any]:
        port = engine.port(state["owner"], state["repo"])
        result = Router(port, engine.repo_config(port), port_for=engine.port,
                        estate=engine.estate(),
                        factory_checkout=factory_checkout(engine)).route(
            state["event_name"], state["payload"])
        # `result.repo` is set only for a cross-repo epic (FACTORY.md §7):
        # the task that closed lives here, the epic and its dispatcher live
        # there. `result.issue_repos` is the other direction — one decision
        # covering tasks in several repos, as an expedited cross-repo epic's
        # fan-out does. Everything else runs in the repo the event came from.
        # zip_longest so a decision that sets no per-issue repos (every one of
        # them) still yields one entry per issue, all in `result.repo`.
        pending = [{"role": result.role, "issue": int(n), "repo": where or result.repo}
                   for n, where in zip_longest(result.issues, result.issue_repos,
                                               fillvalue="")
                   ] if result.role != "none" else []
        log.info(
            "route event=%s repo=%s/%s role=%s issues=%s release=%s",
            state["event_name"], state["owner"], state["repo"],
            result.role, [p["issue"] for p in pending], result.release_issue or "-",
        )
        return {"pending": pending, "release_issue": result.release_issue,
                "release_dispatched": False, "expedited": False,
                "round": 0, "completed": [], "invocation": uuid.uuid4().hex}

    def run_role_node(item: RunItem) -> dict[str, Any]:
        summary = execute_role(engine, item)
        summary["invocation"] = item.get("invocation", "")
        return {"completed": [summary]}

    def chain_node(state: PipelineState) -> dict[str, Any]:
        port = engine.port(state["owner"], state["repo"])
        pending: list[dict[str, Any]] = []
        expedited_seen = bool(state.get("expedited"))
        this_round = [c for c in state.get("completed", [])
                      if c.get("round") == state["round"]
                      and c.get("invocation", "") == state.get("invocation", "")]

        def port_of(c: dict[str, Any]) -> tuple[RepoPort, str]:
            full = c.get("repo") or f"{state['owner']}/{state['repo']}"
            owner, name = full.split("/", 1)
            return engine.port(owner, name), full

        # planner → [test planner →] architect, each gated on the epic still
        # being at factory:planned (mirrors the two chain jobs' checks). The
        # Test Planner runs only where the repo turns system tests on
        # (FACTORY.md §4b); without the policy the chain is planner →
        # architect exactly as it was.
        for c in this_round:
            if c["role"] in ("planner", "testplanner") and c["status"] == "success":
                c_port, c_repo = port_of(c)
                epic = c_port.get_issue(c["issue"]) or {}
                labels = [(l if isinstance(l, str) else l.get("name"))
                          for l in epic.get("labels", [])]
                if "factory:planned" not in labels:
                    log.info("Epic #%s is not factory:planned - not chaining %s.", c["issue"],
                             "the architect" if c["role"] == "testplanner" else "further")
                    continue
                if c["role"] == "planner" and engine.repo_config(c_port).system_tests:
                    pending.append({"role": "testplanner", "issue": c["issue"], "repo": c_repo})
                else:
                    pending.append({"role": "architect", "issue": c["issue"], "repo": c_repo})

        # fasttrack → staging (FACTORY.md §5). The fast lane's PR is merged
        # onto the integration branch once it is green; production still
        # waits for the promotion PR (G3). Checks that are still running are
        # picked up by the reconciler sweep.
        for c in this_round:
            if c["role"] == "fasttrack" and c["status"] == "success":
                c_port, _ = port_of(c)
                try:
                    outcome = merge_fast_track(c_port, c["issue"], engine.repo_config(c_port).release)
                    log.info("Fast-track #%s after its run: %s", c["issue"], outcome)
                except Exception:  # noqa: BLE001 - never fail the chain over a merge attempt
                    log.warning("Fast-track merge of #%s failed", c["issue"], exc_info=True)

        # release → dispatch. A Release phase-1 run lands a task on the epic
        # branch, and that merge closes no issue, so the task-closed
        # re-dispatch (FACTORY.md §2a) never sees it: dependents of a landed
        # task — and, with system tests on, the cases whose code is now
        # assembled (§4b) — were released only by hand. Runs whether or not
        # system tests are on.
        for c in this_round:
            if c["role"] != "release" or c["status"] != "success":
                continue
            c_port, c_repo = port_of(c)
            ran_on = c_port.get_issue(c["issue"]) or {}
            m = re.match(r"^task\((\d+)\)", ran_on.get("title") or "")
            epic_no = int(m.group(1)) if m else c["issue"]
            # A task in a sibling repo (FACTORY.md §7) names its epic's repo
            # in `Part of owner/repo#n`. Reading the epic number in the task's
            # own repo found nothing there, so a cross-repo task's release
            # never re-dispatched, and tasks it unblocked were never released.
            if m:
                epic_repo, body_no = epic_ref_from_body(ran_on.get("body"))
                if epic_repo and epic_repo != c_repo and body_no in (None, epic_no):
                    owner, name = epic_repo.split("/", 1)
                    c_port, c_repo = engine.port(owner, name), epic_repo
            epic = c_port.get_issue(epic_no) or {}
            labels = [(l if isinstance(l, str) else l.get("name"))
                      for l in epic.get("labels", [])]
            # Through the build, and — where the cases run on staging (§4b)
            # — while the epic is on staging too: the integration merge is
            # what makes those cases runnable, and a fix re-integrated there
            # is what returns a failed one to its tester.
            router = Router(c_port, engine.repo_config(c_port), port_for=engine.port,
                            estate=engine.estate())
            if router.re_dispatchable(labels):
                pending.append({"role": "dispatch", "issue": epic_no, "repo": c_repo})
                log.info("Release run touched epic #%s - re-dispatching what it unblocked", epic_no)
            else:
                log.info("Epic #%s is not in a dispatchable phase - nothing to re-dispatch", epic_no)

        # Expedite (FACTORY.md §4a): the states that would have waited for a
        # human advance themselves. Read from the issue's state *after* the
        # run, never from what the role claimed — the engine contract, and the
        # reason a crashed run costs at most one hop.
        for c in this_round:
            if c["status"] != "success" or c["role"] in ("planner", "testplanner"):
                continue  # their follow-up is the document chain above
            c_port, c_repo = port_of(c)
            issue = c_port.get_issue(c["issue"]) or {}
            if not issue or not is_expedited(c_port, issue, engine.port):
                continue
            expedited_seen = True
            labels = [(l if isinstance(l, str) else l.get("name"))
                      for l in issue.get("labels", [])]
            router = Router(c_port, engine.repo_config(c_port), port_for=engine.port,
                            estate=engine.estate())
            nxt = router.expedite_now(issue, labels)
            if nxt != "none":
                pending.append({"role": nxt, "issue": c["issue"], "repo": c_repo})
                log.info("Expedited #%s: %s next", c["issue"], nxt)
            # The Dispatcher's own state does not advance — its output is on
            # the tasks it just released, so the fan-out is theirs, not its.
            # Across the estate: with a cross-repo epic (§7) the Dispatcher
            # releases sub-issues in every affected repo, and searching only
            # the epic's own repo starts its share and parks the rest.
            if c["role"] == "dispatch":
                for task_repo, task in expedited_ready_tasks(
                        c_port, c["issue"], router.sibling_ports()):
                    pending.append({"role": "implementer", "issue": task,
                                    "repo": task_repo})
                    log.info("Expedited epic #%s: starting implementer on task %s#%s",
                             c["issue"], task_repo, task)

        # Gate G0's mechanical half: release the milestone once, then fan the
        # freed issues out as intake runs. Mirrors release-chain +
        # release-intake, including "one failure must not cancel the rest"
        # (each Send is independent).
        failed = any(c["status"] not in ("success", "no_op") for c in this_round)
        if (state.get("release_issue") and not state.get("release_dispatched")
                and not failed):
            released, _count = release_chain(port, int(state["release_issue"]))
            pending.extend({"role": "intake", "issue": int(n)} for n in released)
            return {"pending": pending, "round": state["round"] + 1,
                    "release_dispatched": True, "expedited": expedited_seen}

        return {"pending": pending, "round": state["round"] + 1,
                "expedited": expedited_seen}

    def fan(state: PipelineState):
        cap = EXPEDITE_MAX_ROUNDS if state.get("expedited") else MAX_ROUNDS
        if state["round"] >= cap:
            log.warning("round cap reached (%d) - ending invocation", cap)
            return END
        # One run per (role, issue, repo) per round: two completions that chain
        # to the same follow-up (a cross-repo pair, a repeated decision) must
        # not start two agents on one issue and one workspace.
        items, seen = [], set()
        for i in state.get("pending") or []:
            k = (i["role"], int(i["issue"]), i.get("repo") or "")
            if k not in seen:
                seen.add(k)
                # A follow-up the chain chose (never the event's own role, which a
                # person or a label asked for) does not restart a role that keeps
                # ending where it began.
                if state["round"] > 0 and _stuck(engine, state, i):
                    continue
                items.append(i)
        if items:
            def target(i: dict[str, Any]) -> tuple[str, str]:
                full = i.get("repo") or ""
                if full and "/" in full:
                    owner, name = full.split("/", 1)
                    return owner, name
                return state["owner"], state["repo"]

            return [Send("run_role", RunItem(
                owner=target(i)[0], repo=target(i)[1], role=i["role"],
                issue=i["issue"], trigger=state.get("trigger", state["event_name"]),
                invocation=state.get("invocation", ""),
            ) | {"round": state["round"]}) for i in items]
        if state.get("release_issue") and not state.get("release_dispatched"):
            return "chain"
        return END

    builder = StateGraph(PipelineState)
    builder.add_node("route", route_node)
    builder.add_node("run_role", run_role_node)
    builder.add_node("chain", chain_node)
    builder.add_edge(START, "route")
    builder.add_conditional_edges("route", fan, ["run_role", "chain", END])
    builder.add_edge("run_role", "chain")
    builder.add_conditional_edges("chain", fan, ["run_role", "chain", END])
    return builder.compile(checkpointer=checkpointer)


def _stuck(engine: Engine, state: PipelineState, item: dict[str, Any]) -> bool:
    """True (and said once on the issue) when this follow-up would repeat a role
    whose last runs on the issue changed nothing."""
    full = item.get("repo") or f"{state['owner']}/{state['repo']}"
    try:
        runs = engine.ledger.list_runs(repo=full, issue=int(item["issue"]), limit=20)
    except Exception:  # noqa: BLE001 - a ledger hiccup must not stop the chain
        return False
    if not repeating(runs, item["role"]):
        return False
    owner, name = full.split("/", 1)
    report_repeat_stop(engine.port(owner, name), int(item["issue"]), item["role"])
    log.warning("not chaining %s on %s#%s: its last runs changed nothing", item["role"], full, item["issue"])
    return True


def run_link_base(engine: Engine, owner: str, repo: str) -> str:
    """Origin for the human-facing run link posted in GitHub comments.

    The Console renders a real page at /runs/{id}; the orchestrator's own
    endpoint is JSON-first (with an HTML fallback for browsers). Prefer the
    Console origin the dispatch registered for this repo, fall back to
    PUBLIC_BASE_URL.
    """
    origin_of = getattr(getattr(engine.app, "console", None), "console_origin", None)
    if callable(origin_of):
        origin = origin_of(owner, repo)
        if origin:
            return origin
    return engine.cfg.public_base_url


def ensure_epic_branches(engine: Engine, port: RepoPort, epic: int) -> None:
    """Before the Dispatcher releases anything: every affected repo of a
    cross-repo epic has `factory/epic-<epic>` where its policy wants one
    (Router.ensure_sibling_epic_branch). Never raises."""
    try:
        Router(port, engine.repo_config(port), port_for=engine.port,
               estate=engine.estate()).ensure_sibling_epic_branches(epic)
    except Exception:  # noqa: BLE001 - the Dispatcher still runs
        log.warning("could not check the epic branches of #%s", epic, exc_info=True)


def pr_base_for(engine: Engine, port: RepoPort, issue: int) -> str | None:
    """The base for a PR the engine opens on a task: its epic's branch.

    The implementer is told to base its PR on the epic branch, but when it
    leaves the PR to the engine the engine used the default branch, and a
    task's PR landed against main (beacon-api#238, 5 Nov 2026). None when
    the repo has no epic branches or the task's epic has none here.
    """
    try:
        if not engine.repo_config(port).epics:
            return None
        m = re.match(r"^(?:task|bug)\((\d+)\)", (port.get_issue(issue) or {}).get("title") or "")
        if not m:
            return None
        branch = f"factory/epic-{m.group(1)}"
        return branch if port.branch_exists(branch) else None
    except Exception:  # noqa: BLE001 - the default base is still a base
        log.warning("could not work out the PR base for #%s", issue, exc_info=True)
        return None


def build_environment(port: RepoPort, role: str, key: IssueKey | None,
                      staging_open: bool) -> IssueKey | None:
    """Which build environment a run works in, under issue workspaces.

    The Release Manager integrates, so it works where it integrates *into*:
    a task's release merges into its epic and takes the epic's environment
    (merges into one epic take turns); anything that writes to staging, or a
    release on an epic or a standalone issue, takes the repo's one staging
    environment (epics go onto staging one at a time). Every other role
    works in its own issue's environment. A cross-repo task keeps its own,
    even with staging open: its epic's release runs in the epic's home repo,
    and the task's run takes that repo's staging turn instead
    (`train_turn`), so the train moves one release at a time.
    """
    if key is None or role != "release":
        return key
    if not key.epic:
        return STAGING
    epic_repo, _, epic_no = key.epic.rpartition("#")
    if epic_repo != f"{port.owner}/{port.repo}":
        return key
    if staging_open:
        return STAGING
    if epic_no.isdigit():
        return IssueKey(int(epic_no))
    return key


def train_turn(port: RepoPort, role: str, key: IssueKey | None) -> tuple[str, str] | None:
    """The repo whose staging turn a cross-repo task's release waits for.

    A cross-repo epic's releases run in its home repo's staging environment.
    A release handed one of its tasks in a sibling repo works in the task's
    own environment, but takes the home repo's staging turn around the run,
    so it never runs beside the epic's own release. One staging turn per run
    keeps the lock order simple: nothing holds two.
    """
    if key is None or role != "release" or not key.epic:
        return None
    epic_repo = key.epic.rpartition("#")[0]
    if not epic_repo or epic_repo == f"{port.owner}/{port.repo}" or "/" not in epic_repo:
        return None
    owner, name = epic_repo.split("/", 1)
    return owner, name


def staging_policy(engine: Engine, port: RepoPort, role: str, issue: int) -> tuple[str, bool]:
    """The integration branch's name, and whether this run may write to it.

    Only the Release Manager may, and only behind a person's approval: gate GS
    on an epic at factory:epic-ready, or, where a repo has no epic branch, the
    person who started the release. The auto-advance map never starts that
    one (router.expedited_next).
    """
    cfg = engine.repo_config(port)
    branch = cfg.staging_branch or "staging"
    if role != "release":
        return branch, False
    if not cfg.epics:
        return branch, True
    iss = port.get_issue(issue) or {}
    labels = [(l if isinstance(l, str) else l.get("name")) for l in iss.get("labels", [])]
    # A run handed a task reads its epic: a fix landing on an epic that is
    # already on staging (§4b, cases run there) is re-integrated under the
    # approval that put the epic there, with no fresh GS.
    m = re.match(r"^task\((\d+)\)", iss.get("title") or "")
    if m:
        epic_no = int(m.group(1))
        epic_repo, body_no = epic_ref_from_body(iss.get("body"))
        epic_port = port
        if epic_repo and epic_repo != f"{port.owner}/{port.repo}" and body_no in (None, epic_no):
            owner, name = epic_repo.split("/", 1)
            epic_port = engine.port(owner, name)
        labels = [(l if isinstance(l, str) else l.get("name"))
                  for l in (epic_port.get_issue(epic_no) or {}).get("labels", [])]
        return branch, "factory:in-staging" in labels or EPIC_READY in labels
    return branch, EPIC_READY in labels


def branch_head(port: RepoPort, branch: str) -> str | None:
    try:
        return port.branch_sha(branch)
    except Exception:  # noqa: BLE001 - a check, not a reason to fail a run
        log.warning("could not read %s on %s/%s", branch, port.owner, port.repo, exc_info=True)
        return None


def staging_moved(engine: Engine, port: RepoPort, branch: str, before: str | None,
                  run_id: str) -> bool:
    """Did the branch move during a run that may not write to it?

    A branch that was missing may have been created, which is allowed, and a
    Release Manager run live on the repo accounts for a move by itself.
    """
    if before is None:
        return False
    after = branch_head(port, branch)
    if after is None or after == before:
        return False
    live = engine.ledger.list_runs(repo=f"{port.owner}/{port.repo}", active_only=True)
    return not any(r["role"] == "release" and r["id"] != run_id for r in live)


def factory_checkout(engine: Engine):
    """Where this engine's pinned factory checkout is, when it has one.

    The hand-off table ships with the factory repo, so it is read from the
    same checkout the role prompt comes from. A runner without a source (the
    fakes in the tests, a future runner that assembles prompts elsewhere)
    simply gets no table and no notice.
    """
    source = getattr(engine.runner, "source", None)
    return source.path() if source is not None and hasattr(source, "path") else None


def execute_role(engine: Engine, item: RunItem) -> dict[str, Any]:
    """One guarded role run — the whole Actions agent job as a function."""
    owner, repo, role, issue = item["owner"], item["repo"], item["role"], item["issue"]
    port = engine.port(owner, repo)
    # Whose subscription this run uses, before anything touches the issue: a run
    # that has to wait for its owner's token changes no label and starts nothing.
    try:
        credential = engine.credentials.for_issue(owner, repo, issue)
    except NeedsToken as wait:
        return wait_for_token(engine, port, item, wait)
    except Exception as e:  # noqa: BLE001 - CredentialUnavailable, or anything unexpected
        return credential_unavailable(engine, item, e)
    run_id = engine.ledger.start_run(repo=f"{owner}/{repo}", issue=issue, role=role,
                                     trigger=item.get("trigger", ""))
    run_started = dt.datetime.now(dt.UTC)
    run_url = f"{run_link_base(engine, owner, repo)}/runs/{run_id}"
    summary: dict[str, Any] = {"role": role, "issue": issue, "run_id": run_id,
                               "repo": f"{owner}/{repo}",
                               "round": item.get("round", 0)}
    log.info("role start role=%s repo=%s/%s#%s run=%s log=%s",
             role, owner, repo, issue, run_id, run_url)
    mark_in_progress(port, issue)
    transcript_path = engine.transcript_dir / f"{run_id}.log"
    live = LiveRunLog(transcript_path)

    def note(phase: str, **extra: Any) -> None:
        live.event("phase", phase)
        payload = {"phase": phase, **extra}
        engine.ledger.update_run(run_id, outcome="running",
                                 guards=json.dumps(payload),
                                 transcript_path=str(transcript_path))

    key: IssueKey | None = None  # the build environment, once known: read by `finally`
    try:
        try:
            note("resolving model")
            resolved = resolve_model(
                role, merged_models(load_models_config(port), engine.compass_models(owner, repo)),
                bind_probe(engine.probe, credential.env))
        except ModelResolutionError as e:
            live.event("error", str(e))
            engine.ledger.finish_run(run_id, outcome="error", error=str(e),
                                     transcript_path=str(transcript_path))
            report_failure(port, issue, role, run_url, reason=str(e))
            summary["status"] = "error"
            log.info("role finish role=%s repo=%s/%s#%s run=%s status=error reason=model",
                     role, owner, repo, issue, run_id)
            return summary
        extra = {"model": resolved.model, "fallbacks": resolved.fallbacks,
                 **({"fallback_reasons": resolved.reasons} if resolved.reasons else {})}
        engine.ledger.update_run(run_id, model=resolved.model,
                                 model_fallbacks=json.dumps(resolved.fallbacks))
        note("starting", **extra)
        # Start note before the no-op snapshot so it is not counted as the
        # role's own trace. Anyone watching the issue (or the Console card)
        # can follow the log without an Actions run.
        report_start(port, issue, role, run_url)
        before = snapshot(port, issue)
        if role == "dispatch":
            ensure_epic_branches(engine, port, issue)
        staging, staging_open = staging_policy(engine, port, role, issue)
        key = build_environment(port, role, engine.workspace_for(port, issue), staging_open)
        staging_before = branch_head(port, staging)
        home = train_turn(port, role, key)
        workspaces = getattr(engine.runner, "issue_workspaces", None)
        turn = (workspaces.hold(*home, STAGING, {"run_id": run_id, "role": role, "issue": issue, "repo": f"{owner}/{repo}"},
                                on_wait=lambda: note("waiting for the train's staging turn", **extra))
                if home and workspaces is not None else contextlib.nullcontext())
        with turn:
            outcome = engine.runner.run(
                owner=owner, repo=repo, role=role, issue=issue, model=resolved.model,
                github_token=engine.token_for_role(owner, repo),
                on_phase=lambda phase: note(phase, **extra),
                on_output=live.write,
                staging_open=staging_open, integration_branch=staging,
                attachment_issues=attachment_targets(port, f"{owner}/{repo}", issue),
                run_id=run_id,
                agent_env=credential.env,
                pr_base=pr_base_for(engine, port, issue),
                **({"simulate": simulate_of(engine, port)} if role == "release" else {}),
                **({"workspace": key} if key else {}))
        # The role may have run for the better part of an hour; everything from
        # here on needs a token that is good now, not one that was good then.
        engine.refresh_token_before_guards(owner, repo)
        traced = verify_no_op(port, issue, before, role)
        if outcome.status == "success" and traced:
            # A question on the epic holds it, so the person's reply is what
            # restarts the stage (FACTORY.md §1a rule 13).
            block_on_questions(port, issue, role, before.comments)
        error: str | None = None
        if outcome.status == "success" and traced:
            status = "success"
        elif outcome.status == "success":
            status = "no_op"  # exit 0 but nothing visible happened: fail it
            error = no_op_reason(role, issue)
        elif outcome.status == "timeout":
            status = "timeout"
            error = f"Role '{role}' exceeded the {engine.cfg.role_timeout_seconds}s wall clock."
        else:
            status = outcome.status
            # A usage limit reads as a bare non-zero exit; say what it was and
            # when it resets, which is also what the reconciler restarts on.
            error = usage_limit_error(outcome.transcript) or outcome.error or (
                f"Claude exited {outcome.exit_code}."
                if outcome.exit_code is not None else f"Role '{role}' failed.")
        body = outcome.transcript or ""
        if error:
            body = f"{error}\n\n--- agent transcript ---\n\n{body}".strip()
            live.event("error", error)
        live.replace_transcript(body)
        live.event("phase", "finished")
        guards = {"before": before.__dict__, "trace": traced, "phase": "finished",
                  "model": resolved.model, "fallbacks": resolved.fallbacks,
                  **({"fallback_reasons": resolved.reasons} if resolved.reasons else {})}
        try:
            # What the run left the issue at, beside what it found: two runs in a
            # row that moved nothing stop the automatic re-runs (guards.repeating).
            guards["after_state"] = factory_state(port, issue)
        except Exception:  # noqa: BLE001 - a missing reading only weakens the loop guard
            log.warning("could not read the state #%s ended in", issue, exc_info=True)
        # The hook stops the usual ways onto the integration branch; this
        # catches the rest, by looking at the branch itself.
        if not staging_open and staging_moved(engine, port, staging, staging_before, run_id):
            guards["staging_moved"] = True
            report_staging_moved(port, issue, role, staging, run_url)
        usage = getattr(outcome, "usage", None)
        if usage:
            # Whose subscription it was, so GET /usage can show each person
            # their own session window.
            login = credential.user.get("login")
            guards["usage"] = {**usage, "login": login} if login else usage
        conversation = getattr(outcome, "conversation", None)
        if isinstance(conversation, dict):
            guards["conversation"] = conversation  # did this run continue the last one?
        # FACTORY.md §1a, report-only: how readable were this run's comments?
        writing = score_new_comments(port, issue, before.comments, factory_checkout(engine))
        if writing:
            guards["writing"] = writing
            ws = writing["summary"]
            log.info("writing role=%s repo=%s/%s#%s ok=%s/%s words_max=%s",
                     role, owner, repo, issue, ws.get("ok"), ws.get("comments"),
                     ws.get("words_max"))
        # An issue the run filed must lead back to whoever started this work,
        # or it waits for an owner forever (filed_from.py).
        filed = link_filed_issues(port, repo_full=f"{owner}/{repo}", issue=issue,
                                  since=run_started)
        if filed:
            guards["filed"] = filed
        # FACTORY.md §6c: where the repo's CI is the factory, QA's verdict is
        # the check, posted on the PR's head commit as `factory/tests`.
        if role == "qa" and status == "success":
            ci = post_qa_status(port, issue, run_url)
            if ci:
                guards["ci"] = ci
        engine.ledger.finish_run(run_id, outcome=status, model=resolved.model,
                                 model_fallbacks=resolved.fallbacks, guards=guards,
                                 transcript_path=str(transcript_path), error=error)
        if status != "success":
            report_failure(port, issue, role, run_url, reason=error)
        else:
            # Every run leaves the issue saying what is expected next. The
            # role has just moved the label (or deliberately not), so this
            # reads the state it actually ended in rather than the one the
            # run started from.
            report_next_step(port, issue, role, factory_checkout(engine),
                             port_for=engine.port)
        summary["status"] = status
        log.info("role finish role=%s repo=%s/%s#%s run=%s status=%s traced=%s",
                 role, owner, repo, issue, run_id, status, traced)
        return summary
    except Exception as e:  # noqa: BLE001 - a crashed run must still report + unmark
        log.exception("role crashed role=%s repo=%s/%s#%s run=%s",
                      role, owner, repo, issue, run_id)
        # A crash after a long role leaves the same stale-token problem, and
        # reporting it is the one call that must land: a failure nobody can
        # see is worse than the failure.
        engine.refresh_token_before_guards(owner, repo)
        crash = f"{type(e).__name__}: {e}"
        live.event("error", crash)
        engine.ledger.finish_run(run_id, outcome="error", error=crash,
                                 transcript_path=str(transcript_path))
        report_failure(port, issue, role, run_url, reason=crash)
        summary["status"] = "error"
        return summary
    finally:
        clear_in_progress(port, issue)
        if role == "release":
            start_held_back_run(engine, port, issue, key)


def wait_for_token(engine: Engine, port: RepoPort, item: RunItem,
                   wait: NeedsToken) -> dict[str, Any]:
    """The run cannot start: its owner has no subscription token in Compass yet
    (or the work has no owner). Nothing on the issue changes but one comment.

    The ledger keeps one `needs-token` row per wait: a later attempt while the
    issue still waits refreshes that row rather than adding another, so the
    run history (and the repeat guard that reads it) is not buried. A new wait
    gets a new row and says so once on the issue. Reconcile retries a waiting
    role on its sweep, and Compass starts it again when the token is saved.
    """
    owner, repo, role, issue = item["owner"], item["repo"], item["role"], item["issue"]
    full = f"{owner}/{repo}"
    now = dt.datetime.now(dt.UTC)
    who = {k: wait.user[k] for k in ("login", "name") if wait.user.get(k)}
    latest = engine.ledger.list_runs(repo=full, issue=issue, limit=1)
    prev = latest[0] if latest else None
    if prev and prev.get("outcome") == NEEDS_TOKEN and prev.get("finished_at") is not None:
        try:
            g = json.loads(prev.get("guards") or "{}")
        except ValueError:
            g = {}
        guards = {"missing": wait.missing, "user": who,
                  "waiting_since": g.get("waiting_since") or now.isoformat(),
                  "attempts": int(g.get("attempts") or 1) + 1}
        run_id = prev["id"]
        engine.ledger.update_run(run_id, role=role, trigger=item.get("trigger", ""),
                                 error=wait.message, guards=json.dumps(guards),
                                 started_at=now, finished_at=now)
        fresh = False
    else:
        run_id = engine.ledger.start_run(repo=full, issue=issue, role=role,
                                         trigger=item.get("trigger", ""))
        engine.ledger.finish_run(run_id, outcome=NEEDS_TOKEN, error=wait.message,
                                 guards={"missing": wait.missing, "user": who,
                                         "waiting_since": now.isoformat(), "attempts": 1})
        fresh = True
    if fresh:
        report_waiting_for_token(port, issue, ROLE_WORD.get(role, role), wait)
    log.info("role waits role=%s repo=%s#%s run=%s missing=%s: %s",
             role, full, issue, run_id, wait.missing, wait.message)
    return {"role": role, "issue": issue, "run_id": run_id, "repo": full,
            "round": item.get("round", 0), "status": NEEDS_TOKEN}


def credential_unavailable(engine: Engine, item: RunItem, e: Exception) -> dict[str, Any]:
    """Compass could not be asked whose token to use: a transient failure.

    Recorded on the ledger so the run shows in Compass, but no comment and no
    label: the reconcile sweep starts the role again once Compass answers
    (reconcile.run_kind reads it as `unavailable`, never as the role failing).
    There is no fallback to any other credential.
    """
    owner, repo, role, issue = item["owner"], item["repo"], item["role"], item["issue"]
    full = f"{owner}/{repo}"
    reason = str(e) if isinstance(e, CredentialUnavailable) else str(
        CredentialUnavailable(f"{type(e).__name__} while asking"))
    run_id = engine.ledger.start_run(repo=full, issue=issue, role=role,
                                     trigger=item.get("trigger", ""))
    engine.ledger.finish_run(run_id, outcome="error", error=reason)
    log.warning("role not started role=%s repo=%s#%s run=%s: %s", role, full, issue, run_id, reason)
    return {"role": role, "issue": issue, "run_id": run_id, "repo": full,
            "round": item.get("round", 0), "status": "error"}


def simulate_of(engine: Engine, port: RepoPort) -> dict[str, Any] | None:
    """The repo's simulated environment, or None (also when its settings cannot be read)."""
    try:
        return engine.repo_config(port).simulate
    except Exception:  # noqa: BLE001 - without it a release simply does not hold back
        log.warning("could not read the testing settings of %s/%s", port.owner, port.repo, exc_info=True)
        return None


def start_held_back_run(engine: Engine, port: RepoPort, issue: int, key: IssueKey | None) -> None:
    """After a release on staging: start the simulated run a held-back batch waits for.

    Only once no other release holds or waits for this staging, and only when the integration
    branch's head was merged with `Sim-scenarios: later` (sim_batch.py). Never raises.
    """
    if key is None or not key.staging:
        return
    workspaces = getattr(engine.runner, "issue_workspaces", None)
    if workspaces is None or workspaces.busy(port.owner, port.repo, key):
        return
    try:
        cfg = engine.repo_config(port)
        simulate = cfg.simulate
        if simulate is None:
            return
        start_batch_run(port, simulate, cfg.staging_branch, engine.port,
                        getattr(engine, "sim_batch_started", set()))
    except BatchRunError as e:
        log.warning("could not start the held-back simulated run on %s/%s: %s", port.owner, port.repo, e)
        try:
            port.create_comment(issue, how_to_start(port, simulate, e.head, e.error))
        except Exception:  # noqa: BLE001
            log.warning("could not say so on #%s", issue, exc_info=True)
    except Exception:  # noqa: BLE001 - a missed batch run waits for the next deploy, never fails a run
        log.warning("checking for a held-back simulated run on %s/%s failed", port.owner, port.repo,
                    exc_info=True)


# ----------------------------------------------------------------- wiring
def thread_id_for(event_name: str, payload: dict[str, Any]) -> str:
    repo = (payload.get("repository") or {}).get("full_name", "unknown/unknown")
    issue = (payload.get("issue") or {}).get("number")
    if issue is None:
        issue = (payload.get("inputs") or {}).get("issue_number", "repo")
    return f"{repo}#{issue}"


def make_checkpointer(database_url: str):
    """SQLite or Postgres checkpointing from the same DATABASE_URL as the ledger."""
    if database_url.startswith("sqlite"):
        import sqlite3

        from langgraph.checkpoint.sqlite import SqliteSaver
        path = database_url.split("///", 1)[-1] or ":memory:"
        return SqliteSaver(sqlite3.connect(f"{path}.graph" if path != ":memory:" else path,
                                           check_same_thread=False))
    if database_url.startswith("postgres"):
        from langgraph.checkpoint.postgres import PostgresSaver
        url = database_url.replace("postgresql+psycopg://", "postgresql://")
        saver = PostgresSaver.from_conn_string(url)
        saver.setup()
        return saver
    return None


def settle_deploys(engine: Engine, full: str) -> int:
    """Ship `full`'s epics whose production deploys have succeeded (prod_deploy.py).
    One repo's trouble is logged, never raised: the next sweep looks again."""
    try:
        owner, repo = full.split("/", 1)
        port = engine.port(owner, repo)
        if not claim.claim_check(port, engine.cfg.engine_name):
            return 0
        return Router(port, engine.repo_config(port), port_for=engine.port, estate=engine.estate(),
                      factory_checkout=factory_checkout(engine)).settle_deploys()
    except Exception:  # noqa: BLE001
        log.warning("settling the production deploys of %s failed", full, exc_info=True)
        return 0


class Processor:
    """webhook delivery -> claim check -> graph invocation on the issue's thread."""

    def __init__(self, engine: Engine, graph):
        self.engine = engine
        self.graph = graph

    def __call__(self, event_name: str, payload: dict[str, Any]) -> None:
        repository = payload.get("repository") or {}
        full = repository.get("full_name") or ""
        if "/" not in full:
            log.info("event without a repository - ignoring")
            return
        owner, repo = full.split("/", 1)
        inputs = payload.get("inputs") or {}
        # Register the re-mint route before adopting the token, so a token that
        # is already spent by the time the queue reaches it can be replaced
        # rather than used once and 401'd.
        console = getattr(self.engine.app, "console", None)
        if console is not None:
            console.register(owner, repo, inputs.get("console_url"),
                             inputs.get("installation_id"))
        token = inputs.get("github_token")
        if token and hasattr(self.engine.app, "cache_token"):
            self.engine.app.cache_token(
                owner, repo, token,
                expires_at=inputs.get("github_token_expires_at"))
        if event_name == "issues" and payload.get("action") == "closed":
            # A closed issue's copy is dead weight whoever drives the repo —
            # this runs before the claim check, and routing never needs it.
            number = (payload.get("issue") or {}).get("number")
            if isinstance(number, int):
                self.engine.discard_workspaces(owner, repo, number)
        port = self.engine.port(owner, repo)
        if not claim.claim_check(port, self.engine.cfg.engine_name):
            return
        if event_name == "status":
            # A simulated run finished (FACTORY.md §4b, Simulated cases): its verdicts go on the
            # cases. No role runs for a status, so the graph is not entered.
            if payload.get("state") in sim_results.FINAL and payload.get("sha"):
                try:
                    sim_results.record(port, sha=payload["sha"], context=payload.get("context"),
                                       port_for=self.engine.port)
                except Exception:  # noqa: BLE001 - the sweep reads the same result later
                    log.exception("Could not record the simulated run on %s/%s", owner, repo)
                # A production deploy finished (prod_deploy.py): the epics waiting for it may
                # live in any repo of the estate.
                try:
                    if payload.get("context") and payload["context"] == prod_deploy.context_of(port):
                        for full in {f"{owner}/{repo}", *self.engine.estate()}:
                            settle_deploys(self.engine, full)
                except Exception:  # noqa: BLE001 - the sweep reads the same result later
                    log.exception("Could not settle the production deploy of %s/%s", owner, repo)
            return
        issue_n = (payload.get("issue") or {}).get("number")
        if issue_n is None:
            issue_n = (payload.get("inputs") or {}).get("issue_number")
        thread = thread_id_for(event_name, payload)
        log.info("invoke graph event=%s action=%s repo=%s/%s issue=%s thread=%s",
                 event_name, payload.get("action", ""), owner, repo, issue_n or "-", thread)
        state: PipelineState = {
            "event_name": "workflow_dispatch" if event_name == "workflow_dispatch" else event_name,
            "payload": payload, "owner": owner, "repo": repo,
            "trigger": f"{event_name}:{payload.get('action', '')}",
        }
        config = {"configurable": {"thread_id": thread}}
        self.graph.invoke(state, config=config)
