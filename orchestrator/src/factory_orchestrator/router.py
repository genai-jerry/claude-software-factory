"""The factory routing decision table, ported from the Actions engine.

This is a line-faithful port of the `route` and `release-chain` script
bodies in `.github/workflows/factory-pipeline.yml`. Parity is enforced by
the shared conformance fixtures (`orchestrator/conformance/fixtures/`),
which both implementations run in CI — when routing behaviour changes, the
fixtures and BOTH routers move in one PR. Reply texts are copied verbatim:
they are part of the visible trace contract.

The router mutates GitHub through a :class:`~.github_app.RepoPort` exactly
where the JS router calls the REST API, and returns the decision. It never
runs a role itself — the graph does that — and it contains no claim check:
whether this engine should be acting at all is decided by
:mod:`factory_orchestrator.claim` before routing.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from . import prod_deploy
from .github_app import RepoPort, parse_json_or_empty

log = logging.getLogger("factory-orchestrator.router")

RELEASE_KIND = "factory:release"
FAST_TRACK = "factory:fast-track"
FAST_TRACK_DONE = "<!-- factory-fast-track-done -->"
PROFILE_KIND = "factory:profile"
PROFILE_TITLE = "Factory: repo profile"
#: Where a profile goes stale from (FACTORY.md §2c): manifests, lockfiles, CI
#: workflows and tool config. The same list as the Actions caller stub's
#: `on.push.paths` (templates/workflows/factory-pipeline.yml); a test keeps the
#: two equal. The stub filters before the router runs; the orchestrator is sent
#: every push, so the router has to filter it here.
PROFILE_PATHS = (
    "package.json", "**/package.json", "pnpm-lock.yaml", "package-lock.json",
    "yarn.lock", "pyproject.toml", "requirements*.txt", "go.mod", "Cargo.toml",
    "pom.xml", "build.gradle*", "Gemfile", "composer.json", "Makefile",
    "Dockerfile", "docker-compose*.yml", ".github/workflows/**",
)
IN_PROGRESS = "factory:in-progress"
EXPEDITE = "factory:expedite"
EPIC_READY = "factory:epic-ready"
ORTHOGONAL = [IN_PROGRESS, EXPEDITE, "factory:blocked"]
AGENT_MARK = "<!-- factory-agent -->"
IN_STAGING = "factory:in-staging"
DEPLOYED = "factory:deployed"
#: A promotion PR's title (commands/release.md step 10): the epics riding it.
#: In a repo that is not the epic's home the numbers are the home repo's, and
#: the body names them in full (`owner/repo#N`).
PROMOTION_TITLE = re.compile(r"^release\(([\d,\s#]+)\)\s*:")

#: A gate whose own approver key is absent or empty borrows another's list.
#: GS is the only one: an estate that has not adopted `staging` keeps
#: releasing to staging under whoever already owns the production go.
GATE_FALLBACK = {"staging": "release", "testers": "implementation"}

#: The auto-advance map (FACTORY.md §4a): the state an expedited issue is in,
#: and what runs instead of waiting for a human. `gate:*` entries are the two
#: that approve a gate before running their role — see `Router.approve_gate`.
#: Every state absent from this map is a state expedite does not advance:
#: intake and backlog (upstream of the spec), `factory:epic-ready` and
#: `factory:in-staging` (gates GS and G3, which it must never open), and the
#: terminal ones.
EXPEDITE_MAP = {
    "factory:spec-ready": "gate:spec",
    "factory:design-ready": "gate:design",
    "factory:ready": "implementer",
    "factory:in-review": "reviewer",
    "factory:in-test": "qa",
    "factory:ready-to-ship": "release",
}


def expedited_next(state: str | None, epics: bool) -> str | None:
    """What an expedited issue at `state` does on its own, or None.

    `epics` is the branch policy (§6b). It gates exactly one row: with no epic
    branch, the Release Manager's first merge lands on the integration branch
    and *is* the staging deploy, so the chain stops at `factory:ready-to-ship`
    rather than shipping without gate GS. With an epic branch, phase 1 merges
    onto the factory's own scratch branch and is safe to run unattended.
    """
    role = EXPEDITE_MAP.get(state or "")
    if role == "release" and not epics:
        return None
    return role


def is_expedited(port: RepoPort, issue: dict[str, Any],
                 port_for: Callable[[str, str], RepoPort] | None = None) -> bool:
    """True when this issue advances itself (FACTORY.md §4a).

    The marker lives on the epic and is deliberately never copied onto tasks —
    a copy drifts the moment somebody takes expedite off the epic — so a task
    looks its epic up: `task(<n>)` gives the number, and a qualified `Part of
    owner/repo#n` marker gives the repo when the epic lives elsewhere (§7).
    A cross-repo lookup this engine cannot make returns False: the un-expedited
    path asks a human, which is the safe way to be wrong.
    """
    if EXPEDITE in _names(issue.get("labels")):
        return True
    m = re.match(r"^task\((\d+)\)", issue.get("title") or "")
    if not m:
        return False
    epic = int(m.group(1))
    epic_repo, body_number = epic_ref_from_body(issue.get("body"))
    if body_number is not None and body_number != epic:
        epic_repo = None  # the title is authoritative for the number (§7)
    target = port
    if epic_repo and epic_repo != f"{port.owner}/{port.repo}":
        if port_for is None:
            log.warning("Task #%s belongs to epic %s#%s in another repo and this "
                        "engine has no cross-repo access - treating it as not expedited",
                        issue.get("number"), epic_repo, epic)
            return False
        owner, name = epic_repo.split("/", 1)
        target = port_for(owner, name)
    try:
        parent = target.get_issue(epic) or {}
    except Exception:  # noqa: BLE001 - an unreadable epic is not an expedited one
        log.warning("Could not read epic #%s for task #%s", epic, issue.get("number"))
        return False
    return EXPEDITE in _names(parent.get("labels"))


@dataclass
class RouteResult:
    role: str = "none"
    issue: str = ""
    issues: list[str] = field(default_factory=list)
    release_issue: str = ""
    #: owner/name the role runs against, when that is not the event's own
    #: repo. A cross-repo epic (FACTORY.md §7) keeps its tasks in one repo and
    #: the epic in another, and the role that answers a task event then has to
    #: run over there. Empty means "the repo the event came from".
    repo: str = ""
    #: Per-issue overrides of `repo`, index-aligned with `issues`; `""` means
    #: "use `repo`". One decision can span repos — an expedited cross-repo
    #: epic starts every affected repo's parked tasks in the same pass — and a
    #: single `repo` cannot say that. A list rather than a lookup by number,
    #: because two repos can each hold a task with the same number. Empty
    #: (the common case) means every issue runs in `repo`.
    issue_repos: list[str] = field(default_factory=list)


@dataclass
class RepoConfig:
    """Parsed contents of the consuming repo's factory config files."""

    release: dict[str, Any] = field(default_factory=dict)
    approvers: dict[str, Any] = field(default_factory=dict)
    branches: dict[str, Any] = field(default_factory=dict)
    #: `.github/factory-testing.json` (FACTORY.md §4b). Absent or unparseable
    #: means system tests are off, and every decision behaves as it did
    #: before §4b existed.
    testing: dict[str, Any] = field(default_factory=dict)
    #: `.factory/profile.json`. Only `branches.staging` is read here, and only
    #: to resolve the integration branch's NAME for a repo that calls it
    #: something other than the org's policy value (FACTORY.md §6a).
    profile: dict[str, Any] = field(default_factory=dict)

    @property
    def gating(self) -> bool:
        return (self.release.get("gating") or "none") == "milestone"

    @property
    def epics(self) -> bool:
        """Epic-branch policy (FACTORY.md §6b): absent file or key is False."""
        return self.branches.get("epics") is True

    @property
    def staging_branch(self) -> str | None:
        """The repo's integration branch, or None when it has none (§6a).

        Two sources, no ambiguity: the policy file says *whether* the step
        runs and what the org calls the branch; the profile overrides only
        the *name*, for a repo whose branch is genuinely called something
        else. `required: false` with no profile name means this repo opted
        out of staging entirely — the caller then keeps default-branch
        routing, which is the one case where documents still land there.
        """
        override = (self.profile.get("branches") or {}).get("staging")
        if isinstance(override, str) and override:
            return override
        if self.branches.get("required") is False:
            return None
        name = self.branches.get("staging")
        return name if isinstance(name, str) and name else "staging"

    @property
    def system_tests(self) -> bool:
        """System tests are opt-in (§4b): only an explicit true turns them on."""
        return self.testing.get("system_tests") is True

    @property
    def simulate(self) -> dict[str, Any] | None:
        """The repo's simulated environment (§4b, Simulated cases), or None when it has none.

        Only a block naming at least its scenario pack and the commit status its run posts counts:
        anything less could neither be written to nor read back."""
        block = self.testing.get("simulate")
        if not self.system_tests or not isinstance(block, dict):
            return None
        if not all(isinstance(block.get(k), str) and block.get(k) for k in ("pack", "status_context")):
            return None
        return block

    @property
    def bug_reports(self) -> bool:
        """Bug reports (§4c), which ride on the system tests policy.

        Absent, the key follows `system_tests`: a repo that turned the cases
        on gets the bugs with them. An explicit value wins either way, so a
        repo can keep the cases without the bugs, or run exploratory testing
        with bugs and no written plan.
        """
        v = self.testing.get("bug_reports")
        return self.system_tests if not isinstance(v, bool) else v

    @property
    def test_mode(self) -> str:
        """`"gate"` (the default when the file is present) or `"advisory"`.

        Decides only whether open cases hold an epic short of
        `factory:epic-ready`. It says nothing for a repo with no epic branch,
        where the cases only become runnable after gate GS has been opened.
        """
        return "advisory" if self.testing.get("mode") == "advisory" else "gate"

    @property
    def run_on(self) -> str:
        """Where a human runs the cases (§4b): `"epic"` (the default) or `"staging"`.

        Only the exact string `"staging"` moves them: under it the epic
        reaches `factory:epic-ready` on assembly alone, gate GS puts it on
        staging, and the cases are released as the tasks they depend on reach
        `factory:in-staging`. Their verdicts are then evidence at G3, never a
        hold — the posture a repo with no epic branch has always had.
        """
        return "staging" if self.testing.get("run_on") == "staging" else "epic"

    @property
    def cases_run_on_staging(self) -> bool:
        """True when a case's code first reaches a tester on staging.

        Either there is no epic branch to run it on, or the policy says so.
        The "assembled" state a case waits for is then `factory:in-staging`.
        """
        return not self.epics or self.run_on == "staging"

    @property
    def exempt_labels(self) -> list[str]:
        v = self.release.get("exempt_labels")
        return v if isinstance(v, list) else ["factory:fast-track"]

    @property
    def auto_tracker(self) -> bool:
        return self.release.get("auto_create_release_issue") is not False

    def approver_list(self, gate: str) -> list[str]:
        # A gate with no list of its own falls back where GATE_FALLBACK says
        # (only GS does), and then to empty — which every caller reads as
        # "any owner, member or collaborator".
        for key in (gate, GATE_FALLBACK.get(gate)):
            if key is None:
                continue
            v = self.approvers.get(key)
            names = [x for x in v if isinstance(x, str)] if isinstance(v, list) else []
            if names:
                return names
        return []


#: "Part of owner/repo#250" — the qualified parent marker (FACTORY.md §7).
#: The unqualified forms mean the task's own repo.
_EPIC_REF_RE = re.compile(
    r"(?:^|\n)\s*(?:part of|parent|epic)\s*:?\s*"
    r"(?:https?://[^/\s]+/([\w.-]+)/([\w.-]+)/issues/(\d+)"
    r"|([\w.-]+)/([\w.-]+)#(\d+)"
    r"|#(\d+))",
    re.IGNORECASE,
)


def epic_ref_from_body(body: str | None) -> tuple[str | None, int | None]:
    """The epic an issue body points at, as (owner/repo or None, number)."""
    m = _EPIC_REF_RE.search(body or "")
    if not m:
        return None, None
    if m.group(3):
        return f"{m.group(1)}/{m.group(2)}", int(m.group(3))
    if m.group(6):
        return f"{m.group(4)}/{m.group(5)}", int(m.group(6))
    return None, int(m.group(7))


def _sender_is_app(payload: dict[str, Any]) -> bool:
    """True when the actor is a GitHub App rather than a person.

    `sender.type` is what GitHub sets; the `[bot]` login suffix is the
    fallback for payloads (and fixtures) that carry only a login.
    """
    sender = payload.get("sender") or {}
    login = sender.get("login") or ""
    return sender.get("type") == "Bot" or login.endswith("[bot]")


def _names(labels: list[Any] | None) -> list[str]:
    return [(l if isinstance(l, str) else l.get("name")) for l in (labels or [])]


def _task_started(labels: list[str]) -> bool:
    """Whether a task has gone past `factory:ready`: a run is live on it, or
    it carries any later state. Its PR may then already target a branch."""
    if IN_PROGRESS in labels:
        return True
    return any(x.startswith("factory:") and x not in ORTHOGONAL and x != "factory:ready"
               for x in labels)


#: System test case states (FACTORY.md §4b). Ordinary states, but they only
#: ever sit on a `test(<epic>)` sub-issue — a case a human runs against the
#: assembled epic. No role is ever started on one, which is why none of them
#: appears in EXPEDITE_MAP.
MANUAL_TEST = "factory:manual-test"
TEST_PASSED = "factory:test-passed"
TEST_FAILED = "factory:test-failed"
#: A case a staging approver chose not to run (`Skip tests`, §4b). Terminal,
#: like a pass; the gate carries it as evidence rather than a verdict.
TEST_SKIPPED = "factory:test-skipped"
#: The epic states in which `Skip tests` is accepted: the plan is merged and
#: the cases exist, from the first task landing through the staging window.
SKIP_ACCEPT_STATES = ("factory:design-approved", EPIC_READY, "factory:in-staging")

#: Code states, refused on a system test case: applying one would put an
#: implementer, reviewer or QA run on a document.
CODE_STATES = ("factory:ready", "factory:in-review", "factory:in-test",
               "factory:ready-to-ship", "factory:on-epic")

#: The epic states from which a system test plan may still be adopted (§4b).
#: Earlier there is no task breakdown to derive `Depends on:` from; later the
#: work has shipped.
ADOPTABLE_STATES = ("factory:planned", "factory:design-ready",
                    "factory:design-approved", EPIC_READY, "factory:in-staging")

#: Bug reports (FACTORY.md §4c). `factory:bug` is a KIND marker: it stays on
#: the report for life and never reads as a state. The three states below only
#: ever sit on a `bug(<epic>)` sub-issue — a defect a tester found in an epic
#: the factory has built and not yet shipped. No role is ever started on one,
#: which is why none of them appears in EXPEDITE_MAP; the *fix* is an ordinary
#: task and carries the ordinary code states.
BUG_KIND = "factory:bug"
BUG_OPEN = "factory:bug-open"
BUG_RETEST = "factory:bug-retest"
BUG_VERIFIED = "factory:bug-verified"
BUG_STATES = (BUG_OPEN, BUG_RETEST, BUG_VERIFIED)

#: The epic states a bug may be raised against (§4c): from the first task
#: landing through the staging window. Earlier nothing has been built to be
#: wrong — that is a requirement, and intake is upstream; later the change has
#: left the factory, and that is a new issue or an incident.
BUG_ACCEPT_STATES = ("factory:design-approved", EPIC_READY, "factory:in-staging")

#: The longest a report's first line may run before it stops being a title.
BUG_TITLE_MAX = 80

_BUG_TITLE_RE = re.compile(r"^bug\((\d+)\):\s*(.*)$", re.IGNORECASE)

#: The `Bug` control. Only the FIRST line of the comment is matched, and
#: everything after it is the report — this is the one factory control that
#: reads past its own line (§4c), because a bug without what the tester saw is
#: a round trip. The strictness moves to that first line instead: exactly
#: `Bug`, or `Bug: <title>` / `Bug — <title>`. "Bug fix pushed" is a comment.
_BUG_CONTROL_RE = re.compile(r"^\s*bug\s*(?:[:\u2013\u2014-]\s*(.*?))?\s*$", re.IGNORECASE)

