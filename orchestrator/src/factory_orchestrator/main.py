"""Service entry point: wire config, ledger, graph, webhook app; run uvicorn.

LangSmith tracing needs no code: set LANGSMITH_TRACING=true and
LANGSMITH_API_KEY in the environment and langgraph picks them up.
"""

from __future__ import annotations

import logging
import os
import threading
import time

from .ask import answer_question
from .attachments import ConsoleAttachments
from .config import load_config
from .console_secrets import (
    ConsoleSecretStore,
    apply_console_secrets,
    refresh_console_secrets,
)
from .credentials import CompassCredentials
from .github_app import GitHubApp
from .graph import Engine, Processor, build_graph, make_checkpointer, run_link_base, settle_deploys
from .guards import clear_in_progress, report_failure
from .issue_workspaces import DEFAULT_IDLE_DAYS, IssueWorkspaces
from .ledger import Ledger
from .mcp_tools import store_from_env
from .models import CompassModels, default_probe
from .reconcile import sweep_repo
from .repo_cache import RepoCache
from .role_runner import FactorySource, RoleRunner
from .token_refresh import ConsoleTokenSource
from .webhook import create_app

log = logging.getLogger("factory-orchestrator")


def build_service():
    # Uvicorn --factory (devapp.create) never runs main(), so INFO logs from
    # the graph / runner / webhook worker would otherwise stay silent.
    logging.basicConfig(
        level=os.environ.get("LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        force=False,
    )
    # Org secrets (FACTORY_CROSS_REPO_TOKEN) may live in the Compass's store
    # (set through its UI, sealed in its database). Environment variables
    # always win; the store fills what the deployment left unset, and those
    # values are refreshed on the reconciler timer. Claude credentials are not
    # among them: every run fetches its starter's personal token from Compass.
    env = dict(os.environ)
    console_store = None
    from_console: set[str] = set()
    if env.get("CONSOLE_DATABASE_URL") and env.get("CONSOLE_MASTER_KEY"):
        console_store = ConsoleSecretStore(
            env["CONSOLE_DATABASE_URL"], env["CONSOLE_MASTER_KEY"],
            org=env.get("CONSOLE_ORG"))
        env, from_console = apply_console_secrets(env, console_store)
    cfg = load_config(env)
    if cfg.claude_code_oauth_token or cfg.anthropic_api_key:
        log.warning(
            "CLAUDE_CODE_OAUTH_TOKEN / ANTHROPIC_API_KEY are set but no longer used: "
            "every Claude run uses the personal subscription token of the person who "
            "started the work, fetched from Compass per run")
    ledger = Ledger(cfg.database_url)
    # Deployments on the placeholder App id cannot mint their own tokens; the
    # Console that dispatches their runs mints for them. Registration happens
    # per repo as dispatches arrive, so this is inert until one carries the
    # console_url and installation_id to use.
    app = GitHubApp(cfg, console=ConsoleTokenSource(cfg.dispatch_token.reveal()))
    if not app.can_mint():
        log.warning(
            "GITHUB_APP_PRIVATE_KEY is a placeholder — GitHub tokens can only come "
            "from the Console. Long roles will 401 unless /dispatch carries "
            "console_url and installation_id.")
    source = FactorySource(cfg, local_path=os.environ.get("FACTORY_LOCAL_PATH"))
    repo_cache = RepoCache(os.environ.get("REPO_CACHE_DIR"))
    issue_workspaces = IssueWorkspaces(
        repo_cache, os.environ.get("WORKSPACE_DIR"),
        idle_days=float(os.environ.get("WORKSPACE_IDLE_DAYS") or DEFAULT_IDLE_DAYS))
    # The images people attach in the Compass are fetched into each run from
    # the Compass that dispatched the repo, with the same token it re-mints
    # GitHub tokens with. Inert where no Compass has dispatched.
    runner = RoleRunner(cfg, source, repo_cache=repo_cache,
                        issue_workspaces=issue_workspaces,
                        attachments=ConsoleAttachments(cfg.dispatch_token.reveal()),
                        console_origin=app.console.console_origin if app.console else None,
                        # Compass → Tools: the org's MCP servers, read from the same
                        # Compass database as the agent secrets.
                        mcp=store_from_env(env, dispatch_token=cfg.dispatch_token.reveal(),
                                           origin_of=app.console.console_origin if app.console else None))
    # Whose Claude subscription each run uses: asked of Compass per run.
    credentials = CompassCredentials(
        cfg.dispatch_token.reveal(),
        app.console.console_origin if app.console else None,
        lambda: (app.console.any_origin() if app.console else None) or cfg.compass_url or None)
    engine = Engine(cfg, ledger, app, runner, default_probe(cfg),
                    credentials=credentials,
                    transcript_dir=os.environ.get("TRANSCRIPT_DIR"),
                    # Compass → Models: the chains set in the Compass that dispatched the repo.
                    compass_models=CompassModels(cfg.dispatch_token.reveal(),
                                                 app.console.console_origin if app.console else None))
    graph = build_graph(engine, checkpointer=make_checkpointer(cfg.database_url))
    processor = Processor(engine, graph)
    web = create_app(cfg, ledger, processor, concurrency=cfg.worker_concurrency)
    web.state.asker = lambda **kw: answer_question(engine, **kw)
    web.state.environments = runner.environments
    return cfg, ledger, engine, web, (console_store, from_console)


def sweep_targets(engine, ledger) -> list[str]:
    """The repos this pass sweeps: everything the ledger has seen, plus
    `CLAIMED_REPOS`.

    `CLAIMED_REPOS` used to be the whole list, and it is optional and empty in
    every shipped config — so the reconciler swept nothing, silently, in a
    default deployment. That is only a delay for the states a human is going
    to click anyway, but an expedited task at `factory:ready` has no click
    left in front of it (FACTORY.md §4a): a missed delivery there parks it for
    good, and the sweep is the only thing that would have found it.

    A repo the orchestrator has been handed a delivery for is a repo it
    drives, so the ledger already knows the answer. `CLAIMED_REPOS` stays
    honoured, and still earns its keep for a repo whose very first delivery is
    the one that went missing.
    """
    return sorted({*engine.cfg.claimed_repos, *ledger.known_repos()})


INTERRUPTED = ("Interrupted: the orchestrator restarted while this run was in progress. "
               "If this issue is still where the run started, the factory starts the "
               "role again on its own within about 15 minutes.")


def close_interrupted_runs(engine, ledger) -> int:
    """Close the runs a prior process left open, before anything new starts.

    The ledger is always corrected. The note on the issue is best effort: right
    after a restart this engine may hold no GitHub token yet (they can arrive
    with the Console's next event). The re-run of the requeued event clears
    `factory:in-progress` itself when it ends.
    """
    rows = ledger.interrupt_unfinished(INTERRUPTED)
    for row in rows:
        owner, _, repo = (row.get("repo") or "").partition("/")
        log.warning("closed interrupted run %s role=%s repo=%s#%s",
                    row["id"], row.get("role"), row.get("repo"), row.get("issue"))
        if not (owner and repo):
            continue
        try:
            port = engine.port(owner, repo)
            clear_in_progress(port, row["issue"])
            report_failure(port, row["issue"], row.get("role") or "role",
                           f"{run_link_base(engine, owner, repo)}/runs/{row['id']}",
                           reason=INTERRUPTED)
        except Exception:  # noqa: BLE001 - the ledger is already right
            log.warning("could not note the interrupted run on %s#%s",
                        row.get("repo"), row.get("issue"), exc_info=True)
    return len(rows)


def sweep_workspaces(engine) -> int:
    """Delete issue copies whose issue closed without us hearing, or that sat idle."""
    workspaces = getattr(engine.runner, "issue_workspaces", None)
    if workspaces is None:
        return 0

    def is_closed(owner: str, repo: str, number: int) -> bool:
        issue = engine.port(owner, repo).get_issue(number)
        return issue is None or issue.get("state") == "closed"

    try:
        removed = workspaces.sweep(is_closed)
    except Exception:  # noqa: BLE001
        log.exception("issue workspace sweep failed")
        return 0
    if removed:
        log.info("workspace sweep removed %d issue cop%s", removed,
                 "y" if removed == 1 else "ies")
    return removed


def start_reconciler(engine, ledger, console: tuple | None = None,
                     interval_seconds: int = 900) -> threading.Thread:
    def loop() -> None:
        warned_empty = False
        while True:
            if console and console[0] is not None:
                refresh_console_secrets(engine.cfg, console[0], console[1])
            # Re-read every pass: a repo whose first delivery arrives after
            # boot joins the sweep without a restart.
            repos = sweep_targets(engine, ledger)
            if not repos and not warned_empty:
                log.warning(
                    "reconciler has no repos to sweep yet — it starts sweeping each repo "
                    "as its first delivery arrives; set CLAIMED_REPOS to sweep before that")
                warned_empty = True
            for full in repos:
                owner, repo = full.split("/", 1)
                try:
                    sweep_repo(engine.port(owner, repo), ledger,
                               port_for=engine.port)
                except Exception:  # noqa: BLE001
                    log.exception("reconcile sweep failed for %s", full)
                settle_deploys(engine, full)
            sweep_workspaces(engine)
            time.sleep(interval_seconds)

    t = threading.Thread(target=loop, daemon=True, name="reconciler")
    t.start()
    return t


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    cfg, ledger, engine, app, console = build_service()
    # Before the worker starts: a run opened from here on is this process's own.
    close_interrupted_runs(engine, ledger)
    start_reconciler(engine, ledger, console)
    import uvicorn
    uvicorn.run(app, host=os.environ.get("HOST", "0.0.0.0"),
                port=int(os.environ.get("PORT", "8080")))


if __name__ == "__main__":
    main()
