# Factory Orchestrator (LangGraph engine)

The LangGraph orchestration engine for the [Claude Software
Factory](../FACTORY.md) — a long-lived service that drives the same
pipeline the GitHub Actions engine drives, for repos that opt in
(FACTORY.md §2e). GitHub stays the state machine, OpenSpec stays the
content; this service is only the motor: it receives GitHub App webhooks,
routes them with a Python port of the factory router (proven equivalent by
the shared fixtures in `conformance/`), and executes the factory roles as
headless Claude Code sessions in isolated workspaces.

```
GitHub webhook ► verify HMAC + idempotency ledger ► queue (DB-backed)
   ► StateGraph on thread owner/repo#issue:
       route ► claim check ► mark in-progress ► snapshot ► resolve model
             ► run role (fresh clone + claude -p) ► no-op guard ► clear marker
       └ chains as graph edges: planner→architect · G0 fan-out · re-dispatch
```

At a human gate the invocation ends — the parked position is the label on
GitHub, no compute waits, and the next webhook resumes the thread.

## Test locally on your laptop

No Docker, GitHub App, or Postgres needed for the first loop:

```bash
cd orchestrator
make install        # creates ./.venv via scripts/install.sh (pyenv/brew friendly)
make test           # full suite, including the shared routing fixtures
make conformance    # both engines against the fixtures (needs node + js-yaml)
make dev            # http://localhost:8080 — sqlite, auto-reload, dev fallbacks
make smoke          # from another terminal: signed webhook, dedupe, bad-sig checks
```

`make dev` boots with placeholder credentials so the intake path (signature
verification, idempotency ledger, queue, `/runs`, `/healthz`) is fully
exercisable before any real registration. For the full loop on a laptop:

1. Copy `.env.example` → `.env` and fill in a real GitHub App
   (`GITHUB_APP_PRIVATE_KEY_B64` = `base64 -w0 < key.pem`). Claude runs use
   the personal subscription token of whoever started the work, from the
   Compass that dispatches the repo (see *Claude credentials* below). Set `FACTORY_LOCAL_PATH` to your factory checkout to skip the
   factory clone while iterating on role prompts.