#: Where a filed `factory:bug` issue names its epic. The issue form writes a
#: `### Epic` heading with the number underneath; a human writing it by hand
#: writes `Epic: #123`. Both, and the `Part of` marker every factory sub-issue
#: carries, resolve here. Anchored on the keyword so a version number or a
#: case reference elsewhere in the body is never mistaken for the epic.
_BUG_EPIC_RE = re.compile(
    r"(?:^|\n)[ \t]*#{0,6}[ \t]*(?:epic|found in|part of|parent|against)\b[ \t]*:?[ \t]*\n{0,2}[ \t]*"
    r"(?:https?://[^/\s]+/([\w.-]+)/([\w.-]+)/issues/(\d+)"
    r"|([\w.-]+)/([\w.-]+)#(\d+)"
    r"|#?(\d+))",
    re.IGNORECASE)


def _is_bug_title(title: str | None) -> bool:
    """A bug report sub-issue: `bug(<epic>): <title>` (§4c)."""
    return bool(_BUG_TITLE_RE.match(title or ""))


def _bug_of(title: str | None) -> tuple[int | None, str]:
    """(epic number, report title) from a bug sub-issue's title."""
    m = _BUG_TITLE_RE.match(title or "")
    if not m:
        return None, ""
    return int(m.group(1)), (m.group(2) or "").strip()


def _bug_control(body: str | None) -> tuple[str, str] | None:
    """(title, report) from a `Bug` comment, or None when it is not one.

    Without an explicit title the report's first line becomes one, which is
    what a tester who typed `Bug` and then wrote what they saw meant.
    """
    lines = (body or "").replace("\r\n", "\n").split("\n")
    m = _BUG_CONTROL_RE.match(lines[0] if lines else "")
    if not m:
        return None
    report = "\n".join(lines[1:]).strip()
    title = (m.group(1) or "").strip()
    if not title and report:
        title = report.split("\n")[0].strip().lstrip("-*# ").strip()
    if len(title) > BUG_TITLE_MAX:
        title = title[:BUG_TITLE_MAX].rstrip() + "…"
    return title, report


def bug_epic_from_body(body: str | None) -> tuple[str | None, int | None]:
    """The epic a filed bug report names, as (owner/repo or None, number)."""
    m = _BUG_EPIC_RE.search(body or "")
    if not m:
        return None, None
    if m.group(3):
        return f"{m.group(1)}/{m.group(2)}", int(m.group(3))
    if m.group(6):
        return f"{m.group(4)}/{m.group(5)}", int(m.group(6))
    return None, int(m.group(7))


def quoted(text: str | None) -> str:
    """A report as a blockquote, so the tester's words stay theirs."""
    return "\n".join("> " + line for line in (text or "").strip().split("\n"))


_CASE_RE = re.compile(r"^test\((\d+)\):\s*(ST-\d+)?\s*(.*)$")
_BLOCKED_BY_RE = re.compile(r"(?:^|\n)\s*blocked by\s*#(\d+)", re.IGNORECASE)


def _is_test_title(title: str | None) -> bool:
    """A system test case sub-issue: `test(<epic>): ST-<n> <title>` (§4b)."""
    return bool(re.match(r"^test\(\d+\)", title or ""))


def _case_of(title: str | None) -> tuple[int | None, str | None, str]:
    """(epic number, case id, case title) from a test sub-issue's title."""
    m = _CASE_RE.match(title or "")
    if not m:
        return None, None, ""
    return int(m.group(1)), m.group(2), (m.group(3) or "").strip()


def _is_epic_issue(issue: dict[str, Any], labels: list[str]) -> bool:
    """True when this issue is an epic — a requirement the factory builds.

    Everything else that carries a `factory:*` label is one of the kinds the
    pipeline treats specially, and none of them owns an epic branch.
    """
    title = issue.get("title") or ""
    return not (RELEASE_KIND in labels or PROFILE_KIND in labels or FAST_TRACK in labels
                or _is_task_title(title) or _is_test_title(title) or _is_bug_title(title))


def _kind_of(issue: dict[str, Any], labels: list[str]) -> str:
    """What an issue is, for a refusal that has to name it."""
    title = issue.get("title") or ""
    if RELEASE_KIND in labels:
        return "a release tracker"
    if PROFILE_KIND in labels:
        return "this repository's profile issue"
    if FAST_TRACK in labels:
        return "a fast-track issue, which has no epic branch"
    if _is_task_title(title):
        return "a task sub-issue"
    if _is_test_title(title):
        return "a system test case"
    if _is_bug_title(title):
        return "another bug report"
    return "not an epic"


def _glob_re(pattern: str) -> re.Pattern[str]:
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(f"^{out}$")


_PROFILE_PATH_RES = tuple(_glob_re(p) for p in PROFILE_PATHS)


def push_touches_profile(payload: dict[str, Any]) -> bool:
    """True when a push changed a path the profile can go stale from.

    A payload with no commit file lists (a branch creation, a hand-made test
    event) counts as relevant: checking once too often is cheap, never
    checking is not.
    """
    commits = payload.get("commits")
    if not isinstance(commits, list) or not commits:
        return True
    files = [f for c in commits if isinstance(c, dict)
             for key in ("added", "modified", "removed") for f in (c.get(key) or [])]
    if not files:
        return True
    return any(r.match(f) for f in files for r in _PROFILE_PATH_RES)


def _is_task_title(title: str | None) -> bool:
    return bool(re.match(r"^task\(\d+\)", title or ""))


def promoted_numbers(pr: dict[str, Any]) -> list[int]:
    """The epics a promotion PR's title names; empty for any other title."""
    m = PROMOTION_TITLE.match(pr.get("title") or "")
    return [int(x) for x in re.findall(r"\d+", m.group(1))] if m else []


def _is_shipping_epic(issue: dict[str, Any] | None) -> bool:
    """An open epic at `factory:in-staging` — not a task, case or bug that
    happens to share the number, and not one that has already shipped."""
    if not issue or issue.get("state") == "closed":
        return False
    if re.match(r"^(task|test|bug)\(\d+\)", issue.get("title") or ""):
        return False
    return IN_STAGING in _names(issue.get("labels"))


class Router:
    def __init__(self, port: RepoPort, config: RepoConfig,
                 port_for: Callable[[str, str], RepoPort] | None = None,
                 estate: Sequence[str] = (), factory_checkout=None):
        self.port = port
        self.cfg = config
        #: Where the hand-off table lives (handbook/next-step.json), for the
        #: one notice this router posts itself: the promotion merge. None
        #: means no table and no notice, as for a role run without a source.
        self.factory_checkout = factory_checkout
        #: How to reach a repo that is not this event's own. Without it a
        #: cross-repo lookup is skipped rather than guessed at.
        self.port_for = port_for
        #: Every `owner/repo` this engine drives. A cross-repo epic's tasks
        #: are not in the epic's repo (FACTORY.md §7), and nothing on the epic
        #: names where they are, so the fan-out searches the estate. Empty
        #: means "this repo only", which is what a single-repo estate is.
        self.estate = tuple(estate)
        #: A fix task this route filed at `factory:ready` on an EXPEDITED epic
        #: (§4c and the failed-case path of §4b), which nothing else will
        #: start. It is created and labelled in one call, and GitHub emits no
        #: `labeled` event for a label set at creation — so the `factory:ready`
        #: + expedite branch below never sees it, and the `opened` branch skips
        #: `task(<epic>)` sub-issues by design. The notice on the new task says
        #: "its implementer starts on its own"; this is what makes that true.
        #: `None` when the epic is not expedited, where the notice asks for the
        #: `Approved` the gate is genuinely waiting for.
        self.expedited_fix: int | None = None

    def sibling_ports(self) -> list[RepoPort]:
        """Ports on the rest of the estate, for searches that span repos.

        Empty without `port_for` (nothing to open them with) — the caller then
        sees this repo alone, which is the same safe narrowing every other
        cross-repo read makes when it cannot reach out.
        """
        if self.port_for is None:
            return []
        here = f"{self.port.owner}/{self.port.repo}"
        out = []
        for full in self.estate:
            if full == here or "/" not in full:
                continue
            owner, name = full.split("/", 1)
            try:
                out.append(self.port_for(owner, name))
            except Exception:  # noqa: BLE001 - one unreachable repo is not a failure
                log.warning("Could not open %s for a cross-repo search", full)
        return out

    # -- the promotion merge: gate G3 -> factory:deployed -------------------
    def _route_pull_request(self, payload: dict[str, Any]) -> None:
        """A merged promotion PR ships the epics it names (FACTORY.md §4).

        Gate G3 is the human's merge click, and until this branch nothing in
        the engine noticed it: the Release Manager's run ended when it posted
        the merge list, so an epic sat at `factory:in-staging` after it had
        shipped, and Compass kept asking whether to ship it. Only a merged
        `closed` on a promotion PR (`is_promotion`) routes here.
        """
        pr = payload.get("pull_request") or {}
        action = payload.get("action")
        if action != "closed" or not pr.get("merged"):
            log.info("Pull request %s - only a merged promotion PR routes", action)
            return
        number = pr.get("number")
        head = (pr.get("head") or {}).get("ref")
        base = (pr.get("base") or {}).get("ref")
        default = ((payload.get("repository") or {}).get("default_branch")
                   or self.port.default_branch())
        if not self.is_promotion(pr, default):
            log.info("PR #%s merged (%s -> %s) - not a promotion PR", number, head, base)
            return
        numbers = promoted_numbers(pr)
        body = pr.get("body") or ""
        shipped = []
        for port, epic in self.promoted_epics(numbers, body):
            if self.ship(port, epic, int(number or 0), pr.get("merge_commit_sha")):
                shipped.append(f"{port.owner}/{port.repo}#{epic['number']}")
        log.info("Promotion PR #%s merged - shipped %s", number, ", ".join(shipped) or "nothing yet")

    def is_promotion(self, pr: dict[str, Any], default: str) -> bool:
        """A PR that puts the epics its title names into production: titled as
        the Release Manager titles a promotion, into the default branch, and
        from the integration branch. A repo with no integration branch (§6a,
        `required: false`) promotes the epic branch itself, or an epic's last
        task PR, so there any factory branch will do."""
        head = (pr.get("head") or {}).get("ref") or ""
        if not promoted_numbers(pr) or (pr.get("base") or {}).get("ref") != default:
            return False
        staging = self.cfg.staging_branch
        return head == staging if staging else head.startswith("factory/")

    def promoted_epics(self, numbers: list[int], body: str) -> list[tuple[RepoPort, dict[str, Any]]]:
        """The epics a promotion PR names that are waiting to ship, with the
        port each lives on. A number is this repo's first; a cross-repo epic
        (FACTORY.md §7) is found on a sibling the body names in full, so a
        sibling's unrelated issue with the same number is never touched."""
        out: list[tuple[RepoPort, dict[str, Any]]] = []
        siblings = self.sibling_ports()
        for n in numbers:
            iss = self.port.get_issue(n)
            if _is_shipping_epic(iss):
                out.append((self.port, iss))
                continue
            for s in siblings:
                if f"{s.owner}/{s.repo}#{n}" not in body:
                    continue
                iss = s.get_issue(n)
                if _is_shipping_epic(iss):
                    out.append((s, iss))
                    break
        return out

    def open_promotions(self, epic: int, home: str) -> list[str]:
        """Repos whose promotion PR for this epic is still open — the epic has
        not shipped until the last of them merges."""
        waiting = []
        for p in [self.port, *self.sibling_ports()]:
            here = f"{p.owner}/{p.repo}"
            try:
                pulls = p.list_pulls()
            except Exception:  # noqa: BLE001 - an unreadable sibling is not a shipped epic
                log.warning("Could not list %s pull requests - assuming its promotion is pending", here)
                waiting.append(here)
                continue
            for pull in pulls:
                nums = promoted_numbers(pull)
                if not nums or (pull.get("base") or {}).get("ref") != p.default_branch():
                    continue
                mine = (here == home and epic in nums) or f"{home}#{epic}" in (pull.get("body") or "")
                if mine and here not in waiting:
                    waiting.append(here)
        return waiting

    def ship(self, port: RepoPort, epic: dict[str, Any], pr_number: int,
             sha: str | None = None) -> bool:
        """This repo's promotion PR merged. Move the epic and its tasks from
        `factory:in-staging` to `factory:deployed` once every repo's has, and
        every repo that reports its production deploy (prod_deploy.py) has
        deployed. Returns False while the epic still waits for either."""
        n = int(epic["number"])
        home = f"{port.owner}/{port.repo}"
        this = f"{self.port.owner}/{self.port.repo}"
        waiting = self.open_promotions(n, home)
        reports = prod_deploy.context_of(self.port) is not None
        if reports:
            sha = sha or self.port.branch_sha(self.port.default_branch())
            if not sha:
                log.warning("Promotion PR #%s of %s names no merge commit - epic #%s waits", pr_number, this, n)
                return False
            prod_deploy.record_merge(port, n, this, sha, waiting)
        elif waiting:
            marker = f"<!-- factory-promoted:{this}#{pr_number} -->"
            said = self._comment_bodies(port, n)
            if not any(marker in b for b in said):
                names = " and ".join(w.split("/", 1)[1] for w in waiting)
                port.create_comment(
                    n,
                    f"**{this.split('/', 1)[1]} is in production.** This epic also ships from "
                    f"{names}. It counts as shipped when the last promotion PR is merged.\n\n"
                    f"{marker}\n{AGENT_MARK}")
        return self.finish_shipping(port, n)

    def finish_shipping(self, port: RepoPort, n: int) -> bool:
        """`factory:in-staging` -> `factory:deployed`, when nothing is left to wait for."""
        home = f"{port.owner}/{port.repo}"
        waiting = self.open_promotions(n, home)
        if waiting:
            log.info("Epic %s#%s - waiting for the promotion of %s", home, n, ", ".join(waiting))
            return False
        held = prod_deploy.holding(
            port, n, {f"{p.owner}/{p.repo}": p for p in [self.port, port, *self.sibling_ports()]})
        if held:
            log.info("Epic %s#%s - waiting for the production deploy of %s", home, n, ", ".join(held))
            return False
        self._deploy_label(port, n)
        for p in [self.port, *self.sibling_ports()]:
            try:
                tasks = p.list_issues(labels=IN_STAGING, state="open")
            except Exception:  # noqa: BLE001
                continue
            for t in tasks:
                if re.match(rf"^task\({n}\)", t.get("title") or ""):
                    self._deploy_label(p, int(t["number"]))
        from .guards import report_next_step  # noqa: PLC0415 - guards imports this module
        report_next_step(port, n, "promotion", self.factory_checkout, port_for=self.port_for)
        log.info("Epic %s#%s shipped - %s", home, n, DEPLOYED)
        return True

    def settle_deploys(self) -> int:
        """Ship this repo's epics whose production deploys have finished since the
        merge (prod_deploy.py), and those whose promotion merged without this engine
        noticing: a lost event, or a merge it did not take for a promotion."""
        done = 0
        promoted: list[dict[str, Any]] | None = None  # read once, and only when asked for
        for epic in self.port.list_issues(labels=IN_STAGING, state="open"):
            n = int(epic["number"])
            if epic.get("pull_request") or not _is_shipping_epic(epic):
                continue
            comments = self.port.list_comments(n)
            if prod_deploy.merges(comments):
                done += self.finish_shipping(self.port, n)
                continue
            if promoted is None:
                default = self.port.default_branch()
                promoted = [p for p in self.port.list_closed_pulls()
                            if p.get("merged_at") and self.is_promotion(p, default)]
            pr = self._missed_promotion(n, comments, promoted)
            if pr:
                log.info("Epic #%s - its promotion PR #%s merged unnoticed", n, pr["number"])
                done += self.ship(self.port, epic, int(pr["number"]), pr.get("merge_commit_sha"))
        return done

    @staticmethod
    def _missed_promotion(n: int, comments: list[dict[str, Any]],
                          promoted: list[dict[str, Any]]) -> dict[str, Any] | None:
        """This repo's promotion PR of epic `n` merged since the epic last asked
        for gate G3, or None. An older one is an earlier release of the epic: the
        epic came back since, and its new PR is still to come. ISO times in UTC
        compare as text."""
        asked = max((c.get("created_at") or "" for c in comments
                     if "<!-- factory-next:factory:in-staging -->" in (c.get("body") or "")), default="")
        if not asked:
            return None
        return next((p for p in promoted if n in promoted_numbers(p) and p["merged_at"] > asked), None)

    @staticmethod
    def _deploy_label(port: RepoPort, n: int) -> None:
        try:
            port.remove_label(n, IN_STAGING)
        except Exception:  # noqa: BLE001 - already gone is fine
            pass
        port.add_labels(n, [DEPLOYED])

    @staticmethod
    def _comment_bodies(port: RepoPort, n: int) -> list[str]:
        try:
            return [(c.get("body") or "") for c in port.list_comments(n)]
        except Exception:  # noqa: BLE001
            return []

    # -- helpers mirroring the JS router ----------------------------------
    def say(self, n: int, body: str) -> None:
        self.port.create_comment(n, f"{body}\n\n{AGENT_MARK}")

    def drop_label(self, n: int, name: str) -> None:
        self.port.remove_label(n, name)

    def not_started(self, names: list[str]) -> bool:
        allowed = ["factory:backlog", "factory:intake", *ORTHOGONAL]
        return all(x in allowed for x in names if x.startswith("factory:"))

    def _states(self, names: list[str]) -> list[str]:
        return [x for x in names
                if x.startswith("factory:") and x not in ORTHOGONAL
                and x not in (RELEASE_KIND, FAST_TRACK, PROFILE_KIND, BUG_KIND)]

    def state_of(self, names: list[str]) -> str:
        return ", ".join(self._states(names)) or "no factory:* state label"

    def sole_state(self, names: list[str]) -> str | None:
        """The one state label, or None when there are none or (drift) several.

        Auto-advance reads this rather than `state_of`: deciding what to run
        next off an ambiguous label set is exactly the case to leave to a
        human.
        """
        states = self._states(names)
        return states[0] if len(states) == 1 else None

    def tracker_for(self, ms_number: int) -> dict[str, Any] | None:
        found = self.port.list_issues(labels=RELEASE_KIND, state="all")
        pat = re.compile(rf"^release\({ms_number}\):")
        for x in found:
            if x.get("pull_request") is None and pat.match(x.get("title") or ""):
                return x
        return None

    def ensure_tracker(self, milestone: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.tracker_for(milestone["number"])
        if existing:
            return existing
        if not self.cfg.auto_tracker:
            return None
        cc = ", ".join("@" + u for u in self.cfg.approver_list("release_scope"))
        body_lines = [
            f"Release tracker for milestone [{milestone['title']}]({milestone.get('html_url', '')}).",
            "",
            "**Nothing is running yet — this release is waiting on a human.**",
            "Requirement issues filed against this milestone wait in `factory:backlog`",
            "and no factory agent touches them until gate G0 is approved here.",
            "",
            "To start it:",
            "",
            "1. Comment `Plan release` here to run the **Scrum Master**: it reads every",
            "   issue in the milestone and posts a release plan — scope, sequencing,",
            "   risks and open questions — then moves this tracker to",
            "   `factory:release-ready`.",
            "2. When the plan looks right, an approver comments the single word",
            "   `Approved` here (gate G0). Every backlog issue in the milestone then",
            "   enters intake as one batch.",
            "",
            *( [f"cc {cc} — this release cannot start without one of you.", ""] if cc else [] ),
            "Managed by the Software Factory — see FACTORY.md §2d.",
            "",
            AGENT_MARK,
        ]
        data = self.port.create_issue(
            title=f"release({milestone['number']}): {milestone['title']}",
            milestone=milestone["number"],
            labels=[RELEASE_KIND, "factory:release-planning"],
            body="\n".join(body_lines))
        log.info("Created release tracker #%s for milestone %s", data["number"], milestone["number"])
        return data

    def profile_issue(self) -> dict[str, Any] | None:
        """The repo's one profile issue: by label, else by its exact title.

        The title fallback heals a repo where the label came off — the Profiler
        used to remove it after every run — so it reuses that thread instead of
        filing another. The newest match wins, as the Compass picks it.
        """
        found = self.port.list_issues(labels=PROFILE_KIND, state="all")
        for x in found:
            if x.get("pull_request") is None:
                return x
        titled = [x for x in self.port.list_issues(state="all")
                  if x.get("title") == PROFILE_TITLE and x.get("pull_request") is None]
        return max(titled, key=lambda x: x.get("number", 0)) if titled else None

    def ensure_profile_issue(self) -> dict[str, Any]:
        existing = self.profile_issue()
        if existing:
            if PROFILE_KIND not in _names(existing.get("labels")):
                self.port.add_labels(existing["number"], [PROFILE_KIND])
                log.info("Re-applied %s to profile issue #%s", PROFILE_KIND, existing["number"])
            if existing.get("state") == "closed":
                try:
                    self.port.update_issue_state(existing["number"], "open")  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - best-effort, like the JS .catch
                    pass
            return existing
        body_lines = [
            "Home of this repository's `.factory/profile.json` (FACTORY.md §2c) — the stack facts",
            "every factory role treats as authoritative for this repo.",
            "",
            "The **Profiler** posts here whenever it drafts or re-checks the profile, and opens a PR",
            "when something it verified disagrees with the file. Nothing is applied without that PR",
            "being merged by a human.",
            "",
            f"To re-run it: remove and re-apply the `{PROFILE_KIND}` label on this issue.",
            "",
            AGENT_MARK,
        ]
        data = self.port.create_issue(title=PROFILE_TITLE, labels=[PROFILE_KIND],
                                      body="\n".join(body_lines))
        log.info("Created the profile issue #%s", data["number"])
        return data

    def say_once(self, n: int, marker: str, body: str) -> bool:
        try:
            said = self.port.list_comments(n)
        except Exception:  # noqa: BLE001
            said = []
        if any(marker in (c.get("body") or "") for c in said):
            return False
        self.say(n, f"{body}\n\n{marker}")
        return True

    def fast_track_done(self, n: int) -> bool:
        try:
            said = self.port.list_comments(n)
        except Exception:  # noqa: BLE001
            said = []
        return any(FAST_TRACK_DONE in (c.get("body") or "") for c in said)

    def queued_notice(self, n: int, ms: dict[str, Any] | None,
                      tracker: dict[str, Any] | None) -> None:
        if not tracker or not ms:
            return
        if "factory:release-approved" in _names(tracker.get("labels")):
            return
        self.say_once(n, f"<!-- factory-queued:{tracker['number']} -->", "\n".join([
            f"Queued for release **{ms['title']}** — tracked in #{tracker['number']}.",
            "",
            "Nothing runs on this issue yet, and nothing will until that release is",
            "approved at **gate G0**. To move it along, on #" + str(tracker["number"]) + ":",
            "",
            "1. comment `Plan release` to get the release plan, then",
            "2. comment `Approved` to release every issue in the milestone into intake.",
        ]))

    def approve_gate(self, number: int, spec: bool) -> str | None:
        """Merge a gate's document PR(s), flip the label, name the next role.

        The mechanical half of gates G1 and G2, shared by the two ways they
        open: a human's `Approved` comment, and an expedited epic approving
        itself (FACTORY.md §4a). Authorisation is the caller's business — by
        the time this runs, the gate is approved.

        Returns the role to run next, or None when a PR could not be merged:
        the approval is then incomplete, so the issue keeps its `*-ready`
        label and a human is asked to finish it.
        """
        head_branch = f"factory/{number}-spec" if spec else f"factory/{number}-design"
        prs = self.port.list_open_prs(head=f"{self.port.owner}:{head_branch}")
        # Epic-branch policy (FACTORY.md §6b): with epics:true a gate
        # document merges into the epic branch, not the default branch.
        # Both gates are adoption points for an in-flight epic, and the
        # branch is ensured whether or not there is a PR to retarget: the
        # gate is also reachable by a human merging the document PR
        # themselves (the factory offers that route in as many words), and
        # keying adoption on an open PR meant that route silently left the
        # epic on legacy routing for the rest of its life.
        #
        # Cutting the branch here loses nothing even when a document has
        # already merged to the default branch: it is cut FROM that branch,
        # so it carries the merged spec, and no task PR can have merged yet
        # — tasks are dispatched only after G2. The reverse retarget
        # handles a flip back to epics:false.
        epic_branch = f"factory/epic-{number}"
        def_branch = self.port.default_branch()
        #
        # Best-effort: a repo that refuses the branch (permissions, a
        # protected-name rule) must still get its gate approved. Failing
        # here would lose the approval itself, which is worse than the
        # epic finishing on default-branch routing.
        epic_ready = self.cfg.epics
        if self.cfg.epics and not self.port.branch_exists(epic_branch):
            try:
                self.port.create_branch(epic_branch, def_branch)
                log.info("Created epic branch %s from %s", epic_branch, def_branch)
            except Exception as e:  # noqa: BLE001
                epic_ready = False
                log.warning("Could not create epic branch %s from %s (%s) - "
                            "this epic stays on default-branch routing",
                            epic_branch, def_branch, e)
        # Where this gate's documents belong, by policy (FACTORY.md §6): the
        # epic branch, else the integration branch, else — only for a repo
        # with no integration branch at all — the default branch. Retargeting
        # an open PR onto it is how an epic in flight adopts current routing
        # at its next gate; a PR already merged is left alone, and the stage
        # checkout ladder (§6a) is what keeps that epic working.
        want_base = epic_branch if epic_ready else (self.cfg.staging_branch or def_branch)
        # Same best-effort as the epic branch above: a target that does not
        # exist yet is cut from the default branch, and a repo that refuses
        # keeps its current base rather than losing the approval.
        if want_base != def_branch and not self.port.branch_exists(want_base):
            if self.cfg.branches.get("auto_create") is False:
                log.warning("%s does not exist and auto_create is off - "
                            "leaving this gate's PR bases alone", want_base)
                want_base = None
            else:
                try:
                    self.port.create_branch(want_base, def_branch)
                    log.info("Created %s from %s", want_base, def_branch)
                except Exception as e:  # noqa: BLE001
                    log.warning("Could not create %s from %s (%s) - "
                                "leaving this gate's PR bases alone",
                                want_base, def_branch, e)
                    want_base = None
        all_merged = True
        for pr in prs:
            try:
                base = (pr.get("base") or {}).get("ref")
                if want_base and base != want_base:
                    self.port.update_pr_base(pr["number"], want_base)
                    log.info("Retargeted gate PR #%s: base %s -> %s (document routing §6)",
                             pr["number"], base, want_base)
                self.port.merge_pr(pr["number"], "squash")
                log.info("Merged gate PR #%s", pr["number"])
            except Exception as e:  # noqa: BLE001
                all_merged = False
                self.say(number,
                         f"Approval noted, but PR #{pr['number']} could not be merged automatically ({e}). "
                         "Please merge it manually and apply the next label.")
        if not prs:
            log.info("No open gate PR on %s (already merged manually?) - proceeding", head_branch)
        # A cross-repo epic (§7) has a design PR in each affected repo. G2
        # covers them all, so they merge with the epic's own — onto the base
        # each one already has (its repo's epic branch). Only a PR on the same
        # branch name whose body names THIS epic: a sibling repo can have an
        # epic of its own with the same number.
        if not spec:
            for sib in self.sibling_ports():
                sib_prs = self.sibling_design_prs(sib, number)
                # The engine, not the Architect, makes sure every affected
                # repo has the epic branch before anything is dispatched
                # (beacon-api#1190, 6 Dec 2026: beacon-voice had none, its task
                # PR went to staging, and gate GS could never be reached).
                sib_branch = self.ensure_sibling_epic_branch(
                    sib, number, has_design=bool(sib_prs), at_gate=True)
                for pr in sib_prs:
                    where = f"{sib.owner}/{sib.repo}#{pr['number']}"
                    try:
                        base = (pr.get("base") or {}).get("ref")
                        if sib_branch and base != sib_branch:
                            sib.update_pr_base(pr["number"], sib_branch)
                            log.info("Retargeted sibling design PR %s: base %s -> %s",
                                     where, base, sib_branch)
                        sib.merge_pr(pr["number"], "squash")
                        log.info("Merged sibling design PR %s", where)
                    except Exception as e:  # noqa: BLE001
                        all_merged = False
                        self.say(number,
                                 f"Approval noted, but the design PR {where} could not be merged automatically ({e}). "
                                 "Please merge it manually and apply the next label.")
        if not all_merged:
            return None
        self.drop_label(number, "factory:spec-ready" if spec else "factory:design-ready")
        self.port.add_labels(number,
                             ["factory:spec-approved" if spec else "factory:design-approved"])
        return "planner" if spec else "dispatch"

    def sibling_design_prs(self, sib: RepoPort, number: int) -> list[dict[str, Any]]:
        """Open `factory/<n>-design` PRs in a sibling repo that belong to this epic."""
        epic_ref = re.compile(rf"\b{re.escape(self.port.owner)}/{re.escape(self.port.repo)}#{number}\b", re.IGNORECASE)
        try:
            prs = sib.list_open_prs(head=f"{sib.owner}:factory/{number}-design")
        except Exception:  # noqa: BLE001 - one unreachable repo is not a failed gate
            log.warning("Could not list design PRs in %s/%s", sib.owner, sib.repo)
            return []
        return [pr for pr in prs if epic_ref.search(pr.get("body") or "")]

    def sibling_epic_tasks(self, sib: RepoPort, number: int) -> list[dict[str, Any]]:
        """This epic's open `task(<n>)` sub-issues in a sibling repo.

        The number alone is ambiguous over there, so the task's qualified
        `Part of owner/repo#n` marker must name this epic's repo — the same
        reading `expedited_ready_tasks` makes.
        """
        here = f"{self.port.owner}/{self.port.repo}"
        try:
            found = sib.list_issues(state="open")
        except Exception:  # noqa: BLE001 - one unreachable repo is not a failure
            log.warning("Could not list the tasks of epic #%s in %s/%s", number, sib.owner, sib.repo)
            return []
        out = []
        for it in found:
            if it.get("pull_request") is not None:
                continue
            m = re.match(r"^task\((\d+)\)", it.get("title") or "")
            if not m or int(m.group(1)) != number:
                continue
            epic_repo, body_number = epic_ref_from_body(it.get("body"))
            if body_number is not None and body_number != number:
                epic_repo = None
            if epic_repo == here:
                out.append(it)
        return out

    def ensure_sibling_epic_branch(self, sib: RepoPort, number: int, *,
                                   has_design: bool = False, at_gate: bool = False) -> str | None:
        """Make sure a sibling repo of a cross-repo epic has `factory/epic-<n>`.

        Returns the branch name when it exists there (now or already), else
        None. Only a repo whose own policy sets `epics: true` (§6b) and that
        this epic touches — a design PR for it, or a `task(<n>)` filed there —
        gets one. It is cut from that repo's default branch, best-effort like
        the epic's own branch at the gate.

        The Architect is told to cut it in every affected repo, but a repo
        with tasks and no design of its own can be missed, and then its task
        PRs go to the integration branch, which only merges at gate GS — while
        GS waits for every task to be on its epic branch. At gate G2
        (`at_gate`) nothing has been dispatched, so cutting it is always safe.
        Later — when the Dispatcher runs — it is cut only while no task of the
        epic in that repo has started: a task already built against the
        integration branch would be stranded off a branch cut now (§6b).
        """
        branch = f"factory/epic-{number}"
        where = f"{sib.owner}/{sib.repo}"
        try:
            policy = RepoConfig(branches=parse_json_or_empty(sib.get_file(".github/factory-branches.json")))
            if not policy.epics:
                return None
            if sib.branch_exists(branch):
                return branch
            tasks = self.sibling_epic_tasks(sib, number)
            if not tasks and not has_design:
                return None
            if not at_gate:
                started = [t["number"] for t in tasks if _task_started(_names(t.get("labels")))]
                if started:
                    log.warning("%s has no %s and tasks %s of epic #%s have already started - "
                                "not cutting it now; they stay on integration-branch routing",
                                where, branch, started, number)
                    return None
            sib.create_branch(branch, sib.default_branch())
            log.info("Created epic branch %s in %s for epic %s/%s#%s", branch, where,
                     self.port.owner, self.port.repo, number)
            return branch
        except Exception as e:  # noqa: BLE001 - the gate and the dispatch must still go ahead
            log.warning("Could not make sure %s has %s (%s)", where, branch, e)
            return None

    def ensure_sibling_epic_branches(self, number: int) -> list[str]:
        """`ensure_sibling_epic_branch` across the estate, when the Dispatcher runs.

        Covers what the gate cannot: a G2 closed by a person applying
        `factory:design-approved` by hand, and an epic approved before the
        gate made sure. Returns the repos that have the branch.
        """
        out = []
        for sib in self.sibling_ports():
            if self.ensure_sibling_epic_branch(sib, number):
                out.append(f"{sib.owner}/{sib.repo}")
        return out

    def expedite_now(self, issue: dict[str, Any], labels: list[str]) -> str:
        """Act on an expedited issue's *current* state, returning a role.

        Applying the marker is not only a promise about future stages: an epic
        that has been sitting at `factory:design-ready` for a week starts
        moving the moment somebody expedites it. The same map that the chain
        reads after a role finishes is read here, on the state the issue is
        already in.
        """
        if "factory:blocked" in labels:
            log.info("#%s is factory:blocked - expedite does not advance it",
                     issue["number"])
            return "none"
        if IN_PROGRESS in labels:
            log.info("A run is already live on #%s - not starting a second", issue["number"])
            return "none"
        nxt = expedited_next(self.sole_state(labels), self.cfg.epics)
        if nxt is None:
            return "none"
        if nxt.startswith("gate:"):
            return self.approve_gate(issue["number"], nxt == "gate:spec") or "none"
        return nxt

    # -- bug reports (FACTORY.md §4c) ---------------------------------------
    def open_bugs(self, epic: int) -> list[dict[str, Any]]:
        """This epic's open bug reports, oldest first.

        Bugs live in the epic's own repo by design — the report is raised
        against the epic and the fix task is filed beside it — so this is one
        listing rather than the estate-wide fan-out a cross-repo epic's tasks
        need. A repo that cannot be listed reports no bugs rather than failing
        the route: a gate held by a listing error is worse than one held by
        nothing.
        """
        try:
            found = self.port.list_issues(labels=BUG_KIND, state="open")
        except Exception:  # noqa: BLE001
            log.warning("Could not list the bugs of epic #%s", epic)
            return []
        out = []
        for it in found:
            if it.get("pull_request") is not None:
                continue
            n, _title = _bug_of(it.get("title"))
            if n == epic and BUG_VERIFIED not in _names(it.get("labels")):
                out.append(it)
        return sorted(out, key=lambda x: x["number"])

    def bugs_hold_gs(self) -> bool:
        """Whether an open bug holds gate GS in this repo (§4c).

        The same three conditions §4b puts on a case: the policy is on, the
        mode is `gate`, and there is an epic branch to hold the epic on.
        Without one — or with the policy running the cases on staging
        (`run_on: staging`) — the code first reaches a tester at GS itself,
        so the bugs are evidence in the promotion PR, never a hold.
        """
        return (self.cfg.bug_reports and self.cfg.test_mode == "gate" and self.cfg.epics
                and self.cfg.run_on == "epic")

    def re_dispatchable(self, epic_labels: list[str]) -> bool:
        """Whether the Dispatcher still has work on an epic in these labels.

        Through the build it is the `factory:design-approved` phase. Where
        cases run on staging (§4b) the Dispatcher also releases them — and
        re-tests — while the epic sits at `factory:in-staging`, and says
        when the last verdict is in.
        """
        if "factory:design-approved" in epic_labels:
            return True
        return ("factory:in-staging" in epic_labels and self.cfg.system_tests
                and self.cfg.cases_run_on_staging)

    def bug_blocker(self, bugs: list[dict[str, Any]]) -> str:
        """The refusal body listing the open bugs that hold gate GS."""
        lines = []
        for b in bugs:
            _epic, title = _bug_of(b.get("title"))
            fix = _BLOCKED_BY_RE.search(b.get("body") or "")
            lines.append(f"- #{b['number']} — {title}" +
                         (f" (fix #{fix.group(1)})" if fix else " (no fix filed yet)"))
        return "\n".join([
            "`Approved` has no effect while this epic has an open bug — gate GS is held "
            "(FACTORY.md §4c).",
            "",
            *lines,
            "",
            "Each one is fixed by an ordinary task onto the epic branch, and a tester confirms "
            "the repair; the last confirmation re-runs the Dispatcher and this gate opens on its "
            "own. To release with a bug open, close the report (it is not a defect) or set "
            '`"mode": "advisory"` in `.github/factory-testing.json`, which makes bugs evidence '
            "rather than a hold.",
        ])

    def open_cases(self, epic: int) -> list[dict[str, Any]]:
        """This epic's open system test cases, oldest first.

        Cases live in the epic's own repo (§4b), like bugs. Whatever their
        state — unreleased with no label, `factory:manual-test`,
        `factory:test-failed` — an open case is one nobody has passed or
        skipped yet. A repo that cannot be listed reports none.
        """
        try:
            found = self.port.list_issues(state="open")
        except Exception:  # noqa: BLE001
            log.warning("Could not list the cases of epic #%s", epic)
            return []
        out = []
        for it in found:
            if it.get("pull_request") is not None:
                continue
            n, _case_id, _title = _case_of(it.get("title"))
            if n == epic and not ({TEST_PASSED, TEST_SKIPPED} & set(_names(it.get("labels")))):
                out.append(it)
        return sorted(out, key=lambda x: x["number"])

    def skip_case(self, case: dict[str, Any], sender: str) -> str:
        """Close one case as skipped and return its identifier for the summary."""
        _epic, case_id, _title = _case_of(case.get("title"))
        for lbl in (MANUAL_TEST, TEST_FAILED):
            if lbl in _names(case.get("labels")):
                self.drop_label(case["number"], lbl)
        self.port.add_labels(case["number"], [TEST_SKIPPED])
        self.say(case["number"],
                 f"**{case_id or 'This case'} skipped** — recorded by @{sender}. Not run; closing it.")
        try:
            self.port.update_issue_state(case["number"], "closed")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001 - a stuck-open case is not a failed route
            log.warning("Could not close system test #%s", case["number"])
        log.info("System test #%s skipped by %s", case["number"], sender)
        return case_id or f"#{case['number']}"

    def skip_summary(self, epic: int, sender: str, skipped: list[str],
                     fixes: list[str], epic_state: str | None) -> str:
        """The epic comment after `Skip tests`: what closed, what stays, what next."""
        bugs = self.open_bugs(epic) if self.cfg.bug_reports else []
        lines = [f"**Tests skipped** by @{sender} — {len(skipped)} "
                 f"{'case' if len(skipped) == 1 else 'cases'} closed as skipped: "
                 + ", ".join(skipped) + "."]
        if bugs:
            lines.append("")
            lines.append("Bug reports are not skipped — a defect somebody found stays found. Still open: "
                         + ", ".join(f"#{b['number']}" for b in bugs)
                         + ". Close one yourself if it is not a defect.")
        if fixes:
            lines.append("")
            lines.append("Fix tasks already filed for failed cases are left in flight: "
                         + ", ".join(f"#{f}" for f in fixes) + ". Close them if the fix is not wanted.")
        lines.append("")
        if epic_state == "factory:design-approved":
            lines.append("The Dispatcher runs now; if every task is assembled the epic moves to "
                         "`factory:epic-ready` and asks for gate GS. The skipped cases are listed "
                         "there as evidence.")
        elif epic_state == EPIC_READY:
            lines.append("This epic is at gate GS; the skipped cases travel with it as evidence.")
        else:
            lines.append("This epic is on staging; the skipped cases are listed in its promotion PR "
                         "as evidence at gate G3.")
        return "\n".join(lines)

    def file_bug_fix(self, bug: dict[str, Any], bug_body: str, epic: int, title: str,
                     report: str, reporter: str, again: bool = False) -> dict[str, Any]:
        """File the task that fixes a bug, and mark the bug as waiting on it.

        The fix is an ordinary `task(<epic>)` sub-issue at `factory:ready`:
        same start, same implementer, reviewer and QA, same assembly onto the
        epic branch (§6b). Nothing about it is special, which is the point — a
        defect testing found is repaired by the machinery that built the thing.
        """
        fix = self.port.create_issue(
            title=f"task({epic}): fix bug #{bug['number']} — {title}",
            body="\n".join([
                "A bug raised on this epic is still open. This task is the fix."
                if again else
                "A bug was raised on this epic. This task is the fix.",
                "",
                f"Part of #{epic}",
                "",
                f"- Bug: #{bug['number']} — {title}",
                f"- Reported by: @{reporter}",
                "",
                "What the tester saw:",
                "",
                quoted(report),
                "",
                "Fix the behaviour the report describes, not the report. When this task is "
                "assembled onto the epic branch, the Dispatcher moves the bug to "
                "`factory:bug-retest` and asks the testers to confirm the repair.",
                "",
                AGENT_MARK,
            ]),
            labels=["factory:ready"],
        )
        expedited = is_expedited(self.port, self.port.get_issue(epic) or {"number": epic},
                                 self.port_for)
        if expedited:
            self.expedited_fix = fix["number"]
        impl = self.cfg.approver_list("implementation")
        self.say(fix["number"],
                 "Filed from a bug report — this epic is expedited, so its implementer starts "
                 "on its own. Nothing to approve."
                 if expedited else
                 "Filed from a bug report. An implementer can start: comment `Approved` here, "
                 "run the \"Factory pipeline\" workflow with role=implementer and this issue "
                 "number, or press **Approve** in the Compass."
                 + (" cc " + ", ".join("@" + u for u in impl) if impl else ""))
        try:
            self.port.update_issue_body(  # type: ignore[attr-defined]
                bug["number"], f"{bug_body.rstrip()}\n\nBlocked by #{fix['number']}\n")
        except Exception:  # noqa: BLE001 - the label still records the wait
            log.warning("Could not append the fix marker to bug #%s", bug["number"])
        return fix

    def adopt_bug(self, issue: dict[str, Any], privileged: bool) -> None:
        """Turn a filed `factory:bug` issue into a bug report on its epic (§4c).

        The label is what the factory acts on, at filing or afterwards, so an
        issue somebody has already written becomes a report by labelling it.
        `privileged` says whether the actor has already proved write access —
        true for the label path, where applying a label requires it, and the
        issue author's own association for a filed one.
        """
        n = issue["number"]
        title = re.sub(r"^\s*\[?bug\]?\s*[:\u2013\u2014-]?\s*", "", issue.get("title") or "",
                       flags=re.IGNORECASE).strip() or "an unnamed defect"
        if len(title) > BUG_TITLE_MAX:
            title = title[:BUG_TITLE_MAX].rstrip() + "…"
        reporter = (issue.get("user") or {}).get("login") or "a tester"
        repo_ref, epic_no = bug_epic_from_body(issue.get("body"))
        parent = None
        if epic_no is not None and (repo_ref is None
                                    or repo_ref == f"{self.port.owner}/{self.port.repo}"):
            parent = self.port.get_issue(epic_no)
        parent_labels = _names(parent.get("labels")) if parent else []
        parent_state = self.sole_state(parent_labels) if parent else None
        if not self.cfg.bug_reports:
            self.say(n, "`factory:bug` has no effect — bug reports are not enabled in this "
                        "repository (`.github/factory-testing.json`, FACTORY.md §4c). This issue "
                        "was left exactly as it is.\n\n"
                        'Add `"bug_reports": true` to that file and re-apply the label.')
        elif not privileged:
            self.say(n, f"@{reporter} — raising a bug against an epic requires owner, member or "
                        "collaborator access on this repository, so this issue was left as an "
                        "ordinary one.\n\nA maintainer can raise it by removing `factory:bug` "
                        "and applying it again, or by commenting `Bug` on the epic with what you "
                        "saw here.")
        elif repo_ref and repo_ref != f"{self.port.owner}/{self.port.repo}":
            self.say(n, f"This report names an epic in **{repo_ref}**, and a bug lives beside the "
                        "epic it is raised against (FACTORY.md §4c). File it there — or comment "
                        "`Bug` on that epic with what you saw here — and the fix is filed in the "
                        "repo that owns it. This issue was left as it is.")
        elif parent is None:
            self.say(n, "This is labelled `factory:bug`, but it does not name an epic this "
                        "repository has, so there is nothing to raise it against and nothing was "
                        "filed.\n\nAdd a line `Epic: #<n>` naming the epic under test — the "
                        "requirement issue, not a task or a case — and apply the label again. A "
                        "defect with no epic to repair inside is an ordinary issue: remove the "
                        "label and it enters intake like any other.")
        elif not _is_epic_issue(parent, parent_labels):
            self.say(n, f"#{parent['number']} is not an epic — it is "
                        f"{_kind_of(parent, parent_labels)}. A bug is raised against the "
                        "requirement issue the factory built, so that its fix can be assembled "
                        "onto the epic branch. Name that issue in an `Epic: #<n>` line and apply "
                        "the label again.")
        elif parent.get("state") == "closed" or "factory:deployed" in parent_labels:
            self.say(n, f"Epic #{parent['number']} has shipped, so a defect in it is not a bug "
                        "report against that change any more. Remove `factory:bug` and this "
                        "enters intake as an ordinary issue — or label it `factory:incident` if "
                        "production is affected (FACTORY.md §8).")
        elif parent_state not in BUG_ACCEPT_STATES:
            self.say(n, f"Epic #{parent['number']} is at **{self.state_of(parent_labels)}**, and "
                        "a bug is a defect in code the factory has **built** — there is none yet. "
                        "Nothing was filed. Bugs are accepted from `factory:design-approved` "
                        "onward, when the first task has landed (FACTORY.md §4c); until then what "
                        "you have is a requirement, and removing the label puts it into intake.")
        else:
            report = (issue.get("body") or "").strip() or "(no detail was given in the report)"
            self.raise_bug(parent["number"], title, report, reporter, existing=issue)

    def raise_bug(self, epic: int, title: str, report: str, reporter: str,
                  source: dict[str, Any] | None = None,
                  existing: dict[str, Any] | None = None) -> dict[str, Any]:
        """Open (or adopt) a bug report and file the task that fixes it.

        One path for both ways in (§4c) — a `Bug` comment opens the report, a
        filed `factory:bug` issue is adopted where it stands — so the two
        entry points cannot drift into two different kinds of bug. An adopted
        issue keeps its own body: the tester wrote it, the form's fields are
        in it, and rewriting it would throw that away. It gains the `Part of`
        marker every factory sub-issue carries, and nothing else.
        """
        bug_title = f"bug({epic}): {title}"
        if existing is not None:
            bug = existing
            n = bug["number"]
            bug_body = bug.get("body") or ""
            if not _is_bug_title(bug.get("title")):
                try:
                    self.port.update_issue_title(n, bug_title)  # type: ignore[attr-defined]
                    bug["title"] = bug_title
                except Exception:  # noqa: BLE001 - the labels still route it
                    log.warning("Could not retitle bug #%s", n)
            if epic_ref_from_body(bug_body)[1] != epic:
                bug_body = f"{bug_body.rstrip()}\n\nPart of #{epic}\n"
                try:
                    self.port.update_issue_body(n, bug_body)  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001
                    log.warning("Could not add the parent marker to bug #%s", n)
            self.port.add_labels(n, [BUG_KIND, BUG_OPEN])
        else:
            seen = ""
            if source and source.get("number") != epic:
                seen = f"\n- Seen on: #{source['number']} — {source.get('title') or ''}".rstrip(" —")
            bug_body = "\n".join([
                "A bug raised against this epic while testing it (FACTORY.md §4c).",
                "",
                f"Part of #{epic}",
                "",
                f"- Reported by: @{reporter}" + seen,
                "",
                "What the tester saw:",
                "",
                quoted(report),
                "",
                AGENT_MARK,
            ])
            bug = self.port.create_issue(title=bug_title, body=bug_body,
                                         labels=[BUG_KIND, BUG_OPEN])
        fix = self.file_bug_fix(bug, bug_body, epic, title, report, reporter)
        self.say(bug["number"], "\n".join([
            f"**Bug raised** against epic #{epic} by @{reporter}. Filed #{fix['number']} to fix it.",
            "",
            "This report waits at `factory:bug-open` until that task is implemented, reviewed, "
            "tested and assembled onto the epic branch; the Dispatcher then moves it to "
            "`factory:bug-retest` and asks the testers to confirm the repair. Add anything else "
            "you saw to this thread — it is the record of the defect, and it stays open until "
            "somebody has re-run it.",
        ]))
        held = (" This epic is not complete while it is open — gate GS is held until a tester "
                "confirms the repair (FACTORY.md §4c)."
                if self.bugs_hold_gs() else
                " It is listed as evidence on this epic's gates rather than holding them "
                "(FACTORY.md §4c).")
        self.say(epic, f"**Bug #{bug['number']}** raised by @{reporter} — {title}. Filed "
                       f"#{fix['number']} to fix it onto this epic." + held)
        if source and source.get("number") not in (epic, bug["number"]):
            self.say(source["number"],
                     f"Raised as bug #{bug['number']} against epic #{epic}, with #{fix['number']} "
                     "filed to fix it. Nothing on this issue changed — a bug is its own report.")
        log.info("Bug #%s raised on epic #%s - fix #%s", bug["number"], epic, fix["number"])
        return bug

    # -- the decision table ------------------------------------------------
    def route(self, event_name: str, payload: dict[str, Any]) -> RouteResult:
        r = RouteResult()
        cfg = self.cfg

        if event_name == "workflow_dispatch":
            inputs = payload.get("inputs") or {}
            r.role = inputs.get("role") or "none"
            r.issue = str(inputs.get("issue_number") or "")
            if r.role == "scrum":
                r.release_issue = r.issue
            # A restart the orchestrator queued itself (reconcile.py) names
            # the state it found the issue in. By the time it is processed a
            # real event may already have moved the issue on, or started the
            # role: then running it would repeat work, so it stands down.
            expect = inputs.get("expect_state")
            if expect and r.role != "none":
                now = self.port.get_issue(int(r.issue)) or {}
                ls = _names(now.get("labels"))
                if (now.get("state") == "closed" or expect not in ls
                        or "factory:blocked" in ls or IN_PROGRESS in ls):
                    log.info("#%s is no longer idle at %s - not restarting %s",
                             r.issue, expect, r.role)
                    r.role = "none"

        elif event_name == "milestone":
            ms = payload.get("milestone") or {}
            if not cfg.gating:
                log.info("Release gating is off (.github/factory-release.json) - ignoring milestone event")
            elif payload.get("action") in ("created", "opened"):
                tracker = self.ensure_tracker(ms)
                if tracker:
                    r.issue = str(tracker["number"])
            else:
                log.info("Milestone %s - nothing to route", payload.get("action"))

        elif event_name == "issue_comment":
            self._route_comment(payload, r)

        elif event_name == "issues":
            self._route_issues(payload, r)

        elif event_name == "pull_request":
            self._route_pull_request(payload)

        elif event_name == "push":
            ref = payload.get("ref") or ""
            default = (payload.get("repository") or {}).get("default_branch") or ""
            if not default or ref != f"refs/heads/{default}":
                log.info("Push to %s - profile drift is only checked on the default branch",
                         ref or "(unknown ref)")
            elif not push_touches_profile(payload):
                log.info("Push to %s changed no profile-relevant path - no profile check", ref)
            else:
                prof = self.ensure_profile_issue()
                r.issue = str(prof["number"])
                r.role = "profiler"
                log.info("Profile-relevant paths changed on %s - re-checking on #%s", ref, r.issue)

        # A fix task filed onto an expedited epic starts here, in the run that
        # filed it. Nothing else can: `create_issue` applies `factory:ready` in
        # the same call, GitHub sends no `labeled` event for a label set at
        # creation, and the `opened` route skips `task(<epic>)` sub-issues. The
        # webhook echo the expedite branch relies on never arrives, so before
        # this the task sat at `factory:ready` under a notice promising an
        # implementer that was never started — silent, and terminal, because
        # expedite had already waived the click that would have rescued it.
        if self.expedited_fix is not None:
            if r.role == "none":
                r.role = "implementer"
                r.issue = str(self.expedited_fix)
                log.info("Filed fix #%s onto an expedited epic - starting its implementer",
                         self.expedited_fix)
            else:
                # No route carries two roles. Nothing does this today; if a
                # future one does, the reconciler's expedited-ready sweep is
                # the backstop and this line is how it gets noticed.
                log.warning("Fix #%s was filed onto an expedited epic but this route already "
                            "runs '%s' - leaving its implementer to the reconciler",
                            self.expedited_fix, r.role)
        if r.role != "none" and not r.issues and r.issue:
            r.issues = [r.issue]
        if r.role != "none" and not r.issues:
            log.info("Role %s has no issue to run against - dropping it", r.role)
            r.role = "none"
        log.info("route: role=%s issue=%s issues=%s release_issue=%s",
                 r.role, r.issue, r.issues, r.release_issue or "-")
        return r

    # -- issue_comment ------------------------------------------------------
    def _route_comment(self, payload: dict[str, Any], r: RouteResult) -> None:
        cfg = self.cfg
        i = payload["issue"]
        r.issue = str(i["number"])
        body = (payload.get("comment") or {}).get("body") or ""
        author = (payload.get("comment") or {}).get("user") or {}
        sender = author.get("login")
        labels = _names(i.get("labels"))
        is_approval = bool(re.match(r"^\s*approved\s*[.!]?\s*$", body, re.IGNORECASE))
        is_plan_release = bool(re.match(r"^\s*plan\s+release\s*[.!]?\s*$", body, re.IGNORECASE))
        is_review_done = bool(re.match(r"^\s*review\s+done\s*[.!]?\s*$", body, re.IGNORECASE))
        # System test controls (FACTORY.md §4b). Strict matches, like every
        # other factory comment control.
        is_plan_tests = bool(re.match(r"^\s*plan\s+tests\s*[.!]?\s*$", body, re.IGNORECASE))
        is_test_passed = bool(re.match(r"^\s*test\s+passed\s*[.!]?\s*$", body, re.IGNORECASE))
        # `Test Failed, expedite` files the fix as `Test Failed` does and expedites that one fix
        # (simulated-system-tests D8a), so it is a Test Failed with a flag, not a control of its own.
        failed_expedite = bool(re.match(r"^\s*test\s+failed\s*,?\s*expedite\s*[.!]?\s*$", body,
                                        re.IGNORECASE))
        is_test_failed = failed_expedite or bool(
            re.match(r"^\s*test\s+failed\s*[.!]?\s*$", body, re.IGNORECASE))
        # Adoption of the simulated environment (simulated-system-tests D9).
        is_simulate_tests = bool(re.match(r"^\s*simulate\s+tests\s*[.!]?\s*$", body, re.IGNORECASE))
        # A staging approver's decision not to run the cases (§4b).
        is_skip_tests = bool(re.match(r"^\s*skip\s+tests\s*[.!]?\s*$", body, re.IGNORECASE))
        # The bug control (§4c) is the one that reads past its first line: the
        # match is on that line, the report is everything under it.
        bug_ctl = _bug_control(body)
        is_test_case = _is_test_title(i.get("title"))
        is_bug = _is_bug_title(i.get("title"))
        is_tracker = RELEASE_KIND in labels
        assoc_ok = (payload.get("comment") or {}).get("author_association") in (
            "OWNER", "MEMBER", "COLLABORATOR")

        def authorized(gate: str) -> bool:
            lst = cfg.approver_list(gate)
            return sender in lst if lst else assoc_ok

        def refuse(gate: str, what: str) -> None:
            lst = cfg.approver_list(gate)
            self.say(i["number"], f"@{sender} — {what} requires " + (
                f"approval from: {', '.join('@' + u for u in lst)} (see .github/factory-approvers.json)."
                if lst else "owner, member or collaborator access on this repository."))

        # `pull_request` may be an empty object — presence is what matters
        # (JS truthiness of {} vs Python's).
        if i.get("pull_request") is not None:
            log.info("PR comment - skipping")
        elif author.get("type") == "Bot":
            log.info("Bot comment - skipping")
        elif AGENT_MARK in body:
            log.info("Factory agent comment (marker present) - skipping")
        elif is_tracker and is_plan_release:
            if not authorized("release_scope"):
                refuse("release_scope", "planning a release")
            else:
                r.role = "scrum"
                r.release_issue = r.issue
                log.info("Release planning requested - starting the Scrum Master")
        elif is_tracker and is_approval:
            if "factory:release-ready" not in labels:
                self.say(i["number"],
                         f'"Approved" has no effect while this release is at **{self.state_of(labels)}**.\n\n'
                         "Comment `Plan release` first — the Scrum Master reads the milestone, posts the "
                         "release plan and moves this tracker to `factory:release-ready`, which is gate G0.")
            elif not authorized("release_scope"):
                refuse("release_scope", "gate G0 (release approval)")
            else:
                self.drop_label(i["number"], "factory:release-ready")
                self.port.add_labels(i["number"], ["factory:release-approved"])
                r.release_issue = r.issue
                log.info("Gate G0 approved via comment - releasing the milestone")
        elif is_review_done and "factory:in-review" in labels:
            # A human review substitutes for the Reviewer agent: the same
            # "clean" verdict shape (factory:in-review -> factory:in-test)
            # without running it. There is no "changes requested" equivalent
            # here — a human who found problems reviews the draft PR directly
            # on GitHub instead of commenting here.
            if not assoc_ok:
                self.say(i["number"],
                         f"@{sender} — marking a review done requires owner, member or collaborator access "
                         "on this repository.")
            elif IN_PROGRESS in labels:
                # Mirrors the factory:ready/Approved race guard: the Reviewer
                # may be mid-run producing this very verdict.
                self.say(i["number"],
                         "`Review Done` has no effect right now — a factory run is already live on this "
                         "issue (`factory:in-progress`).\n\n"
                         "The Reviewer may already be working out this verdict; marking it done now would "
                         "race its own result. Wait for the marker to clear, then comment again if the task "
                         "is still `factory:in-review`.")
                log.info("A run is already live on #%s - not skipping the Reviewer", i["number"])
            else:
                self.drop_label(i["number"], "factory:in-review")
                self.port.add_labels(i["number"], ["factory:in-test"])
                self.say(i["number"],
                         f"Marked reviewed by @{sender} — skipping the automated Reviewer, moving to "
                         "`factory:in-test`. This shortcut only relabels the task; if the draft PR is still "
                         "marked draft, mark it ready for review yourself.")
                log.info("Review marked done via comment - skipping the Reviewer")
        elif is_plan_tests:
            # Adoption (§4b): an epic past gate G2 has no plan and no chain
            # left to write one. Unrestricted on purpose — writing a plan only
            # adds documents and work, and the plan is reviewed before any
            # case reaches a tester.
            st = self.state_of(labels)
            if not cfg.system_tests:
                self.say(i["number"],
                         "System tests are not enabled in this repository, so there is no plan to "
                         "write.\n\nAdd `.github/factory-testing.json` with `\"system_tests\": true` "
                         "(template: `templates/factory-testing.json`) and comment `Plan tests` again. "
                         "See FACTORY.md §4b.")
            elif not assoc_ok:
                self.say(i["number"],
                         f"@{sender} — asking for a system test plan requires owner, member or "
                         "collaborator access on this repository.")
            elif (is_tracker or PROFILE_KIND in labels or FAST_TRACK in labels
                    or _is_task_title(i.get("title")) or is_test_case):
                what = ("a release tracker" if is_tracker
                        else "this repository's profile issue" if PROFILE_KIND in labels
                        else "in the fast lane, which has no change folder to plan against"
                        if FAST_TRACK in labels
                        else "a system test case" if is_test_case else "a task sub-issue")
                self.say(i["number"],
                         "`Plan tests` only works on an **epic** — a requirement issue with an approved "
                         f"spec and a task breakdown. This issue is {what}, so nothing was started.")
            elif i.get("state") == "closed" or "factory:deployed" in labels:
                self.say(i["number"],
                         "`Plan tests` has no effect here — this epic has shipped. System tests prove a "
                         "change before it is promoted, and there is nothing left to hold.\n\n"
                         "A defect in released behaviour is a new issue (or `factory:incident` if "
                         "production is affected).")
            elif st not in ADOPTABLE_STATES:
                self.say(i["number"],
                         f"`Plan tests` has no effect while this epic is at **{st}** — nothing was "
                         "started.\n\nA system test plan needs the task breakdown to work out which "
                         "tasks each case depends on, and that arrives with the **Planner** at "
                         "`factory:planned`. Ask again once it has run.")
            else:
                r.role = "testplanner"
                log.info("System test plan requested on #%s (%s) - starting the Test Planner",
                         i["number"], st)
        elif is_simulate_tests:
            # Adoption of the simulated environment (§4b, Simulated cases): the Test Planner sorts an
            # epic's existing cases into simulated and manual, keeping their numbers, and opens the
            # simulated-tests task. What runs where on staging is a release decision, so the
            # staging list owns it.
            st = self.state_of(labels)
            if cfg.simulate is None:
                self.say(i["number"],
                         "`Simulate tests` has no effect — this repository has no simulated "
                         "environment set up for system tests.\n\nIt needs a `simulate` block in "
                         "`.github/factory-testing.json`, with system tests on (template: "
                         "`templates/factory-testing.json`, FACTORY.md §4b). Nothing changed.")
            elif not authorized("staging"):
                refuse("staging", "simulating an epic's system tests")
            elif (is_tracker or PROFILE_KIND in labels or FAST_TRACK in labels
                    or _is_task_title(i.get("title")) or is_test_case or is_bug):
                self.say(i["number"],
                         "`Simulate tests` only works on an **epic** with a system test plan. This "
                         "issue is not one, so nothing was started.")
            elif i.get("state") == "closed" or "factory:deployed" in labels:
                self.say(i["number"],
                         "`Simulate tests` has no effect here — this epic has shipped.")
            elif st not in ADOPTABLE_STATES:
                self.say(i["number"],
                         f"`Simulate tests` has no effect while this epic is at **{st}** — nothing "
                         "was started.\n\nThe Test Planner sorts the cases of a plan, and the plan "
                         "comes after the **Planner**, at `factory:planned`. Ask again once it has run "
                         "— or wait: a plan written from now on is sorted as it is written.")
            else:
                r.role = "testplanner"
                log.info("Simulated tests requested on #%s (%s) - starting the Test Planner",
                         i["number"], st)
        elif is_skip_tests:
            # Skipping the cases (§4b): a release decision, so the staging
            # list owns it. On the epic it closes every open case; on a case,
            # that one. Bugs are never skipped — a found defect stays found.
            st = self.state_of(labels)
            if not cfg.system_tests:
                self.say(i["number"],
                         "System tests are not enabled in this repository, so there is nothing to "
                         "skip.\n\nSystem tests come from `.github/factory-testing.json` with "
                         "`\"system_tests\": true` (FACTORY.md §4b); without it no case exists.")
            elif is_test_case:
                if not authorized("staging"):
                    refuse("staging", "skipping a system test case")
                elif TEST_PASSED in labels or TEST_SKIPPED in labels or i.get("state") == "closed":
                    self.say(i["number"],
                             "`Skip tests` has no effect — this case is already "
                             + ("passed." if TEST_PASSED in labels else
                                "skipped." if TEST_SKIPPED in labels else "closed."))
                else:
                    epic, _cid, _t = _case_of(i.get("title"))
                    case_id = self.skip_case(i, sender)
                    fix = _BLOCKED_BY_RE.search(i.get("body") or "")
                    parent = self.port.get_issue(epic) if epic else None
                    pstate = self.state_of(_names(parent.get("labels"))) if parent else None
                    if parent:
                        self.say(epic, self.skip_summary(epic, sender, [case_id],
                                                         [fix.group(1)] if fix else [], pstate))
                    if parent and "factory:design-approved" in _names(parent.get("labels")):
                        r.role = "dispatch"
                        r.issue = str(epic)
                        log.info("Re-dispatching epic #%s - a skipped case may have completed it", epic)
            elif (is_tracker or PROFILE_KIND in labels or FAST_TRACK in labels or is_bug
                    or _is_task_title(i.get("title"))):
                what = ("a release tracker" if is_tracker
                        else "this repository's profile issue" if PROFILE_KIND in labels
                        else "in the fast lane, which has no system test plan" if FAST_TRACK in labels
                        else "a bug report — close it yourself if it is not a defect" if is_bug
                        else "a task sub-issue")
                self.say(i["number"],
                         "`Skip tests` only works on an **epic** or on one of its `test(<epic>)` "
                         f"cases. This issue is {what}, so nothing changed.")
            elif i.get("state") == "closed" or "factory:deployed" in labels:
                self.say(i["number"],
                         "`Skip tests` has no effect here — this epic has shipped, and there is "
                         "nothing left to hold.")
            elif st not in SKIP_ACCEPT_STATES:
                self.say(i["number"],
                         f"`Skip tests` has no effect while this epic is at **{st}** — its cases are "
                         "not runnable yet.\n\nSkipping is accepted from `factory:design-approved` "
                         "onward, once the plan is merged and the cases exist; from there it closes "
                         "every open case as `factory:test-skipped` and the epic stops waiting on them.")
            elif not authorized("staging"):
                refuse("staging", "skipping this epic's system tests")
            else:
                cases = self.open_cases(i["number"])
                if not cases:
                    self.say(i["number"],
                             f"Nothing to skip — this epic has no open system test case. "
                             f"@{sender}, nothing changed.")
                else:
                    skipped, fixes = [], []
                    for c in cases:
                        fix = _BLOCKED_BY_RE.search(c.get("body") or "")
                        if fix and TEST_FAILED in _names(c.get("labels")):
                            fixes.append(fix.group(1))
                        skipped.append(self.skip_case(c, sender))
                    self.say(i["number"], self.skip_summary(i["number"], sender, skipped, fixes, st))
                    if st == "factory:design-approved":
                        r.role = "dispatch"
                        log.info("Tests skipped on epic #%s - re-dispatching to settle completeness",
                                 i["number"])
                    else:
                        log.info("Tests skipped on epic #%s at %s", i["number"], st)
        elif bug_ctl is not None:
            # Raising a bug (§4c). Accepted on the epic itself or on any of its
            # children, because a tester who finds one is usually reading a
            # task or a case, not the epic.
            title, report = bug_ctl
            epic_no: int | None = None
            elsewhere: str | None = None
            kind = ""
            if is_tracker:
                kind = "a release tracker"
            elif PROFILE_KIND in labels:
                kind = "this repository's profile issue"
            elif FAST_TRACK in labels:
                kind = "in the fast lane, which has no epic and no epic branch to fix anything into"
            elif _is_task_title(i.get("title")) or is_test_case or is_bug:
                m = re.match(r"^(?:task|test|bug)\((\d+)\)", i.get("title") or "")
                epic_no = int(m.group(1)) if m else None
                repo_ref, body_number = epic_ref_from_body(i.get("body"))
                if (repo_ref and body_number == epic_no
                        and repo_ref != f"{self.port.owner}/{self.port.repo}"):
                    elsewhere = repo_ref
            else:
                epic_no = i["number"]
            parent = (i if epic_no == i["number"]
                      else self.port.get_issue(epic_no) if epic_no else None)
            parent_labels = _names(parent.get("labels")) if parent else []
            parent_state = self.sole_state(parent_labels) if parent else None
            if not cfg.bug_reports:
                self.say(i["number"],
                         "`Bug` has no effect — bug reports are not enabled in this repository "
                         "(`.github/factory-testing.json`, FACTORY.md §4c). Nothing was raised.\n\n"
                         'Add `"bug_reports": true` to that file (turning system tests on turns '
                         "bug reports on with them) and comment again.")
            elif not assoc_ok:
                self.say(i["number"],
                         f"@{sender} — raising a bug requires owner, member or collaborator "
                         "access on this repository.")
            elif kind:
                self.say(i["number"],
                         "`Bug` only works against an **epic** the factory has built — the "
                         f"requirement issue, or one of its tasks or cases. This issue is {kind}, "
                         "so nothing was raised.")
            elif elsewhere:
                self.say(i["number"],
                         f"This issue's epic is in **{elsewhere}**, and a bug report lives beside "
                         "the epic it is raised against (FACTORY.md §4c). Comment `Bug` on the "
                         "epic over there, with the same report, and the fix is filed in the repo "
                         "that owns it.")
            elif parent is None:
                self.say(i["number"],
                         "`Bug` needs an epic to raise the defect against, and this thread names "
                         f"none{'' if epic_no is None else f' that this repository has (#{epic_no})'}."
                         "\n\nComment `Bug` on the epic itself, or on one of its tasks or cases, "
                         "or file an issue labelled `factory:bug` with an `Epic: #<n>` line.")
            elif parent.get("state") == "closed" or "factory:deployed" in parent_labels:
                self.say(i["number"],
                         f"Epic #{parent['number']} has shipped, so a defect in it is not a bug "
                         "report against the change any more — that change has left the factory. "
                         "File it as an ordinary issue, or `factory:incident` if production is "
                         "affected (FACTORY.md §8). Nothing was raised.")
            elif parent_state not in BUG_ACCEPT_STATES:
                self.say(i["number"],
                         f"`Bug` has no effect while epic #{parent['number']} is at "
                         f"**{self.state_of(parent_labels)}** — nothing was raised.\n\nA bug is a "
                         "defect in code the factory has **built**, and this epic has not built "
                         "any yet. What you have is a requirement: file it as an issue and it "
                         "enters intake. Bugs are accepted from `factory:design-approved` "
                         "onward, when the first task has landed (FACTORY.md §4c).")
            elif not report or not title:
                self.say(i["number"],
                         "`Bug` needs the report underneath it — what you saw, what you did and "
                         "what you expected. Nothing was raised.\n\nUnlike every other factory "
                         "control this one reads past its first line, so put the detail in the "
                         "same comment:\n\n"
                         "```\nBug: the discount is ignored on the checkout total\n"
                         "Steps: add SAVE10 to a cart of 100.00, go to checkout\n"
                         "Saw: total 100.00 — expected 90.00\n```")
            else:
                self.raise_bug(parent["number"], title, report, sender, source=i)
        elif is_test_passed and is_test_case and MANUAL_TEST in labels:
            # The tester's verdict. `testers` falls back to the implementation
            # list (someone always owns it), then to any collaborator.
            if not authorized("testers"):
                refuse("testers", "recording a system test as passed")
            else:
                epic, case_id, _title = _case_of(i.get("title"))
                self.drop_label(i["number"], MANUAL_TEST)
                self.port.add_labels(i["number"], [TEST_PASSED])
                self.say(i["number"],
                         f"**{case_id or 'This case'} passed** — recorded by @{sender}. Closing it.")
                try:
                    self.port.update_issue_state(i["number"], "closed")  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - a stuck-open case is not a failed route
                    log.warning("Could not close system test #%s", i["number"])
                log.info("System test #%s passed - closed", i["number"])
                # The last pass is what completes an epic (§4b), and the
                # Dispatcher is the one place that decides completeness.
                parent = self.port.get_issue(epic) if epic else None
                if parent and self.re_dispatchable(_names(parent.get("labels"))):
                    r.role = "dispatch"
                    r.issue = str(epic)
                    log.info("Re-dispatching epic #%s - a pass may have completed it", epic)
        elif is_test_failed and is_test_case and (
                MANUAL_TEST in labels
                or (TEST_FAILED in labels and not _BLOCKED_BY_RE.search(i.get("body") or ""))):
            # A failure only adds work, so any collaborator may report one. A case at
            # `factory:test-failed` with no fix yet failed in the simulated environment: the run
            # records the failure and opens nothing, and this is the person turning it into a fix
            # (simulated-system-tests D6, D8a).
            epic, case_id, case_title = _case_of(i.get("title"))
            already = _BLOCKED_BY_RE.search(i.get("body") or "")
            simulated_failure = TEST_FAILED in labels
            if not assoc_ok:
                self.say(i["number"],
                         f"@{sender} — reporting a system test failure requires owner, member or "
                         "collaborator access on this repository.")
            elif already:
                self.say(i["number"],
                         f"This case is already failed — the fix is #{already.group(1)}, and this case "
                         "returns to `factory:manual-test` when it lands. Add what you saw to that "
                         "thread rather than filing a second fix.")
            else:
                parent = self.port.get_issue(epic) if epic else None
                expedited = bool(parent) and EXPEDITE in _names(parent.get("labels"))
                # `Test Failed, expedite`: this one fix advances itself, from an expedite approver.
                expedite_fix = failed_expedite and not expedited and authorized("expedite")
                quoted = "\n".join("> " + line for line in (body or "").strip().split("\n"))
                fix = self.port.create_issue(
                    title=f"task({epic}): fix {case_id or 'a system test'} — {case_title}",
                    body="\n".join([
                        "A system test case failed. This task is the fix.",
                        "",
                        f"- Case: #{i['number']} ({case_id or 'unnumbered'}) — {case_title}",
                        f"- Reported by: @{sender}",
                        f"- Epic: #{epic}",
                        "",
                        "What the tester saw:" if not simulated_failure else
                        "It failed in the simulated environment; the run and the failing steps are in "
                        f"the case's comments (#{i['number']}).",
                        "",
                        quoted,
                        "",
                        "The case, its steps and its expected result are in the epic's system test plan "
                        "(`system-tests/test-plan.md` in the change folder). Fix the behaviour the case "
                        "proves — not the case.",
                        "",
                        AGENT_MARK,
                    ]),
                    labels=["factory:ready"] + ([EXPEDITE] if expedite_fix else []),
                )
                if expedited or expedite_fix:
                    self.expedited_fix = fix["number"]
                impl = cfg.approver_list("implementation")
                self.say(fix["number"],
                         "Filed from a failed system test — this epic is expedited, so its implementer "
                         "starts on its own. Nothing to approve."
                         if expedited else
                         f"Filed from a failed system test and expedited by @{sender}: this task "
                         "advances itself through implementation, review, testing and assembly, up to "
                         "gate GS. Nothing to approve."
                         if expedite_fix else
                         "Filed from a failed system test. An implementer can start: comment `Approved` "
                         "here, run the \"Factory pipeline\" workflow with role=implementer and this "
                         "issue number, or press **Approve** in the Compass."
                         + (" cc " + ", ".join("@" + u for u in impl) if impl else ""))
                try:
                    self.port.update_issue_body(  # type: ignore[attr-defined]
                        i["number"],
                        f"{(i.get('body') or '').rstrip()}\n\nBlocked by #{fix['number']}\n")
                except Exception:  # noqa: BLE001 - the label still records the failure
                    log.warning("Could not append the fix marker to #%s", i["number"])
                if MANUAL_TEST in labels:
                    self.drop_label(i["number"], MANUAL_TEST)
                if TEST_FAILED not in labels:
                    self.port.add_labels(i["number"], [TEST_FAILED])
                not_expedited = (
                    "\n\nThe fix was not expedited: expediting it needs an expedite approver "
                    "(`.github/factory-approvers.json`, `expedite`). It waits for an implementer start "
                    "as usual." if failed_expedite and not expedited and not expedite_fix else "")
                self.say(i["number"],
                         f"**{case_id or 'This case'} failed** — "
                         + ("turned into a fix" if simulated_failure else "reported")
                         + f" by @{sender}. Filed #{fix['number']} to fix it"
                         + (", expedited" if expedite_fix else "") + ".\n\n"
                         "This case waits at `factory:test-failed` until that task is implemented, "
                         "reviewed, tested and assembled; the Dispatcher then puts it back to "
                         "`factory:manual-test` for a re-run"
                         + (", and the next simulated run records it again." if simulated_failure else ".")
                         + not_expedited)
                log.info("System test #%s failed - filed fix #%s", i["number"], fix["number"])
        elif is_test_passed and is_bug and BUG_RETEST in labels:
            # The re-test verdict (§4c). Same two words a case takes, because a
            # re-test is a test, and the same list owns them.
            if not authorized("testers"):
                refuse("testers", "confirming a bug repair")
            else:
                epic, btitle = _bug_of(i.get("title"))
                self.drop_label(i["number"], BUG_RETEST)
                self.port.add_labels(i["number"], [BUG_VERIFIED])
                self.say(i["number"],
                         f"**Repair confirmed** — recorded by @{sender}. Closing this bug.")
                try:
                    self.port.update_issue_state(i["number"], "closed")  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - a stuck-open bug is not a failed route
                    log.warning("Could not close bug #%s", i["number"])
                log.info("Bug #%s confirmed repaired - closed", i["number"])
                # The last confirmation is what completes an epic (§4c), and
                # the Dispatcher is the one place that decides completeness.
                parent = self.port.get_issue(epic) if epic else None
                if parent and "factory:design-approved" in _names(parent.get("labels")):
                    r.role = "dispatch"
                    r.issue = str(epic)
                    log.info("Re-dispatching epic #%s - a confirmed repair may have completed it",
                             epic)
        elif is_test_failed and is_bug and BUG_RETEST in labels:
            # Still there after a fix. That is the same bug, not a new one: one
            # report, one thread, however many rounds it takes.
            epic, btitle = _bug_of(i.get("title"))
            if not assoc_ok:
                self.say(i["number"],
                         f"@{sender} — reporting a bug as still open requires owner, member or "
                         "collaborator access on this repository.")
            elif epic is None:
                self.say(i["number"],
                         "This bug's title does not name its epic, so there is nothing to file a "
                         "fix against. Retitle it `bug(<epic>): <title>` and comment again.")
            else:
                fix = self.file_bug_fix(i, i.get("body") or "", epic, btitle,
                                        f"Still failing after the previous fix.\n\n{body}", sender,
                                        again=True)
                self.drop_label(i["number"], BUG_RETEST)
                self.port.add_labels(i["number"], [BUG_OPEN])
                self.say(i["number"],
                         f"**Still open** — reported by @{sender}. Filed #{fix['number']} to fix "
                         "it.\n\nThis is the same bug, not a new one: it waits at "
                         "`factory:bug-open` until that task is assembled, and comes back to you "
                         "for another re-test when it lands.")
                log.info("Bug #%s still open - filed fix #%s", i["number"], fix["number"])
        elif is_approval and "factory:ready" in labels:
            if not authorized("implementation"):
                refuse("implementation", "starting implementation")
            elif IN_PROGRESS in labels:
                # A second start is the one thing the state cannot refuse on its
                # own: the implementer only leaves factory:ready when it flips to
                # factory:in-review at the end, so the label still reads "ready"
                # for the whole run and a second Approved would route a second
                # implementer onto the same task and the same branch. The run
                # marker is the fact that answers it.
                self.say(i["number"],
                         "`Approved` has no effect right now — a factory run is already live on this "
                         "issue (`factory:in-progress`).\n\n"
                         "The implementer is still working; approving again would start a second one on "
                         "the same task and the same branch. The marker is removed when the run ends, "
                         "whatever the outcome — if this task is still `factory:ready` then, approve "
                         "again to restart it.")
                log.info("A run is already live on #%s - not starting a second implementer", i["number"])
            else:
                r.role = "implementer"
                log.info("Implementation approved via comment - starting implementer")
        elif is_approval and ("factory:spec-ready" in labels or "factory:design-ready" in labels):
            spec = "factory:spec-ready" in labels
            gate_key = "spec" if spec else "design"
            if not authorized(gate_key):
                refuse(gate_key, f"this gate ({'G1 spec' if spec else 'G2 design'} approval)")
                return
            r.role = self.approve_gate(i["number"], spec) or "none"
            if r.role != "none":
                log.info("Gate approved via comment - continuing with %s", r.role)
        elif is_approval and EPIC_READY in labels:
            # Gate GS (FACTORY.md §4). Unlike G1/G2 there is no document PR to
            # merge and no label to flip here: the Release Manager moves the
            # epic to factory:in-staging when the integration merge and the
            # staging verification have actually happened, so a release that
            # fails leaves the epic at factory:epic-ready with the gate still
            # open for a retry.
            open_bugs = self.open_bugs(i["number"]) if self.bugs_hold_gs() else []
            if not authorized("staging"):
                refuse("staging", "gate GS (releasing this epic to staging)")
            elif open_bugs:
                # A bug raised after the epic reached this state does not
                # revoke it — the factory never moves an epic backwards (§4b)
                # — so the hold lands here, at the moment somebody asks to
                # release it. Under advisory, or with no epic branch, there is
                # nothing to hold and this list is evidence instead.
                self.say(i["number"], self.bug_blocker(open_bugs))
                log.info("Gate GS held on #%s - %s open bug(s)", i["number"], len(open_bugs))
            elif IN_PROGRESS in labels:
                self.say(i["number"],
                         "`Approved` has no effect right now — a factory run is already live on this "
                         "epic (`factory:in-progress`).\n\n"
                         "Wait for the marker to clear, then approve again if the epic is still "
                         "`factory:epic-ready`.")
                log.info("A run is already live on #%s - not starting the release", i["number"])
            else:
                r.role = "release"
                log.info("Gate GS approved via comment - starting the Release Manager")
        elif "factory:blocked" not in labels:
            if is_approval:
                self.say(i["number"],
                         f'"Approved" has no effect while this is at **{self.state_of(labels)}** — nothing was started.\n\n'
                         "It advances the pipeline from:\n"
                         "- `factory:release-ready` (a release tracker) — approves gate G0 and releases the whole milestone\n"
                         "- `factory:spec-ready` — approves gate G1 and starts the planner\n"
                         "- `factory:design-ready` — approves gate G2 and starts the dispatcher\n"
                         "- `factory:ready` (a task sub-issue) — starts its implementer\n"
                         "- `factory:epic-ready` (an epic) — approves gate GS and releases the epic to staging\n\n"
                         + ("This issue is in the backlog: add it to a release milestone, then approve that "
                            "release's tracker issue.\n\n" if "factory:backlog" in labels else "")
                         + ("This task is merged onto its epic branch and green there (FACTORY.md §6b) and "
                            "is done. It waits for its siblings; when the last one lands, the **epic** goes "
                            "to `factory:epic-ready` and asks for gate GS there, not here.\n\n"
                            if "factory:on-epic" in labels else "")
                         + ("This is at gate G3: it is already on the integration branch and green there, and "
                            "ships when a human merges the promotion PR(s) the Release Manager listed. That "
                            "merge click is the gate — there is nothing here for a comment to approve.\n\n"
                            if "factory:in-staging" in labels else "")
                         + 'From any other state, use Actions → "Factory pipeline" → Run workflow with the role you want. '
                           "Gate G3 (production) is deliberately not comment-approvable.")
            elif is_plan_release:
                pms = i.get("milestone")
                t = self.tracker_for(pms["number"]) if pms else None
                self.say(i["number"],
                         "`Plan release` only works on a **release tracker** — the issue labelled "
                         "`factory:release` that the factory opens for a milestone. This is a requirement "
                         "issue, so nothing was started.\n\n"
                         + (f"Its release is tracked in #{t['number']} — comment `Plan release` there."
                            if t else
                            (f"**{pms['title']}** has no release tracker yet; one is opened when the milestone "
                             "is created or first used." if pms else
                             "This issue is not in a milestone, so there is no release to plan.")))
            elif is_review_done:
                self.say(i["number"],
                         f'"Review Done" has no effect while this is at **{self.state_of(labels)}** — nothing '
                         "changed.\n\n"
                         "It only applies to `factory:in-review`: marking a human review complete so the task "
                         "moves to `factory:in-test` without waiting on the Reviewer agent.")
            elif is_test_passed or is_test_failed:
                what = '"Test Passed"' if is_test_passed else '"Test Failed"'
                if is_bug:
                    # The same two words answer a bug's re-test (§4c), so a
                    # verdict on one that is not waiting for a re-test gets the
                    # bug's story, not the test plan's.
                    self.say(i["number"],
                             f"{what} has no effect while this bug is at "
                             f"**{self.state_of(labels)}**" + (
                                 " — it is closed, and a confirmed repair stays confirmed."
                                 if BUG_VERIFIED in labels else
                                 ". It becomes `factory:bug-retest` when the task fixing it is "
                                 "assembled onto the epic branch, and that is when a re-test "
                                 "verdict means something (FACTORY.md §4c)."))
                elif not cfg.system_tests:
                    self.say(i["number"],
                             f"{what} has no effect — system tests are not enabled in this repository "
                             "(`.github/factory-testing.json`, FACTORY.md §4b). Nothing changed.")
                elif not is_test_case:
                    self.say(i["number"],
                             f"{what} only applies to a **system test case** — a `test(<epic>)` "
                             "sub-issue the Test Planner opened. This is not one, so nothing changed.")
                elif TEST_PASSED in labels:
                    self.say(i["number"], f"{what} has no effect — this case has already passed.")
                elif TEST_SKIPPED in labels:
                    self.say(i["number"],
                             f"{what} has no effect — this case was skipped and is closed. To run it "
                             "after all, reopen it and apply `factory:manual-test`.")
                elif TEST_FAILED in labels:
                    fx = _BLOCKED_BY_RE.search(i.get("body") or "")
                    self.say(i["number"],
                             f"{what} has no effect while this case is at `factory:test-failed`" + (
                                 f" — its fix is #{fx.group(1)}, and the case returns to "
                                 "`factory:manual-test` when that lands." if fx else
                                 " — a fix is in flight, and the case returns to `factory:manual-test` "
                                 "when it lands."))
                else:
                    self.say(i["number"],
                             f"{what} has no effect yet — this case is not runnable.\n\n"
                             "It becomes `factory:manual-test` when its plan is merged and every task it "
                             "lists under `Blocked by` is assembled onto the epic branch (or staging, for "
                             "an epic without one). The Dispatcher says so on the epic when it releases it.")
            log.info("Issue not factory:blocked - comments only resume blocked stages or approve gates")
        else:
            resume = {
                "factory:release-planning": "scrum",
                "factory:intake": "intake",
                "factory:spec-approved": "planner",
                "factory:planned": "architect",
                "factory:design-approved": "dispatch",
                # A task held mid-pipeline resumes the stage that halted it —
                # what the blocked notice promises. At factory:ready that is
                # the Reviewer's rework cap (§8): the reply is the human
                # allowing another implementer round, so it is authorised
                # like an `Approved` start. Reviewer and QA have no approver
                # list of their own (§2b), so any reply resumes them.
                "factory:ready": "implementer",
                # Gate GS approved but the Release Manager stopped before the
                # integration merge (a repo of the train not ready, a
                # conflict). Its questions are answered here, so the reply
                # re-runs it, authorised like the gate itself.
                EPIC_READY: "release",
                "factory:in-review": "reviewer",
                "factory:in-test": "qa",
            }
            for lbl, role in resume.items():
                if lbl in labels:
                    r.role = role
                    break
            if r.role == "none" and all(
                    x == "factory:blocked" for x in labels
                    if x.startswith("factory:") and x != IN_PROGRESS):
                r.role = "scrum" if is_tracker else "intake"
            if r.role == "implementer" and not authorized("implementation"):
                refuse("implementation", "another implementer round on this task")
                r.role = "none"
                return
            if r.role == "release" and not authorized("staging"):
                refuse("staging", "the Release Manager on this epic")
                r.role = "none"
                return
            if r.role != "none":
                log.info("Human reply on blocked issue - resuming %s", r.role)
                if r.role == "scrum":
                    r.release_issue = r.issue
                self.drop_label(i["number"], "factory:blocked")
            else:
                self.say(i["number"],
                         f"This issue is `factory:blocked` at **{self.state_of(labels)}**, which has no automatic resume "
                         "step — your reply did not restart anything. Start the role you want on this issue from the "
                         "Compass, or with Actions → \"Factory pipeline\" → Run workflow where the Actions "
                         "engine runs this repo.")
                log.info("Blocked at a stage without an automatic resume mapping - use Run workflow")

    # -- issues -------------------------------------------------------------
    def _route_issues(self, payload: dict[str, Any], r: RouteResult) -> None:
        cfg = self.cfg
        i = payload["issue"]
        r.issue = str(i["number"])
        labels = _names(i.get("labels"))
        # The orthogonal markers are not states: an issue filed expedited
        # (the Compass's fast lane applies `factory:expedite` with
        # `factory:intake` at creation) still has nothing but intake on it.
        # Counting the marker as a second state skipped intake, and the
        # issue sat at `factory:intake` with no run and no word.
        states = [x for x in labels if x.startswith("factory:") and x not in ORTHOGONAL]
        action = payload.get("action")

        if action == "opened":
            if (i.get("user") or {}).get("type") == "Bot":
                log.info("Bot-authored issue - skipping")
            elif RELEASE_KIND in labels:
                log.info("Release tracker issue - skipping")
            elif _is_task_title(i.get("title")):
                log.info("Factory task sub-issue - skipping")
            elif FAST_TRACK in labels:
                r.role = "fasttrack"
                log.info("Filed as factory:fast-track - running the fast lane")
            elif PROFILE_KIND in labels:
                r.role = "profiler"
                log.info("Filed as factory:profile - drafting the repo profile")
            elif BUG_KIND in labels:
                # A bug report filed from the issue form (§4c). The author's
                # own access decides: the label path below is privileged by
                # the act of labelling, this one is not.
                self.adopt_bug(i, i.get("author_association") in (
                    "OWNER", "MEMBER", "COLLABORATOR"))
            elif any(x != "factory:intake" for x in states):
                log.info("Issue already carries a factory state - skipping")
            else:
                parked = False
                if cfg.gating and not any(x in cfg.exempt_labels for x in labels):
                    ms = i.get("milestone")
                    tracker = self.ensure_tracker(ms) if ms else None
                    approved = tracker and "factory:release-approved" in _names(tracker.get("labels"))
                    if not approved:
                        parked = True
                        self.drop_label(i["number"], "factory:intake")
                        self.port.add_labels(i["number"], ["factory:backlog"])
                        if tracker:
                            self.queued_notice(i["number"], ms, tracker)
                        else:
                            self.say(i["number"],
                                     (f"Queued for release **{ms['title']}** — that milestone has no release tracker "
                                      "(`auto_create_release_issue` is off), so nothing can approve it yet.\n\n"
                                      "Open a `release(<milestone>)` tracker issue for it, or approve gate G0 by hand.")
                                     if ms else
                                     ("Parked in `factory:backlog` — this repo runs **release-gated intake**.\n\n"
                                      "Add this issue to a milestone (the milestone *is* the release). The factory "
                                      "opens a release tracker for it; comment `Plan release` there to get a release "
                                      "plan, and approve it to start every issue in the release at once.\n\n"
                                      f"A small change does not need a release slot: `{FAST_TRACK}` skips this "
                                      "queue and hands it to the fast lane, which implements it and opens a PR for review."))
                        log.info("Release gating on - parked in factory:backlog")
                    else:
                        log.info("Milestone %s is already released - entering intake now", ms["number"])
                if not parked:
                    if "factory:intake" not in labels:
                        self.port.add_labels(i["number"], ["factory:intake"])
                        log.info("Applied factory:intake")
                    r.role = "intake"

        elif action in ("milestoned", "demilestoned"):
            ms = payload.get("milestone")
            if not cfg.gating:
                log.info("Release gating is off - milestone changes are informational only")
            elif ((i.get("user") or {}).get("type") == "Bot" or RELEASE_KIND in labels
                  or _is_task_title(i.get("title"))):
                log.info("Release tracker or factory sub-issue - skipping")
            elif any(x in cfg.exempt_labels for x in labels):
                log.info("Issue is exempt from release gating - skipping")
            elif not self.not_started(labels):
                log.info("Issue is already in flight (%s) - milestone change does not move it",
                         ", ".join(states))
            elif action == "milestoned":
                tracker = self.ensure_tracker(ms) if ms else None
                approved = tracker and "factory:release-approved" in _names(tracker.get("labels"))
                if approved:
                    self.drop_label(i["number"], "factory:backlog")
                    if "factory:intake" not in labels:
                        self.port.add_labels(i["number"], ["factory:intake"])
                    r.role = "intake"
                    self.say(i["number"],
                             f"Added to **{ms['title']}**, which is already approved "
                             f"({'#' + str(tracker['number']) if tracker else ''}) — entering intake now.")
                elif "factory:backlog" not in labels:
                    self.drop_label(i["number"], "factory:intake")
                    self.port.add_labels(i["number"], ["factory:backlog"])
                    self.queued_notice(i["number"], ms, tracker)
                    log.info("Queued in milestone %s - waiting for gate G0", ms["number"])
                else:
                    self.queued_notice(i["number"], ms, tracker)
                    log.info("Queued in milestone %s - already in factory:backlog", ms["number"])
            elif "factory:backlog" not in labels:
                self.drop_label(i["number"], "factory:intake")
                self.port.add_labels(i["number"], ["factory:backlog"])
                self.say(i["number"],
                         f"Removed from **{ms['title'] if ms else 'its milestone'}** — parked in "
                         "`factory:backlog` until it is part of an approved release.")

        elif action == "closed":
            # A bug closed by hand — "not a defect", or a duplicate — is the
            # other way an epic's last hold comes off (§4c), so it re-dispatches
            # exactly as a merged task does.
            m = re.match(r"^(?:task|bug)\((\d+)\)", i.get("title") or "")
            if not m:
                log.info("Not a factory task or bug sub-issue - nothing to re-dispatch")
            else:
                # The epic is not necessarily in this repo. A cross-repo epic
                # (FACTORY.md §7) keeps its tasks in the repos that implement
                # them and the epic where it was filed; the task body carries
                # the qualified "Part of owner/repo#N" marker for exactly
                # this. Looking #N up here instead found nothing — or, worse,
                # a completely unrelated issue that happens to have that
                # number — so the dependents of every closed task in a
                # cross-repo epic were silently never released.
                epic = m.group(1)
                epic_repo, body_number = epic_ref_from_body(i.get("body"))
                if body_number is not None and str(body_number) != epic:
                    # The title's task(N) is authoritative for the number.
                    log.info("Task #%s body points at #%s but its title says task(%s) - "
                             "trusting the title", i["number"], body_number, epic)
                    epic_repo = None
                port = self.port
                if epic_repo and epic_repo != f"{self.port.owner}/{self.port.repo}":
                    if self.port_for is None:
                        log.warning("Task #%s belongs to epic %s#%s in another repo and this "
                                    "engine has no cross-repo access - not re-dispatching",
                                    i["number"], epic_repo, epic)
                        return
                    owner, name = epic_repo.split("/", 1)
                    port = self.port_for(owner, name)
                parent = port.get_issue(int(epic))
                parent_labels = _names(parent.get("labels")) if parent else []
                where = epic_repo or f"{self.port.owner}/{self.port.repo}"
                if not self.re_dispatchable(parent_labels):
                    log.info("Epic %s#%s is not in a dispatchable phase - not re-dispatching",
                             where, epic)
                else:
                    r.role = "dispatch"
                    r.issue = epic
                    if port is not self.port:
                        r.repo = epic_repo
                    log.info("Task #%s closed - re-dispatching epic %s#%s to release dependents",
                             i["number"], where, epic)

        elif action == "unlabeled":
            # Only one removal is worth a word. Taking expedite off puts humans
            # back in the loop, which is always allowed and never checked — but
            # it silently changes what the issue is waiting for, and the
            # hand-off notice for its current state was posted back when the
            # factory was going to advance it.
            if (payload.get("label") or {}).get("name") == EXPEDITE:
                self.say(i["number"], "\n".join([
                    "**No longer expedited.** Auto-advance is off; runs already live finish "
                    "normally and no label changed.",
                    "",
                    f"This issue is at **{self.state_of(labels)}**, and from here the normal "
                    "gates and start controls apply again — see the hand-off notice for that "
                    "state, or FACTORY.md §3.",
                ]))
                log.info("%s removed from #%s - auto-advance stopped", EXPEDITE, i["number"])

        elif action == "labeled":
            name = (payload.get("label") or {}).get("name")
            sender = (payload.get("sender") or {}).get("login")
            if name == IN_PROGRESS:
                log.info("%s is a run marker applied by this pipeline - nothing to route", IN_PROGRESS)
                return
            # A system test case (§4b) moves on two comments and the
            # Dispatcher, never on a role. A code state applied to one — by
            # hand, or by a script that mistook it for a task — would put an
            # implementer, reviewer or QA run on a document.
            if (_is_test_title(i.get("title")) and name in CODE_STATES
                    and not _sender_is_app(payload)):
                self.drop_label(i["number"], name)
                self.say(i["number"],
                         f"`{name}` was applied by @{sender}, but this is a **system test case**, not a "
                         "task. Reverted.\n\nCases are released to `factory:manual-test` by the "
                         "Dispatcher once the code they exercise is assembled, and they move from there "
                         "on exactly `Test Passed` or exactly `Test Failed` (FACTORY.md §4b). No "
                         "implementer, reviewer or QA run is ever started on one.")
                log.info("Reverted %s on system test case #%s", name, i["number"])
                return
            # Same for a bug report (§4c): the report is the record of a
            # defect, and the work is the task the factory filed to fix it.
            # A code state here would put an implementer on the record.
            if (_is_bug_title(i.get("title")) and name in CODE_STATES
                    and not _sender_is_app(payload)):
                self.drop_label(i["number"], name)
                fix = _BLOCKED_BY_RE.search(i.get("body") or "")
                self.say(i["number"],
                         f"`{name}` was applied by @{sender}, but this is a **bug report**, not a "
                         "task. Reverted.\n\nThe work is "
                         + (f"#{fix.group(1)}, the task filed to fix it"
                            if fix else "the task the factory files to fix it")
                         + " — that is where an implementer, a reviewer and QA run. This report "
                         "moves to `factory:bug-retest` when the fix is assembled, and closes on "
                         "exactly `Test Passed` (FACTORY.md §4c).")
                log.info("Reverted %s on bug report #%s", name, i["number"])
                return
            if name == BUG_KIND:
                # Applying a label needs write access, so this path is
                # privileged by definition. A report `raise_bug` already made
                # is skipped: it is retitled `bug(<epic>)` and carries a bug
                # state. The App applying the label is not enough to skip on —
                # the Intake Analyst turns an issue into a bug by labelling it,
                # as the App, and mirror#93 (11 Nov 2026) was left with no
                # state at all because this branch assumed `raise_bug` had.
                if _is_bug_title(i.get("title")) or any(
                        x in BUG_STATES for x in _names(i.get("labels"))):
                    log.info("#%s is already a bug report - nothing to adopt", i["number"])
                else:
                    self.adopt_bug(i, True)
                return
            gate_of = {
                "factory:release-approved": "release_scope",
                "factory:spec-approved": "spec",
                "factory:design-approved": "design",
            }
            role_map = {"factory:spec-approved": "planner", "factory:design-approved": "dispatch"}
            if name in gate_of:
                lst = cfg.approver_list(gate_of[name])
                # The revert exists to stop a person hand-applying an approved
                # label to walk past a gate. It must not fire on the factory's
                # own writes: this engine acts as a GitHub App, whose label
                # changes DO emit events (the Actions engine's workflow token
                # does not, which is why only this side ever saw it). Without
                # the exemption the router reverted the very label it had just
                # applied after a gate approval, and the epic ended up
                # carrying no state at all — not design-approved, not
                # design-ready, nothing, with the whole chain silently
                # stranded behind it. Same reasoning as the comment router
                # skipping Bot authors: an App's write is the factory's, and
                # the factory only applies these after it has authorised them.
                if lst and sender not in lst and not _sender_is_app(payload):
                    self.drop_label(i["number"], name)
                    self.say(i["number"],
                             f"`{name}` was applied by @{sender}, but this gate requires "
                             f"{', '.join('@' + u for u in lst)} (see .github/factory-approvers.json). Reverted.")
                elif name == "factory:release-approved":
                    self.drop_label(i["number"], "factory:release-ready")
                    r.release_issue = r.issue
                else:
                    r.role = role_map[name]
            notify_of = {
                "factory:release-ready": ("release_scope", "Gate G0 (release approval)"),
                "factory:spec-ready": ("spec", "Gate G1 (spec approval)"),
                "factory:design-ready": ("design", "Gate G2 (design approval)"),
                EPIC_READY: ("staging", "Gate GS (releasing this epic to staging)"),
                "factory:in-staging": ("release", "Gate G3 (promotion to the default branch)"),
                "factory:ready": ("implementation", "Implementation start"),
                MANUAL_TEST: ("testers", "A system test case"),
                BUG_RETEST: ("testers", "A bug re-test"),
            }
            # An expedited task's implementer starts here rather than waiting
            # for a click that expedite has already given (§4a), so the
            # implementation approvers are not asked for one. Every other
            # hand-off label still notifies — GS and G3 especially, which
            # expedite never waives.
            #
            # The App exemption is the mirror image of the gate labels above:
            # when the Dispatcher (running as this App) applies factory:ready,
            # the graph's own chain fans the implementers out from the run that
            # applied it, and the webhook echoing that write back must not
            # start a second implementer on the same task and branch. Every
            # other sender — a human, the Console, the reconciler replaying a
            # step this process missed — is a factory:ready nothing else is
            # acting on, and is exactly the case that used to park silently.
            notify_skipped = False
            if name == "factory:ready" and is_expedited(self.port, i, self.port_for):
                notify_skipped = True
                if _sender_is_app(payload):
                    log.info("#%s reached factory:ready on this App's own write - the "
                             "run that applied it starts the implementer", i["number"])
                elif "factory:blocked" in labels:
                    # The one expedited case with nothing to start and nobody
                    # to ping: expedite waived the click, so asking for it
                    # would be a lie, and staying silent is what parked these
                    # tasks in the first place. Say what is actually true.
                    self.say(i["number"],
                             "This task is `factory:ready` and expedited, so no approval is "
                             "waiting on anyone — but it is also `factory:blocked`, and expedite "
                             "does not advance a blocked task. Reply here to unblock it, then "
                             "re-apply `factory:ready` (or comment `Approved`) to start the "
                             "implementer.")
                    log.info("#%s is expedited at factory:ready but blocked", i["number"])
                else:
                    r.role = self.expedite_now(i, labels)
                    if r.role != "none":
                        log.info("Expedited task #%s reached factory:ready - starting %s",
                                 i["number"], r.role)
            if name in notify_of and not notify_skipped:
                gate, what = notify_of[name]
                lst = cfg.approver_list(gate)
                if lst:
                    self.port.add_assignees(i["number"], lst)
                    if gate == "testers" and name == BUG_RETEST:
                        how = ("The task fixing this bug is assembled and green. Re-run what you "
                               "did when you found it, on the environment named above, then "
                               'comment exactly "Test Passed" here to close the report, or exactly '
                               '"Test Failed" if it is still there — which files another fix and '
                               "brings this bug back to you when it lands.")
                    elif gate == "testers":
                        how = ("The code this case exercises is assembled, so it can be run now. The "
                               "steps, the data and the expected result are in the epic's system test "
                               "plan, linked above. When you have run it, comment exactly "
                               '"Test Passed" or exactly "Test Failed" here, with what you saw.')
                    elif gate == "implementation":
                        how = ('Comment exactly "Approved" here to start it, or use Actions → '
                               '"Factory pipeline" → Run workflow (role: implementer, this issue number).')
                    elif gate == "staging":
                        how = ("Every task in this epic is implemented, reviewed, tested and "
                               "assembled, and none of it has touched staging yet. Comment exactly "
                               '"Approved" here and the Release Manager carries the whole epic to '
                               "the integration branch and verifies it there. That is a staging "
                               "release — production is still gate G3.")
                    elif gate == "release_scope":
                        how = ('Read the release plan above, then comment exactly "Approved" here to '
                               "release every issue in this milestone into intake.")
                    elif gate == "release":
                        how = ("This is already merged onto the integration branch and green there "
                               "(FACTORY.md §6a) — the Release Manager's integration report above is the "
                               "evidence. Merge the promotion PR(s) it lists, in that order, via the GitHub "
                               "UI. G3 is deliberately not comment-approvable.")
                    else:
                        how = ("Review the linked PR, then merge it + apply the approved label, or "
                               'comment exactly "Approved" here.')
                    self.say(i["number"],
                             f"{' '.join('@' + u for u in lst)} — **{what}** is waiting on you. {how}")
            if name == EXPEDITE:
                # Applying the marker IS the G1 and G2 approval (§4a), so the
                # application is what gets authorised — the automatic flips
                # that follow are the factory's own and need no further check.
                # Same App-write exemption as the gate labels above.
                lst = cfg.approver_list("expedite")
                refused = ""
                if lst and sender not in lst and not _sender_is_app(payload):
                    refused = (
                        f"`{EXPEDITE}` was applied by @{sender}, but putting an epic on the fast "
                        f"path requires {', '.join('@' + u for u in lst)} "
                        "(see .github/factory-approvers.json) — it pre-approves gates G1 and G2 and "
                        "every implementation start. Reverted.")
                elif RELEASE_KIND in labels:
                    refused = (f"`{EXPEDITE}` does not apply to a release tracker — gate G0 is "
                               "upstream of everything it waives, and it is never automatic. "
                               "Reverted.")
                elif PROFILE_KIND in labels:
                    refused = (f"`{EXPEDITE}` does not apply to the profile issue — the Profiler "
                               "is not a pipeline stage and has no gates. Reverted.")
                elif FAST_TRACK in labels:
                    refused = (f"`{EXPEDITE}` does not apply to a `{FAST_TRACK}` issue — the fast "
                               "lane already has no gate before G3, so there is nothing here to "
                               "waive. Reverted.")
                if refused:
                    self.drop_label(i["number"], EXPEDITE)
                    self.say(i["number"], refused)
                    log.info("Refused %s on #%s", EXPEDITE, i["number"])
                elif _sender_is_app(payload) and _is_task_title(i.get("title")):
                    # A fix the factory filed expedited (`Test Failed, expedite`): the run that
                    # filed it started its implementer, so this event starts nothing.
                    log.info("%s on task #%s came from the factory itself - already started",
                             EXPEDITE, i["number"])
                else:
                    r.role = self.expedite_now(i, labels)
                    parked: list[tuple[str, int]] = []
                    if r.role == "none" and not (
                            "factory:blocked" in labels or IN_PROGRESS in labels):
                        # The epic's own state is past everything expedite
                        # advances — dispatch has already run — so there is
                        # nothing for expedite_now to do *here*. The work it
                        # released is on the tasks, and they are sitting at
                        # factory:ready waiting for the implementation click
                        # this marker just waived. Without this, expediting an
                        # epic after its dispatcher ran said "nothing to start
                        # right now" and every task stayed parked for good:
                        # the label event that put them at factory:ready is
                        # long gone, so nothing else was ever going to look.
                        # Across the estate, not just here: a cross-repo epic
                        # (§7) keeps its sub-issues in the affected repos and
                        # nothing on the epic names them, so searching only
                        # this repo starts the coordination repo's share and
                        # parks every sibling repo's for good.
                        parked = expedited_ready_tasks(
                            self.port, i["number"], self.sibling_ports())
                    if parked:
                        here = f"{self.port.owner}/{self.port.repo}"
                        r.role = "implementer"
                        r.issues = [str(n) for _full, n in parked]
                        r.issue_repos = ["" if full == here else full
                                         for full, _n in parked]
                        self.say(i["number"], "\n".join([
                            "**Expedited.** From here this epic advances itself: gates G1 and G2 "
                            "approve themselves, and every task runs implement → review → test → "
                            "assemble with no start button (FACTORY.md §4a).",
                            "",
                            f"{len(parked)} task(s) were already waiting for the implementation "
                            "click this marker waives — starting them now:",
                            *[f"- #{n} → implementer" if full == here
                              else f"- {full}#{n} → implementer" for full, n in parked],
                            "",
                            "Two gates are never waived: **GS**, releasing the assembled epic to "
                            "staging, and **G3**, promoting it to production. Remove the label at "
                            "any time to put the other gates back.",
                        ]))
                    elif r.role == "none":
                        self.say(i["number"], "\n".join([
                            "**Expedited.** From here this epic advances itself: gates G1 and G2 "
                            "approve themselves, and every task runs implement → review → test → "
                            "assemble with no start button (FACTORY.md §4a).",
                            "",
                            "Nothing to start right now — this issue is at "
                            f"**{self.state_of(labels)}**, which expedite does not advance. It "
                            "takes effect at the next stage that would have waited for you.",
                            "",
                            "Two gates are never waived: **GS**, releasing the assembled epic to "
                            "staging, and **G3**, promoting it to production. Remove the label at "
                            "any time to put the other gates back.",
                        ]))
                    log.info("%s applied to #%s - next: %s on %s", EXPEDITE, i["number"],
                             r.role, r.issues or [i["number"]])

            if name == PROFILE_KIND:
                r.role = "profiler"
                log.info("factory:profile applied - running the Profiler")
            if name == FAST_TRACK:
                other_states = [x for x in labels if x.startswith("factory:") and x != FAST_TRACK]
                in_flight = not all(
                    x in ["factory:backlog", "factory:intake", *ORTHOGONAL] for x in other_states)
                if in_flight:
                    self.say(i["number"],
                             f"`{FAST_TRACK}` was applied, but this issue is already at "
                             f"**{self.state_of(labels)}** — "
                             "the fast lane does not take over work the pipeline has started. Remove the label to "
                             "carry on, or close this issue and file the small change separately.")
                    log.info("Fast-track on an in-flight issue (%s) - not running",
                             ", ".join(other_states))
                elif self.fast_track_done(i["number"]):
                    log.info("Fast-track already opened a PR for this issue - not running again")
                else:
                    self.drop_label(i["number"], "factory:backlog")
                    self.drop_label(i["number"], "factory:intake")
                    r.role = "fasttrack"
                    log.info("factory:fast-track applied - running the fast lane")


def expedited_ready_tasks(port: RepoPort, epic: int,
                          siblings: Sequence[RepoPort] = ()) -> list[tuple[str, int]]:
    """The epic's open `task(<epic>)` sub-issues sitting at factory:ready.

    Returned as `(owner/repo, number)` pairs, because they are not all in one
    repo: a cross-repo epic (FACTORY.md §7) lives in the coordination repo and
    keeps its sub-issues in each affected repo, so searching only `port` finds
    the coordination repo's share and silently parks every other repo's. That
    is what `siblings` is for — the rest of the estate, each already opened by
    the caller.

    The Dispatcher's own state does not move when it releases tasks — its
    output is on the tasks — so an expedited epic's fan-out is read from the
    tasks themselves. Anything already carrying a run marker or blocked is
    left alone: the same two guards a human `Approved` passes.

    A repo that cannot be listed is skipped with a warning rather than
    failing the fan-out: starting the tasks we can see beats starting none.
    """
    out: list[tuple[str, int]] = []
    seen: set[str] = set()
    for p in (port, *siblings):
        full = f"{p.owner}/{p.repo}"
        if full in seen:
            continue
        seen.add(full)
        try:
            found = p.list_issues(labels="factory:ready", state="open")
        except Exception:  # noqa: BLE001 - no fan-out is better than a wrong one
            log.warning("Could not list ready tasks for epic #%s in %s", epic, full)
            continue
        for it in found:
            if it.get("pull_request") is not None:
                continue
            m = re.match(r"^task\((\d+)\)", it.get("title") or "")
            if not m or int(m.group(1)) != epic:
                continue
            # In a sibling repo the number alone is ambiguous — task(5) there
            # could belong to some other repo's epic #5 — so the qualified
            # `Part of owner/repo#n` marker has to name this epic's repo.
            # Read exactly as `is_expedited` reads it: the title is
            # authoritative for the number, so a marker naming a different one
            # forfeits its repo and the task is a local one we cannot claim.
            if full != f"{port.owner}/{port.repo}":
                epic_repo, body_number = epic_ref_from_body(it.get("body"))
                if body_number is not None and body_number != epic:
                    epic_repo = None
                if epic_repo != f"{port.owner}/{port.repo}":
                    continue
            ls = _names(it.get("labels"))
            if IN_PROGRESS in ls or "factory:blocked" in ls:
                continue
            out.append((full, it["number"]))
    return out


def release_chain(port: RepoPort, release_issue: int) -> tuple[list[str], int]:
    """Port of the release-chain job: fan a gate-G0-approved milestone out."""
    tracker = port.get_issue(release_issue)
    if not tracker or "factory:release-approved" not in _names(tracker.get("labels")):
        log.info("Release #%s is not factory:release-approved - nothing to release.", release_issue)
        return [], 0
    mark = "<!-- factory-release-dispatched -->"
    comments = port.list_comments(release_issue)
    if any(mark in (c.get("body") or "") for c in comments):
        log.info("Release #%s was already dispatched - skipping.", release_issue)
        return [], 0
    m = re.match(r"^release\((\d+)\):", tracker.get("title") or "")
    if not m:
        log.info("#%s does not name a milestone in its title - skipping.", release_issue)
        return [], 0
    members = port.list_issues(milestone=int(m.group(1)), state="open")
    started: list[int] = []
    skipped: list[str] = []
    for it in members:
        if it.get("pull_request") is not None:
            continue
        ls = _names(it.get("labels"))
        if "factory:release" in ls:
            continue
        if _is_task_title(it.get("title")):
            continue
        inflight = [x for x in ls if x.startswith("factory:") and x not in (
            "factory:backlog", "factory:intake", "factory:blocked", "factory:in-progress",
            EXPEDITE)]
        if inflight:
            skipped.append(f"#{it['number']} — already `{'`, `'.join(inflight)}`")
            continue
        if "factory:backlog" in ls:
            port.remove_label(it["number"], "factory:backlog")
        if "factory:intake" not in ls:
            port.add_labels(it["number"], ["factory:intake"])
        started.append(it["number"])
    title_rest = re.sub(r"^release\(\d+\):\s*", "", tracker.get("title") or "")
    lines = [f"**Gate G0 approved** — releasing milestone `{title_rest}`.", ""]
    if started:
        lines.append(f"{len(started)} issue(s) enter intake now:\n"
                     + "\n".join(f"- #{x} → `factory:intake`" for x in started))
    else:
        lines.append("_No backlog issues in this milestone — nothing to start._")
    if skipped:
        lines.extend(["", "Already in flight, left where they are:",
                      *[f"- {s}" for s in skipped]])
    lines.extend(["", "Issues added to this milestone from now on enter intake immediately.", "", mark])
    port.create_comment(release_issue, "\n".join(lines) + f"\n\n{AGENT_MARK}")
    log.info("Released %d issue(s) from milestone %s", len(started), m.group(1))
    return [str(x) for x in started], len(started)