2. GitHub cannot reach `localhost`, so bridge webhooks with
   [smee.io](https://smee.io): create a channel, set it as the App's webhook
   URL, and run `npx smee-client --url https://smee.io/<channel> --target
   http://localhost:8080/webhooks/github`.
3. Claim a scratch repo (`.github/factory-orchestrator.json` →
   `"engine": "langgraph"`), file a test issue, and watch
   `curl localhost:8080/runs` plus the labels move on the issue.

`make compose-up` runs the production shape (image + Postgres) when you do
have Docker locally.

### Local deploy — the lighthouse-backend way

`./deploy.sh [environment] [action]` mirrors lighthouse-backend's root
`deploy.sh`: it loads `config.<environment>.env` (committed with safe
placeholders — `config.local.env`, `config.staging.env`,
`config.production.env`; falling back to `.env`, seeded from `.env.example`
if neither exists), then drives docker compose:

```bash
./deploy.sh                      # local + up (default)
./deploy.sh local rebuild        # rebuild image and restart
./deploy.sh local logs           # follow logs
./deploy.sh local health         # curl /healthz (works against `make dev` too)
./deploy.sh local smoke          # signed-webhook smoke test
./deploy.sh production up        # on the server, with config.production.env filled in
./deploy.sh local down
```

Actions: `up|start`, `down|stop`, `restart`, `logs`, `status|ps`, `build`,
`rebuild`, plus orchestrator-specific `health` and `smoke`. Like
lighthouse, edit the environment file on the machine that runs it — real
values in `config.production.env` belong on the server, not in a commit.
This is the by-hand path **on the machine that already has the compose
project**. To build on a laptop and SCP to the VPS (the
lighthouse-backend `scripts/local-deploy.sh` pattern, no Actions minutes),
see [`../docs/LOCAL_DEPLOYMENT.md`](../docs/LOCAL_DEPLOYMENT.md):

```bash
./scripts/local-deploy.sh production --init-secrets   # once
./scripts/local-deploy.sh production
```

The GitHub Actions workflow (`.github/workflows/deploy-orchestrator.yml`) is
the push-to-main path: it moves `v1` on every merge and deploys when
`orchestrator/**` changed. Local-deploy and CI run the same remote compose
script. The running orchestrator refreshes its factory checkout from
`FACTORY_REF` before a role run, so prompt and handbook merges need no
redeploy.

## Deploy

1. **Register a GitHub App** (Settings → Developer settings → GitHub Apps):
   - Webhook URL: `https://<your-host>/webhooks/github`, with a webhook secret.
   - Repository permissions: **Issues, Contents, Pull requests** read/write.
   - Subscribe to events: **Issues, Issue comment, Milestone, Push**.
   - Install it on every repo the orchestrator will drive; note the App ID
     and download the private key.
2. **Configure** — environment variables (see `docker-compose.yml`):

   | Variable | Meaning |
   |---|---|
   | `GITHUB_APP_ID`, `GITHUB_APP_PRIVATE_KEY`, `GITHUB_WEBHOOK_SECRET` | the App identity |
   | `ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN` | **not used.** Every Claude run uses the personal subscription token of the person who started the work, fetched from Compass per run (below). Leave them unset; if set, they are ignored (and only redacted from logs) |
   | `COMPASS_URL` | optional — the Compass this orchestrator serves, for credential lookups before any dispatch has named it (a reconcile restart right after boot, a Shape question with no repository). A dispatch's `console_url` wins |
   | `DATABASE_URL` | `postgresql+psycopg://…` (or `sqlite:///…` for a single-repo install) |
   | `PUBLIC_BASE_URL` | where this service is reachable — failure comments link `<base>/runs/<id>` |
   | `FACTORY_REPO`, `FACTORY_REF` | the factory source for FACTORY.md + role prompts (pin like the Actions stub pins `@v1`) |
   | `CLAIMED_REPOS` | comma-separated `owner/repo` list — the estate. A cross-repo epic's expedite fan-out searches it for the sub-issues that are not in the epic's own repo (FACTORY.md §4a, §7), and the reconciliation sweep covers it on top of every repo the ledger has recorded a delivery for. Leaving it empty no longer means the sweep runs over nothing — a repo joins it as its first delivery arrives — but a repo listed here is swept from the first pass, including the one whose very first delivery went missing |
   | `DISPATCH_TOKEN` | bearer token for the manual `/dispatch` endpoint |
   | `FACTORY_CROSS_REPO_TOKEN` | optional estate-wide PAT, same role as in Actions |
   | `LANGSMITH_TRACING`, `LANGSMITH_API_KEY` | optional — set them and LangGraph traces to LangSmith, unset and nothing changes |
   | `CONSOLE_DATABASE_URL`, `CONSOLE_MASTER_KEY`, `CONSOLE_ORG` | optional — read `FACTORY_CROSS_REPO_TOKEN` from the Compass's store (below) |

### Claude credentials: each person's own subscription

No Claude run uses an organisation-wide token. Before every role run the
orchestrator calls `GET <compass>/api/orchestrator/credential?repo=<owner/name>&issue=<n>`
(and `?ask=<id>` before every `/ask` or `/asks`), with the `DISPATCH_TOKEN`
as bearer, and gets the token of the person who started that work:

- **200** `{env, user}` — `env` goes into that run's `claude -p` process
  only (not the test command, git or gh) and is dropped when the run ends.
  The model probe runs on it too; a model one person's plan reaches is not
  assumed for another's.
- **409** — the owner has no token yet (`missing: token`) or the work has no
  owner (`missing: owner`). The run does not start and no label changes. The
  ledger records a run with outcome `needs-token` and Compass's message; a
  later attempt during the same wait refreshes that row instead of adding
  one. The issue gets one comment, marked `<!-- factory-needs-token -->`,
  naming who it waits for. An ask answers 409 with the same message.
- **Anything else** (no Compass known yet, unreachable, 5xx, 404 from an
  older Compass): the run is recorded as an error starting
  `Could not get a Claude credential from Compass`, with no comment. The
  reconciler retries it like an interrupted run and never counts it as a
  failure. An ask answers 503.

The run resumes when Compass starts it again after the token is saved (its
usual dispatch), or on the reconciler sweep: a `needs-token` row is retried
every 30 minutes while the issue still sits where the run found it. Neither
kind of row counts toward the retry cap or the "changed nothing" guard.

**Deploy order:** deploy the Compass that serves
`/api/orchestrator/credential` (and has the owner's token saved) before this
orchestrator, or every run waits as "unavailable" until it does.

### Org secrets from the Compass

Org secrets entered in the Compass (`software-factory-view`) are written
through to each repo's GitHub Actions secrets *and retained*,
sealed in the Console's `orchestrator_secrets` table. Point the
orchestrator at that store with `CONSOLE_DATABASE_URL` (the Console's
Postgres) and `CONSOLE_MASTER_KEY` (the same key the Console seals with;
`CONSOLE_ORG` only when the Console hosts more than one org), and:

- only `FACTORY_CROSS_REPO_TOKEN` is read from it. The org's
  `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` rows are not read or used
  (runs use personal tokens, above);
- values the deployment did not set by env come from the store;
- env vars always win when both are set;
- rotations in the Console reach role runs on the next refresh cycle
  (reconciler timer, ~15 min; restart to force) — no redeploy;
- a temporarily unreachable Console store never interrupts running work.

The Console's API stays write-only for these values (metadata out, never
secrets); the orchestrator is the only reader, via the shared master key.

3. **Run**: `docker compose up` (orchestrator + Postgres), or
   `./scripts/install.sh && .venv/bin/factory-orchestrator` against your
   own database.
   `GET /healthz` is the health endpoint.

### Deploy to a VPS (Hostinger) — same path as Compass

This is **not** Hostinger shared hosting or the Docker Manager UI. It is the
same Hostinger **VPS** as Compass: GitHub Actions builds the image,
SCP + `docker load`, `docker compose up` in `~/factory-orchestrator`. Traefik
on `lighthouse-network` terminates TLS at `Host(ORCHESTRATOR_HOST)`.

`.github/workflows/deploy-orchestrator.yml` runs on pushes to `main` that
touch `orchestrator/**`, or from **Actions → Deploy Factory Orchestrator →
Run workflow**.

One-time setup:

1. DNS: A record for the orchestrator hostname (e.g. `factory.genaipeople.com`)
   to `187.127.165.119` — the same VPS as `sf.genaipeople.com`.
2. Create the `production` GitHub Environment on this repo:
   - **Secrets** (same SSH trio as Console): `DEPLOY_HOST`, `DEPLOY_USER`,
     `DEPLOY_KEY`, `FACTORY_GH_APP_ID`, `FACTORY_GH_APP_PRIVATE_KEY_B64`
     (`base64 -i app.pem`), `FACTORY_GH_WEBHOOK_SECRET` (GitHub forbids
     names starting `GITHUB_`), `DISPATCH_TOKEN`. No Anthropic credential: runs use
     personal tokens from Compass.
   - **Variables**: `PUBLIC_BASE_URL` (required, e.g.
     `https://factory.genaipeople.com`), optional `CLAIMED_REPOS`,
     `FACTORY_REPO`, `FACTORY_REF` (default this repo `@v1`).
3. On Compass's `production` environment set
   `ORCHESTRATOR_DISPATCH_TOKEN` to the same value as `DISPATCH_TOKEN`, and
   optionally `ORCHESTRATOR_URL=http://factory-orchestrator:8080`. Redeploy
   the Console so api/worker join `lighthouse-network`.
4. Push to `main` (or *Run workflow*), **or** from a laptop:
   `cd orchestrator && ./scripts/local-deploy.sh production`
   ([`docs/LOCAL_DEPLOYMENT.md`](../docs/LOCAL_DEPLOYMENT.md)). Confirm
   `curl https://<ORCHESTRATOR_HOST>/healthz`. GitHub App **webhooks stay on
   the Console** (`{PUBLIC_ORIGIN}/webhooks/github`); the Console worker
   forwards them to `POST /events`.

Sqlite lives on the named volume `factory-orchestrator-data` and survives
redeploys. Full list: [`infra/cloud.env.example`](infra/cloud.env.example).
Do not point Hostinger Docker Manager at `docker-compose.yml`.

## Claim a repo (migration runbook)

1. Install the GitHub App on the repo.
2. Open a PR adding `.github/factory-orchestrator.json` (template:
   `../templates/factory-orchestrator.json`) with `"engine": "langgraph"`;
   review and merge it to the default branch.
3. **Verify the stand-down**: trigger any factory event (comment on an
   issue) and check the Actions run for the caller stub — its route job
   must exit with *"Engine stand-down: … names \"langgraph\""* and do
   nothing. Leave the stub in place; it is your rollback path.
4. **Canary**: file a small test issue and watch it under the orchestrator
   (`GET /runs?repo=owner/repo`, plus the ordinary labels and comments on
   the issue — they are byte-identical to the Actions engine's traces).
   Drive it through one gate before trusting the repo to the engine.
5. Add the repo to `CLAIMED_REPOS` if it holds sub-issues of an epic that
   lives in another repo, so an expedited epic's fan-out can find them
   (FACTORY.md §4a). The reconciliation sweep no longer needs it: a repo
   enters the sweep list as its first delivery reaches the ledger. Listing it
   here brings that forward to the first pass.

**Rollback** is the same PR in reverse: set `"engine": "github-actions"`
(or delete the file) and merge. Actions resumes routing from the repo's
current labels on the next event. No state migrates in either direction —
GitHub carries all of it.

## Operating notes

- **Runs**: `GET /runs?repo=…&issue=…&active=true` lists runs;
  `GET /runs/<id>` one run; `GET /runs/<id>/transcript` the secret-redacted
  agent transcript. Failure comments on issues link here.
- **Manual dispatch** (the "Run workflow" equivalent):
  `POST /dispatch {"owner","repo","role","issue"}` with
  `Authorization: Bearer $DISPATCH_TOKEN`.
- **Workspaces**: one bare master per repo in `REPO_CACHE_DIR`, refreshed
  by an incremental fetch before each run. A repo with
  `runners.workspace: "issue"` in its `.github/factory-orchestrator.json`
  keeps one copy per issue in `WORKSPACE_DIR/<owner>/<repo>/<number>/`
  (`meta.json` beside it names the epic), reset to GitHub at the start of
  every run. Copies go when their issue closes, or on the sweep once closed
  or idle for `WORKSPACE_IDLE_DAYS` (default 7). Deleting a copy by hand is
  always safe — it is only a cache. The repo's staging environment lives
  at `WORKSPACE_DIR/<owner>/<repo>/staging/` and is never swept. Each
  environment runs one session at a time and keeps `notes.jsonl` beside
  its copy. `GET /environments` lists every environment with the run
  holding it, the runs queued for it, and its latest notes, plus the
  sessions in use. See the wiki's *Repo Workspaces* sheet.
- **Factory CI**: a repo with `"ci": "factory"` in its
  `.github/factory-orchestrator.json` gets a `factory/tests` commit status
  on the task PR's head after every QA run: green at
  `factory:ready-to-ship`, red back at `factory:ready`, none otherwise.
  It replaces GitHub Actions as the PR's CI (FACTORY.md §6c). The App needs
  the *Commit statuses: Read and write* permission; without it the status
  is logged as refused and the run is unaffected.
- **Usage**: runs ask Claude for `--output-format stream-json`. The log
  still shows text; each run stores the tokens and estimated cost Claude
  reported under `guards.usage`. `GET /usage` sums the last five hours and
  says whether a Claude usage limit is in force, when it resets, and which
  issues wait for it. The Console's header badge reads it. A subscription's
  remaining allowance has no documented headless source, so the percentage
  appears only if a run ever reports one.
- **Questions**: `POST /ask` (operator token) answers a person's question
  about a thread with the Claude CLI, using the stored agent credential. The
  session is read-only: it reads a throwaway checkout and runs `git log`,
  `show`, `diff` and `blame`, with no GitHub token, no writes and no network
  tools. It shares the `MAX_PARALLEL` slots with role runs, which leave the
  last one free for questions (when there is more than one), and is entered in
  the run ledger as a finished `ask` run so `GET /usage` counts it. The
  Console's thread view calls it. The body takes `owner`, `repo`, `question`,
  `context`, and optionally `branch`, `instructions`, `mode` (`ask`, the
  default, `shape` — the Compass's Shape page, with wider budgets: a 12 000
  character question, 60 000 of context, 24 turns, 480 seconds — or
  `investigate`, Compass → Investigate, with 60 turns and 1 200 seconds; send
  that one through `POST /asks`. A session that uses every turn without
  answering is resumed once with three turns and told to answer from what it
  found) and `images`
  (at most 6 of `{name, mime, data_b64}`, PNG/JPEG/GIF/WebP, 5 MB each,
  written beside the checkout and named in the prompt for the Read tool) and
  `repos` (at most 8 of `{owner, repo, branch}`: the project's other
  repositories, checked out beside the primary one on `branch` when it
  exists else on their default branch, each with its own installation token
  that is removed with the remote before the session starts, and granted to
  the tools with `--add-dir`; one that cannot be reached is named in the
  prompt as unavailable rather than failing the question). A conversation
  may keep its workspace between messages with `conversation` (a key matching
  `[A-Za-z0-9_-]{1,64}`): the home lives under `<workspace root>/ask/<key>`,
  and each message brings every copy level with GitHub — a fetch from the
  mirror, detach on the wanted branch, hard reset, clean — instead of cloning
  again, so a second message costs the fetch alone. With `session` (the
  Claude session id the previous answer returned) the CLI resumes that
  session and is sent only the new question and its attachments; the
  response says `"resumed": true`, and a resume that fails falls back to a
  fresh prompt with the `context` sent (`"resumed": false`). Every response
  carries `"session"`. Two messages on one conversation serialise; idle
  conversation homes are deleted after 24 hours.
- **Questions in the background**: `POST /asks` (operator token) takes the
  same body as `POST /ask` plus an `id` the caller picks (matching
  `[A-Za-z0-9_-]{1,64}`), runs the checks `/ask` runs, and returns `202
  {"id", "status": "running"}` at once; the answer is written in the
  background. `GET /asks/<id>` returns the status (`running`, `done` or
  `failed`), `queued` while running (true until its session starts), and,
  once finished, the fields `/ask` would have returned, or
  `error` with the `error_status` `/ask` would have sent. Sending an id
  again starts nothing and returns that ask as it stands (200), so a
  repeated submit never runs Claude twice. The request is not stored (it
  carries the Claude credential and the tools' secrets): an ask running when
  the process stops is failed on the next start with "The orchestrator
  restarted while answering", never re-run. Finished asks are kept seven
  days. Prefer this to `/ask`, which holds the request open until the answer
  is written; an HTTP client can give up first (Node's fetch waits 300 s for
  headers by default).
- **Writing scores**: every run's new agent comments are scored against
  FACTORY.md §1a with `scripts/comment-lint.js` from the factory checkout,
  and stored under `guards.writing` on the run (`GET /runs/<id>`). Report
  only; nothing is blocked.
- **Event worker**: deliveries for different issues are processed side by
  side (`WORKER_CONCURRENCY`, default 8); one issue's deliveries run in the
  order they arrived. Role runs are capped separately by `MAX_PARALLEL`, less
  the one session kept for people's questions.
- **Missed events**: the reconciliation sweep (startup + every 15 min)
  re-queues approved gates whose follow-up role never ran and approved
  releases never fanned out. It also restarts idle issues (FACTORY.md §4a):
  a role cut off by a restart (after 10 min) or a usage limit (after its
  reset), a role that failed (twice at most; a fast-track run only while it
  has no PR), and an expedited task left at a
  state the auto-advance map moves. A restart is a `workflow_dispatch` with
  `expect_state`, so it stands down if the issue moved on in the meantime.
  Everything it queues flows through the same idempotent router, so a
  double-detection is harmless.
- **Conformance**: `pytest tests/` runs the shared routing fixtures; a
  routing change is a change to `conformance/fixtures/` plus both engines,
  gated by `.github/workflows/conformance.yml`.

## Security posture

Identical to the Actions engine where it matters: gate G3 stays human-only
(agents run with the factory's protected-branch hook and cannot merge PRs),
approver lists are enforced router-side, the App token is scoped to claimed
repos and minted per run, and credentials reach roles only through the
environment — never prompts, ledgers, or transcripts (which are redacted).
