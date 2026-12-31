# The Software Factory

This is the **canonical conventions document** for an agent-driven delivery
pipeline: release → requirement issue → spec → tasks → design → code → review →
test → deploy → verification, with agents doing the work and humans holding the
gates.

How many gates is a per-epic decision (§4a); which of them can *never* be
delegated is not. Two are structural: **GS**, releasing an epic to staging, and
**G3**, promoting it to production. Everything before them is reviewable work
the factory may be trusted to carry; those two are the moments something leaves
the factory's own branches, and a human opens both.

It is repo-agnostic. Everything a role needs to know about a *particular*
codebase lives in that repo's `.factory/profile.json` (§2c) — never in these
prompts. An estate of N repositories runs N profiles and one copy of this
document.

**How it reaches your repos:** this file, the thirteen role prompts, and the
protected-branch hook ship as the `factory` Claude Code plugin; the pipeline
ships as reusable GitHub Actions workflows. A consuming repo holds ten files,
none of them logic. See §10.

---

## 1. Two foundations, one rule

- **GitHub is the state machine.** Milestones are releases, issues and
  sub-issues are the work, labels encode *where* every piece of it is. Labels
  trigger agents.
- **OpenSpec is the content.** *What* is being built — proposal, WHEN/THEN
  requirement scenarios, technical design, task checklist — lives in
  `openspec/changes/<epic-issue-number>-<slug>/` in each affected repo.

**The rule: issues carry state plus a link to the change folder — never spec
content. Agents read requirements from the change folder, never from the issue
body.** This prevents the two-sources-of-truth drift.

One input is allowed to look like spec content: a requirement shaped in the
Compass carries an **OpenSpec draft** (`## OpenSpec draft`, one fold per
file). It is the person's raw requirement, not a second source of truth: the
Intake Analyst starts the change folder from it, and from the spec PR on,
every role reads the change folder only.

## 1a. Writing for people

Every comment and issue body you write is read by a person who has not read
this handbook. Write for **a product owner who has never seen the code,
reading on a phone**. They know the product's words — the lead, the call,
the calendar, the CRM — and none of the code's. This section applies to
every role and overrides any longer wording in a role's instructions. The
style is a light form of ASD-STE100 (Simplified Technical English).

**Shape of every comment:**

```
**<What happened, in 15 words or fewer>**
**You need to:** <one action, with the exact word to comment or label to apply>
                 — or "Nothing. The factory continues."
- <at most 5 bullets: only facts that change what the reader does or decides>
Next: <the role or person that acts next>
Links: <the files and PRs that hold the detail>
<details><summary>Factory details</summary>
<optional: notes for audit or for other roles — labels, schema, branch mechanics>
</details>
```

**Length** (the visible part, without `Factory details`): a run-started
notice is one line. Everything else is **six sentences or fewer** — a
bullet is a sentence; the headline, the `You need to:`, `Next:`, `Links:`
and `Questions for you:` lines do not count. Sentences average 20 words or
fewer, and the whole reads at school grade 8 or lower (the comment lint
measures it and reports it on the run). Short is what plain writing
produces; it is not a target to pack for. A comment that needs more than
six sentences to be clear is a comment with too much in it: move the rest
to the PR, the linked file or `Factory details`.

**Rules:**

1. One sentence, one idea. An instruction has 20 words or fewer; a
   description has 25 or fewer. A sentence with a dash, a bracket or an
   aside in the middle is two sentences: split it.
2. Use the active voice. Use the command form for what the reader must do.
3. A paragraph has 4 sentences or fewer, about one topic. Use a list for 3 or
   more items.
4. Use one word for one thing: always "task", "epic", "test case", "bug".
5. Name a gate by what it does, then its code: "design approval (G2)".
   Release approval (G0), spec approval (G1), design approval (G2), release
   to staging (GS), production release (G3).
6. Write a label or a config key only when the reader must type it or apply
   it. Everything else about the factory's mechanics goes in
   `Factory details`, or nowhere.
7. Do not describe what you did not do, how you decided, or why the factory
   works the way it does. Say what is true now and what happens next.
8. Do not copy content that a linked file holds. Link it, and give the one
   fact from it that the reader needs now.
9. Show relations as a table or a Mermaid diagram, not as prose. A diagram
   has 15 boxes or fewer.
10. Put engineering detail where an engineer reads it: a line comment on the
    PR, the PR description, or the linked file. The issue comment says what
    the reader must do. `Factory details` has 100 words or fewer; it is for
    audit (labels, rounds, branch mechanics), not for the analysis.
11. Name a task, a bug or an epic by its title, never by a number. In the
    visible part of a comment and in every diagram write "the aggregation
    task", "the leads panel", "the sheets status epic" — not `#62`,
    `beacon-api#62`, `T1` or "task 3". Issue and PR numbers go on the
    `Links:` line, or in `Factory details`, where a link needs them. A
    diagram box carries the title, and the repo name in words on the same
    line when the epic spans repos (`[aggregation · beacon-api]`); it never
    carries a `<br/>` second line of numbers. A test case keeps its `ST-<n>`
    identifier, because testers type it in verdicts.
12. Images attached to an issue in the Compass (from Add work or Shape) are
    for you too. The orchestrator fetches them into every run under
    `attachments/` beside the checkout and lists them in your prompt; view
    each with the Read tool before you start. The links in the issue body
    are for people — they need a Compass sign-in — so never say an image
    could not be opened when your prompt names its file.
13. A comment that applies `factory:blocked` ends its visible part with
    `**Questions for you:**` and a numbered list — one question per line,
    each one a person can answer in a single reply, with the choices named
    when there are choices ("Keep the manual loader as the fallback, or
    retire it?"). A rework cap is a question too ("Allow one more round on
    this task?"). The hand-off notice repeats the list, so the questions are
    the last thing on the thread; the Compass shows them beside the reply
    box. A block with no question is a block the person cannot clear.
    The reverse holds too: a question is a block. When a Dispatcher run on an
    epic at `factory:design-approved` ends with such a list and did not apply
    `factory:blocked`, the orchestrator applies it, because only a blocked
    issue's reply restarts anything.
14. Every sentence names who or what does the thing, by its plain name: the
    lead, the calendar, the CRM, the code that sends the message. Never a
    stand-in for a thing — "the reading", "the run", "a move", "the guard" —
    unless the sentence before has said what it is. If you cannot name the
    actor, you have not understood the sentence yet.
15. One name for one thing, every time. The plain name the product uses,
    never a synonym for variety, and never a word you coined for the
    comment. When the repo profile carries a `plain_names` list, those are
    the names.
16. Say the fix; do not point at it. "The fix: treat a report that carries
    the same time as a move we already handled as that move." Where the
    detail lives (the PR, the line comment) goes on the `Links:` line.
17. Write a clock time in UTC and say so: "04:44 UTC", "01:47–01:51 UTC",
    or "2026-11-06 04:44 UTC". Never a bare "04:44". The Compass shows a time
    that names UTC in each reader's own time zone; a bare one it cannot.

**Before you post, rewrite.** Draft the comment, then read the visible part
as the product owner would and rewrite it: replace each stand-in noun with
who does what; split every sentence that carries two ideas; swap any word
the product does not use for the one it does; state the fix if the comment
only points at it. Post the rewrite, not the draft.

**Example.** Not:

> When a second system tells of the booking a move created — Beacon's
> calendar and then the CRM, minutes apart — the reading calls it a first
> booking. The booked-only conversation then messages the lead their new
> time. The repair is in the line comment: a run whose mark names that very
> time is a move already told, not a new booking.

Write:

> - A lead moves their call. Beacon's calendar reports the new time first.
>   The CRM reports it a few minutes later.
> - The code treats the second report as a brand-new booking.
> - So the lead gets two messages: "your call moved" and "your call is
>   booked".
>
> The fix: when the second report carries the same time as a move we already
> handled, treat it as that move. Details are on the pull request.

**Example.** Not: "The plan is black-box: derived from `proposal.md`,
`specs/` and `tasks.md` only. I did not read `design.md` (it does not exist
yet) or the code, so these cases stay valid whatever the implementation
does." Write nothing — the reader does not need it to act.

## 2. Pipeline stages and agents

| # | Stage | Agent (role prompt) | Produces |
|---|---|---|---|
| 0 | Release | `/factory:scrum` | A release plan for one milestone — scope, sequencing, risks — and the gate-G0 hand-off that lets its issues start (§2d) |
| 1 | Intake | `/factory:intake` | `proposal.md` + `specs/` via `/opsx:explore` + `/opsx:propose`, opened as a PR |
| 2 | Plan | `/factory:planner` | `tasks.md` (≤ ~10 tasks, one PR each) mirrored into GitHub sub-issues; opens the shared design PR |
| 2a | Test plan | `/factory:testplanner` | `system-tests/test-plan.md` + `test-data.md` — the cases a human runs against the assembled epic — mirrored into `test(<epic>)` sub-issues. Only where system tests are enabled (§4b); chained between the Planner and the Architect |
| 3 | Design | `/factory:architect` | `design.md` per affected repo (same branch/PR as `tasks.md` in the epic's repo); shared contract snippet identical across repos |
| 4 | Implement | `/factory:implementer` | Branch + commits + draft PR per task via `/opsx:apply` |
| 5 | Review | `/factory:reviewer` | Line-level review; approve or request changes |
| 6 | Test | `/factory:qa` | Scenario→test mapping, full suites green, test report on PR |
| 7 | Deploy | `/factory:release` | Dependency-ordered merges onto the **epic branch** (§6b), leaving the epic at `factory:epic-ready`; then, once a human opens gate GS, the integration PR onto the **integration branch** — or straight onto integration when the epic has no epic branch — staging verification, and the promotion PRs a human merges at gate G3 (§6a) |
| 8 | Verify | `/factory:ops` | Health/smoke checks, soak, `/opsx:archive`, issue closure |

Stage 0 is optional and off by default: with release gating disabled a filed
issue goes straight to Intake, which is how the factory behaved before §2d
existed.

Beside these stages runs one **fast lane**: `/factory:fasttrack` takes an issue
labelled `factory:fast-track` and produces a branch, a test and a
ready-for-review PR in a single run — no proposal, no `tasks.md`, no `design.md`
and no gate but G3. Once that PR is green the orchestrator merges it onto the
integration branch itself. It is the whole pipeline for changes too small to be worth
the ceremony (§5). It skips the ceremony, not the staging step: its PR is based
on the integration branch (§6a) — the fast lane has no epic and so no epic
branch (§6b).

Cutting across the stages is one **switch**: `factory:expedite` (§4a) leaves
every stage above exactly as it is and removes the waiting between them, so a
trusted epic runs from approved spec to assembled epic without a human touch.
It is the opposite trade from the fast lane — all of the ceremony, none of the
pauses — and it too stops at the gates that put code on staging and in
production.

One more role sits outside the pipeline entirely: `/factory:profiler` writes and
maintains `.factory/profile.json` (§2c), the file the stage roles above depend
on. It is setup and upkeep, not delivery — it never touches an epic.

Role prompts are supplied by the `factory` plugin, so every repo runs the
**same thirteen prompts** — there is no per-repo copy to drift. Stack-specific
knowledge lives in each repo's `.factory/profile.json` (§2c), which the
implementer, reviewer, qa, release and ops roles load at the start of every
run. In a multi-repo estate, nominate one **coordination repo** (the one that
owns the contract others consume) and file multi-repo epics there.

## 2a. Automation: the factory-pipeline workflow

`.github/workflows/factory-pipeline.yml` — a ~15-line caller stub in each repo
that invokes this repo's reusable workflow (§10) — wires the stages to GitHub
events, so **filing a plain issue is all a requester does**:

| Trigger | What runs |
|---|---|
| Any issue opened (human-authored, not `task(...)`, no factory state yet) | Auto-applies `factory:intake`, then runs the **Intake Analyst** — unless release gating is on (§2d), in which case the issue is parked in `factory:backlog` |
| A milestone is created, or an issue is added to one (release gating on) | A `release(<milestone>)` **tracker issue** is opened if the milestone has none |
| `factory:fast-track` applied (or an issue filed with it) | **Fast-Track** — implements the change, runs the repo's tests, and opens a PR onto the integration branch, which the orchestrator merges once it is green. No intake, spec, design or gates before G3 |
| An issue filed with `factory:profile`, or that label applied | **Profiler** — drafts or corrects `.factory/profile.json` from the code in your own runner and opens a PR (§2c) |
| A push to the default branch touching a manifest, lockfile, CI workflow or tool config | **Profiler** — re-verifies the profile against the new commit, opening a PR only where it disagrees (§2c) |
| Owner/collaborator comments exactly `Plan release` on a release tracker | **Scrum Master** — reads the whole milestone and posts the release plan |
| `factory:release-approved` on a tracker (gate G0) | Every `factory:backlog` issue in that milestone is moved to `factory:intake` and its **Intake Analyst** runs, all in the same run |
| Human applies `factory:spec-approved` (gate G1) | **Planner**, then — where system tests are on (§4b) — the **Test Planner**, then the **Architect**, all chained in the same run |
| Human applies `factory:design-approved` (gate G2) | **Dispatcher** — marks unblocked tasks `factory:ready` |
| `factory:expedite` applied to an epic (§4a) | Authorised against the `expedite` approvers, then the **auto-advance map** acts on whatever state the epic is already in: G1/G2 approve themselves, ready tasks start their implementers, and every later stage chains with no human start — up to gate GS, which it never opens |
| `factory:expedite` removed | Nothing runs. Auto-advance stops; the normal human controls resume from the current state, said once on the issue |
| A role finishes on an expedited issue | The engine starts the next role in the map (§4a) on the issue whose state that run just changed — the Actions engine by re-dispatching itself over `FACTORY_CROSS_REPO_TOKEN`, the orchestrator inside its own graph run |
| Owner/collaborator comments exactly `Approved` on an epic in `factory:epic-ready` (gate GS) | **Release Manager** phase 2 — the assembled epic is carried to the integration branch and verified there. Authorised against the `staging` approvers, falling back to `release` (§4) |
| `factory:in-staging` applied by the Release Manager | Nothing runs — the `release` approvers are assigned and @-mentioned to merge the promotion PRs. Gate G3 is a merge click, not a role (§6a) |
| Owner/collaborator comments exactly `Approved` on an issue in `factory:spec-ready` or `factory:design-ready` | The gate's document PR(s) in this repo are squash-merged, the label flips to the approved state, and the next stage (Planner→Architect, or Dispatcher) runs in the same workflow run. Strict match — "Approved, but..." is just a comment. G3 is deliberately not comment-approvable |
| The same comment on a release tracker in `factory:release-ready` | Gate G0 — the label flips to `factory:release-approved` and the milestone's issues are released (there is no document PR to merge) |
| Owner/collaborator comments exactly `Approved` on a task sub-issue in `factory:ready` | That task's **Implementer** starts. Not a gate — implementation had no trigger of its own; authorised against the `implementation` approver list. Declined while the task already carries `factory:in-progress`: the label stays `factory:ready` for the whole run, so a second `Approved` would put a second implementer on the same task and branch. The pipeline replies saying so and starts nothing |
| Any collaborator comments exactly `Review Done` on a task sub-issue in `factory:in-review` | The label flips straight to `factory:in-test`, skipping the Reviewer — for a human who reviewed the draft PR themselves. Like starting the Reviewer, there is no approver list for this stage. Declined while the task carries `factory:in-progress` (the Reviewer may be mid-run); no changes-requested equivalent — review the draft PR on GitHub if it needs work |
| A task sub-issue closes (its PR merged) while its epic is `factory:design-approved` | **Dispatcher** re-runs on the epic, releasing any task the merge just unblocked. Without this, tasks freed by a later merge sit with no `factory:*` label at all |
| A Release Manager run lands a task on the epic branch (or on integration) | **Dispatcher** re-runs on the epic in the same run, releasing whatever that landing unblocked — code tasks and system test cases alike (§4b). A merge onto the epic branch closes no issue, so the row above cannot see it |
| Owner/collaborator comments exactly `Plan tests` on an epic (§4b) | **Test Planner** — writes the system test plan for an epic that has none, whatever stage it has reached. This is how an epic already in flight adopts system tests |
| A `testers` approver comments exactly `Test Passed` on a `factory:manual-test` case | The case closes at `factory:test-passed`, and the **Dispatcher** re-runs on the epic — the last pass is what completes it (§4b) |
| Any collaborator comments exactly `Test Failed` on a `factory:manual-test` case | A `task(<epic>): fix ST-<n>` sub-issue is filed at `factory:ready` with the failure quoted, and the case moves to `factory:test-failed` until that fix lands (§4b) |
| `Test Failed` on a case a simulated run failed (`factory:test-failed`, no fix yet), or `Test Failed, expedite` on either kind of case (§4b, Simulated cases) | The same fix is filed. With `, expedite` from an `expedite` approver, that one fix carries `factory:expedite` and its implementer starts in the same run; from anyone else the fix is ordinary and the reply says why |
| A `staging` approver comments exactly `Simulate tests` on an epic, in a repo with a `simulate` block (§4b, Simulated cases) | **Test Planner** — sorts the epic's cases into simulated and manual, keeping their numbers, and opens the simulated-tests task and any simulator gap tasks |
| The repo's simulated run finishes on an integration-branch commit that carries an epic at `factory:in-staging` (§4b, Simulated cases) | Each of that epic's simulated cases is labelled `factory:test-passed` or `factory:test-failed` from the run's report, and the epic gets one summary. No fix is filed and no role runs |
| A collaborator comments `Bug` on an epic (or one of its tasks or cases), with the report underneath (§4c) | A `bug(<epic>)` sub-issue is opened at `factory:bug-open` and a `task(<epic>): fix bug #<n>` filed at `factory:ready`. The one control that reads past its first line |
| An issue filed with `factory:bug`, or that label applied (§4c) | The same, on the issue itself: it is retitled `bug(<epic>): ...` against the epic its body names, and the fix task is filed |
| A Release Manager run lands a bug's fix task on the epic branch | **Dispatcher** — the bug moves to `factory:bug-retest` and its testers are asked to confirm the repair (§4c) |
| A `testers` approver comments exactly `Test Passed` on a `factory:bug-retest` bug | The bug closes at `factory:bug-verified`, and the **Dispatcher** re-runs on the epic — the last verification is what completes it (§4c) |
| Any collaborator comments exactly `Test Failed` on a `factory:bug-retest` bug | Another fix task is filed and the bug returns to `factory:bug-open` (§4c) |
| Human replies on a `factory:blocked` issue | `factory:blocked` is cleared and the blocked stage re-runs, re-reading the whole thread (agent comments carry an `<!-- factory-agent -->` marker so they never self-trigger). Stages that resume: intake, release planning, planner, architect, dispatcher, implementer (`factory:ready`, where the block is the rework cap and the reply allows one more round; authorised against the `implementation` approvers), reviewer (`factory:in-review`), QA (`factory:in-test`) and the Release Manager (`factory:epic-ready`, where gate GS is approved but the integration merge stopped; authorised against the `staging` approvers). Elsewhere the reply says nothing restarted |
| Actions → "Factory pipeline" → *Run workflow* | Any role on any issue/PR number (the manual/retry path; used for reviewer/qa/release/ops until those are event-wired) |

Every one of those runs ends by saying, on the issue, what is expected of the
next actor: which state the role left the issue in, who moves it from there,
and the exact control they use — a comment to type, a PR to merge, a Console
button, or a role to start. The wording is `handbook/next-step.json`, one
entry per `factory:*` state, rendered by both engines
(`scripts/say_next_step.py` for Actions, `factory_orchestrator.next_step` for
the orchestrator) so they cannot drift. It is said once per state: a task the
Reviewer sends back to `factory:ready` is announced again, a re-run that ends
where it started is not. This matters most for the states with no trigger of
their own — `factory:in-review`, `factory:in-test`, `factory:ready-to-ship`
are the pipeline waiting for a human to start the next role, and until the
notice existed nothing on the issue said so.

While any of those runs is actually executing a role, its issue carries
`factory:in-progress` — the pipeline applies it when the agent job starts and
removes it when the job ends, whatever the outcome. A role takes minutes, and
without the marker an issue being worked on right now looks exactly like one
nothing has started on; the only way to tell them apart was to open the Actions
tab. It is a marker, not a state: it sits alongside whatever `factory:*` state
the issue is in, no routing decision reads it as one, and no role should ever
add or remove it. One decision does consult it — the implementation start
above, because `factory:ready` stays on a task for the whole implementer run
and is therefore the one trigger a live run can be confused with. If a runner
dies hard enough that the cleanup step never runs, remove the label by hand:
until then the issue merely looks busy, except that an `Approved` on a ready
task will be declined.

### Events the factory itself raises

Some of that work reaches the factory wearing the factory's own name. A role
that hits a defect too big to fix inside its own issue files the fix as a
separate `factory:fast-track` issue; release trackers are opened by the
pipeline. Those are human-initiated requests — a person asked for them, an
agent typed them — so the triggering actor is the factory's GitHub App rather
than a person.

**An issue a role files names the issue it came from.** Its body carries a
line `Filed from <owner>/<repo>#<n>`, where `<n>` is the issue the role was
running on. Every run uses the Claude subscription of the person who started
the work (§2e). An issue the App opens has no person behind it, so without
that line it waits for an owner and never runs. Compass follows `Filed from`
to the issue it names, and on to that issue's owner. Use `Filed from`, not
`Part of`: `Part of` makes the issue a sub-issue of an epic, which the router
acts on (a bug holds the staging gate), and a fast-track found on a task is
not part of that epic. The orchestrator adds the line after the run when the
role forgot, but only to an issue in the run's own repo whose body mentions
the run's issue (orchestrator `filed_from.py`).

`claude-code-action` refuses to run for a non-human actor unless that bot is
listed in its `allowed_bots` input, so the reusable workflow passes one:
**`allowed_bots`, defaulting to `claude`** — the factory's own App and nothing
else. Override it in the caller stub only if your factory runs under a
differently-named App. `*` allows every bot; on a public repo that hands any
App able to label an issue a prompt-controlled agent run, so do not.

Authorship is not what keeps the pipeline safe, and the router never relied on
it: a bot-authored issue still does not enter intake when it is opened, agent
comments carry `<!-- factory-agent -->` so they cannot self-trigger, and a gate
flip is checked against `.github/factory-approvers.json` no matter who sends
it. What the actor check added on top of that was a run that died at
`Workflow initiated by non-human actor` — the request stranded on a red run,
with nothing on the issue to say why.

Prerequisites (per repo):
- **Secret** `ANTHROPIC_API_KEY` (or `CLAUDE_CODE_OAUTH_TOKEN` from
  `claude setup-token` for Claude subscription billing) in Settings → Secrets
  and variables → Actions. The workflow fails with a clear message if missing.
  This is for the Actions engine only. The orchestrator (§2e) uses no such
  secret: each run uses its owner's personal token from Compass.
- **Secret** `FACTORY_CROSS_REPO_TOKEN` (recommended; required for multi-repo
  epics run from Actions): a fine-grained PAT covering every repo in the
  estate, with read/write on **Issues, Contents and Pull requests**
  (github.com/settings/personal-access-tokens). With it, the Planner can
  create sub-issues in sibling repos, the Architect can push design.md there,
  and agent label flips emit real events so cross-repo stages chain
  automatically. Without it, agents fall back to the single-repo workflow
  token and will apply `factory:blocked` when an epic needs cross-repo access.
- The workflow must exist on the **default branch** before GitHub will fire it.

### Model routing (which Claude model runs each stage)

`.github/factory-models.json` in the consuming repo maps each role to a
**preference chain** — a list of models in order. Before launching an agent,
the workflow probes each model with a one-token ping and uses the first one
the repo's credential can actually access, so a plan/tier gap degrades
gracefully instead of failing the run. Missing roles fall back to
`claude-sonnet-5` → `claude-opus-5` → `claude-haiku-4-5-20251001`; `ask` (the
Compass's Ask panel and Shape) is a role too and may be given its own chain.
Current profile:

| Stages | Preference chain | Why |
|---|---|---|
| scrum, intake, planner, architect, reviewer | `claude-fable-5` → `claude-opus-5` → `claude-sonnet-5` | Errors here compound downstream: a wrong release scope, spec, plan or design — or a missed review defect — costs far more than the model delta |
| implementer, qa, release | `claude-opus-5` → `claude-sonnet-5` | Strong coding/testing quality on the volume stages, guardrailed by the merged design.md and spec scenarios |
| dispatch, ops | `claude-haiku-4-5-20251001` → `claude-sonnet-5` | Mechanical label routing and health-check verification |
| profiler | `claude-opus-5` → `claude-sonnet-5` | Reads a whole unfamiliar codebase and writes what every other role then treats as true |

**Compass → Models** sets the same chains from the Compass, for the whole org
and per project, and wins phase by phase over this file (project → org → the
repo's file → the default above). The orchestrator reads them from the
dispatching Compass (`GET /api/orchestrator/models?repo=`, cached a minute)
before each run; Shape, Investigate and thread questions send theirs with the
ask (`models` on `/ask`), still resolved as the `ask` role. A Compass that is
down or older sets nothing, and this file decides as before.

To retune: edit the JSON, merge — next runs pick it up. A `::warning::` line
in the run log shows every fallback taken; if the whole chain is inaccessible
the run fails with a clear error.

Two operational notes:
- With the default token, label changes made *by* a run don't emit trigger
  events (GitHub anti-recursion); with the PAT they do. `factory:planned` is
  deliberately unmapped so the in-run planner→architect chain never
  double-fires the Architect in either mode.
- Re-running a stage: remove and re-add the trigger label (human flips fire
  events), or use the *Run workflow* button (any role, any issue number).

## 2c. Repo profiles (stack knowledge as data, not prose)

`.factory/profile.json` at each repo's root is the authoritative source for
that repo's stack facts. Role prompts stay generic; only this file differs
between repos. A missing/unparseable profile hard-blocks the per-repo roles
(`factory:blocked`) rather than letting them guess.

| Field | Consumed by | Contents |
|---|---|---|
| `estate_role` | planner, release | Where this repo sits among its siblings — the source of cross-repo merge order |
| `stack` | implementer, architect | Languages, frameworks, major libraries |
| `branches` | implementer, fasttrack, reviewer, qa, release | `default` + `staging`, the integration branch (§6a). `staging` is null unless THIS repo's branch is named differently from the org's policy file |
| `commands` | implementer, qa | `test` / `build` / `lint` — null means "this repo has no such gate" |
| `conventions` | implementer, architect | The patterns code must follow |
| `review_checklist` | reviewer | Repo-specific review points beyond the generic security/conformance checks |
| `qa_notes` | qa, implementer | How tests are written and run here (fixtures, mocks, e2e guidance) |
| `gotchas` | implementer, reviewer, qa | Pre-existing failures, judge-the-delta rules, things never to weaken |
| `plain_names` | every role, in every comment to a person | The product's own words for the things the code names (§1a rules 14–15): each entry maps the code's identifiers and the jargon around them to the one plain name a product owner uses, with a one-line meaning. Roles write the plain name, never the code's |
| `reuse_hotspots` | reviewer | Where duplicated code most likely already exists |
| `deploy` | release, ops | `health_checks` (runnable commands, not descriptions) and `notes` (failures that halt a release train) |
| `test_data` | testplanner, implementer, release | `load` / `unload` commands that put one epic's system test data sets into a running environment and take them out again, and the `format` of the record files (§4b). Absent means the repo has no loader yet; the first epic with system tests builds one |

Schema: `templates/profile.schema.json`. Worked example:
`templates/profile.example.json`.

To change how the factory codes in a repo, edit its profile — not the prompts.
This is also what makes the factory portable: pointing it at a new project is
writing one profile, not rewriting thirteen prompts.

### Who writes it

The **Profiler** (`commands/profiler.md`), on an issue labelled
`factory:profile`. It is the only role that does not read the profile first —
it is the one that writes it. It runs in the repo's own Actions runner, where
the code already is, so nothing outside the repo has to read the source to
produce a profile.

It records only what it verified in that run: every command in `commands` is a
command it executed, a suite that fails on a clean checkout becomes a `gotcha`
rather than a silence, and the PR body cites the evidence field by field. It
proposes; a human merges. That merge is where the repo's owner agrees to what
the factory will treat as true from then on.

| Trigger | What it does |
|---|---|
| An issue filed with `factory:profile` (the Compass's profile step files it for you), or the label re-applied | Draft the profile, or correct the one that is there |
| A push to the default branch touching a manifest, lockfile, CI workflow or tool config — the `paths:` list in the caller stub | Re-verify it against the new commit |

Both land on the same singleton issue, so what the factory believes about this
repo — and how that changed — reads in one thread. A run that finds nothing to
change says so in one comment and opens no PR: a maintenance check that PRs on
every push gets muted, and then it protects nothing.

### Tests run in parallel

Every task runs the repo's `commands.test` at least twice: the Implementer
runs it once near the end, and QA runs it again as the check. A suite run one
test at a time is paid on every task. On beacon-api in November 2026, a
10-minute suite was most of every task's 45–70 minutes. So the factory's
default is that `commands.test` runs the suite in parallel:

- **The Profiler records the parallel form** when the runner already has it
  (Jest, Vitest, `go test`, pytest with `pytest-xdist` installed, Gradle
  `--parallel`). It proves the form first: two parallel runs must pass with
  the same counts as a run one test at a time. A test that fails only in
  parallel keeps the command one test at a time and is named in `gotchas`.
- **When parallel needs a code change** (a new dependency, a runner setting)
  and the suite takes 3 minutes or more one test at a time, the Profiler
  files one `factory:fast-track` issue, "Run the test suite in parallel", to
  make the change and update `commands.test` with it. The Profiler only ever
  commits the profile, so it doesn't make the change itself. Under 3
  minutes, the setup cost isn't worth it.
- **A new repository chooses a parallel test command** with its stack (below),
  so the case never arises.

Repos profiled before this rule pick it up the next time the Profiler runs: on
a push touching a manifest or tool config, or when `factory:profile` is
re-applied to the profile issue.

### A new repository

Compass can create a repository for a new product (Shape → a new product →
Open as work → a new repository). It has a README, `main` and `staging`, the
factory's files, and a profile that says the stack is **not chosen yet**:
`commands` are all null, `conventions` empty, and `stack` begins
"Not chosen yet". There is no code, so the Profiler has nothing to read.

- **Architect:** the first epic's design chooses the stack — language,
  framework, package manager, test runner, and the test/build/lint commands,
  with the test command running the suite in parallel (above) —
  as an explicit decision with its reasons, so the G2 approver approves the
  stack along with the design. The first task in tasks.md scaffolds it.
- **Implementer, the scaffolding task:** creates the project the design
  chose, with one passing test, and in the same PR sets `stack`, `commands`
  (each one a command it ran) and `conventions` in `.factory/profile.json`.
  Until that merges, a later task waits on it (its dependency).
- **Reviewer:** checks the profile in that PR against what the scaffold
  actually contains.

From then on the repo is like any other; the Profiler can correct the profile
later, as usual.

## 2b. Approvers and notifications

`.github/factory-approvers.json` in the consuming repo maps each gate to
the GitHub usernames responsible for it:

| Key | Responsibility | Notified when | How they act |
|---|---|---|---|
| `spec` | Gate G1 — approve the spec PR | Issue reaches `factory:spec-ready` | Merge the PR + apply the label, or comment `Approved` |
| `design` | Gate G2 — approve the plan+design PR | Issue reaches `factory:design-ready` | Same |
| `implementation` | Start implementers on ready tasks | A task reaches `factory:ready` | Comment `Approved` on the task, or Run workflow (role: implementer) |
| `expedite` | Who may put an epic on the fast path (§4a) | — (it is applied, not awaited) | Apply `factory:expedite` to the epic. This pre-approves G1, G2 and every implementation start, which is why applying it is itself authorised |
| `staging` | Gate GS — release the assembled epic to staging | Epic reaches `factory:epic-ready` | Comment `Approved` on the epic. Falls back to the `release` list when the key is absent |
| `testers` | Run the system test cases and record the verdict (§4b); confirm bug repairs (§4c) | A case reaches `factory:manual-test`, or a bug reaches `factory:bug-retest` | Comment `Test Passed` (or `Test Failed`, which any collaborator may do) on the case or the bug. Falls back to the `implementation` list when the key is absent |
| `release` | Gate G3 — production go | Issue reaches `factory:in-staging` and the Release Manager posts the merge list | Merge the promotion PRs (integration → default branch) in the posted order |

Mechanics:
- **Notification** = GitHub-native: the pipeline assigns the issue to the
  gate's approvers and posts an @-mention comment (email/app push follows each
  user's own GitHub notification settings). Agents also cc the approvers in
  their hand-off comments.
- **Enforcement** = router-side: an `Approved` comment or a gate-label flip is
  honored only from that gate's listed users; unauthorized flips are reverted
  with an explanatory comment. An empty list means any owner/member/
  collaborator may approve.
- Edit the JSON and merge to change who owns a gate; approvers must be
  repo collaborators to be assignable and to act.

## 2d. Releases: milestone gating and gate G0

Without gating, filing an issue starts an agent. That is the right default for a
repo with a handful of requirements a month and the wrong one for a team that
plans in releases: work enters one issue at a time, in the order it was typed,
and nobody ever looks at the set.

**A release is a GitHub milestone.** Turn gating on and a filed requirement is
parked in `factory:backlog` — no agent touches it — until the milestone it
belongs to is approved. Approving a release starts *every* issue in it at once.

`.github/factory-release.json` in the consuming repo:

| Key | Values | Meaning |
|---|---|---|
| `gating` | `"milestone"` / `"none"` | `"none"` (also: file absent) is the pre-release behaviour — a filed issue goes straight to intake |
| `approval` | `"human"` / `"agent"` | Who opens gate G0: a `release_scope` approver, or the Scrum Master's own GO verdict |
| `auto_create_release_issue` | `true` / `false` | Open a `release(<milestone>)` tracker automatically for each milestone |
| `exempt_labels` | list, default `["factory:fast-track"]` | Issues carrying any of these skip the release queue entirely |

### How a release runs

1. **Create the milestone.** The pipeline opens a tracker issue titled
   `release(<milestone-number>): <name>`, labelled `factory:release` (a *kind*
   marker, not a state) plus `factory:release-planning`. It is the release's
   thread: where the plan is posted and where G0 is opened. The tracker is
   bot-opened, so nobody is subscribed to it — its body cc's the `release_scope`
   approvers and says outright that nothing runs until one of them acts.
2. **File issues against it.** Each is parked in `factory:backlog` with a
   comment naming its release tracker and the two commands that move it
   (`Plan release`, then `Approved`). An issue filed with no milestone is parked
   too, with no release at all — setting the milestone later queues it and posts
   that same pointer, once per tracker.
3. **`Plan release`.** Comment exactly that on the tracker and the **Scrum
   Master** reads every issue in the milestone and posts one release plan:
   scope table, sequencing between issues, risks, oversized or duplicate items,
   what it recommends dropping, and a GO/NO-GO verdict. It moves the tracker to
   `factory:release-ready`.
4. **Gate G0.** A `release_scope` approver comments exactly `Approved` on the
   tracker (or applies `factory:release-approved` by hand). Every
   `factory:backlog` issue in the milestone flips to `factory:intake` and its
   Intake Analyst runs — in one workflow run, as a job matrix, four at a time.
   The tracker gets a receipt comment listing what started and what was left
   alone. From then on, an issue *added* to that milestone enters intake
   immediately.

In `"approval": "agent"` mode step 4 has no human in it: the Scrum Master's GO
applies `factory:release-approved` itself and the same batch release follows in
that run. A NO-GO applies `factory:blocked` and says what has to change. The
mode exists because release scope is the one gate whose input — the set of
issues — the agent can read completely; use it when the cost of a wrong batch is
low, and leave it on `"human"` when it is not.

### What gating deliberately does not do

- **It does not stop work already in flight.** Removing an issue from a
  milestone parks it only if it has not passed intake; past that, the release
  label is bookkeeping and the pipeline carries on.
- **It does not gate sub-issues.** `task(...)` issues are created by the Planner
  downstream of G1 and are never parked.
- **It does not cross repos.** Milestones are per-repo, so a multi-repo epic is
  gated in the repo where its epic issue is filed; the sub-issues the Planner
  opens in sibling repos are unaffected.
- **It is not a deadline.** The milestone's due date and its `closed` state mean
  nothing to the factory; only the tracker's label does.

## 2e. Orchestration engines (which motor drives the pipeline)

GitHub is the state machine and OpenSpec is the content; the *engine* is
only the motor that reads events and turns them into agent runs. Two engines
implement the same routing decision table — pinned by the shared conformance
fixtures in `orchestrator/conformance/` — and a repo picks one in
`.github/factory-orchestrator.json`:

| `engine` | What drives the repo |
|---|---|
| `github-actions` (default; also: file absent or unparseable) | The reusable workflow in §2a — zero infrastructure, exactly the behaviour documented above |
| `langgraph` | The LangGraph orchestrator (`orchestrator/`): a long-lived service receiving GitHub App webhooks, routing with a Python port of the router, and running roles as headless Claude Code in isolated workspaces |

Exactly one engine acts on a repo at a time. When the file names an external
engine, the Actions route job stands down before any side effect (a log line
says which engine holds the claim), and the external engine refuses events
for repos whose config does not name it — both checks evaluate the same file
at processing time, so a config race resolves to at most one engine per
event. Because all pipeline state lives on GitHub, switching engines is a
one-file PR in either direction with no state migration: issues continue
from their current labels under the new engine. Labels, gates, approvers,
role prompts and every trace convention are identical whichever engine runs
— the Console cannot tell them apart. Deployment and migration runbook:
`orchestrator/README.md`.

**Workspaces under the orchestrator.** The orchestrator keeps one bare
master copy per consuming repo and refreshes it with an incremental fetch
before every run. By default each run copies that master into a private
workspace that is deleted when the run ends (`runners.workspace: "run"`). A
repo can set `runners.workspace: "issue"` instead: every run on an issue then
works in that issue's own long-lived copy. An epic's roles share the epic's
copy, each task sub-issue has its own, and a reviewer or QA run handed a PR
works in the copy of the task the PR closes. The copy is a cache, never
state: each run starts by resetting it to GitHub, so only files git ignores
(installed dependencies, build caches) carry over, and work a run did not
push is gone exactly as under Actions. Copies are deleted when their issue
closes (an epic takes its tasks' copies with it) or after they sit idle.
Each copy is a **build environment** that runs one session at a time, and
there are three levels. Staging has one environment per repo: every Release
Manager run that writes to the integration branch works there, so epics go
onto staging one at a time. Each epic's environment also takes its tasks'
Release Manager runs, so merges into one epic take turns. Each task has its
own environment. A run waiting for its environment does not hold one of
the `max_parallel` sessions. Each environment keeps notes beside its copy:
after a run, Claude's closing summary is added, and the next run there
reads the latest notes as context, never as instructions. A task's
implementer also keeps its Claude conversation there, and its next run
on the task (a fix round after review) continues it rather than starting
over. `GET
/environments` lists them for the Compass.
Picture and details: the wiki's *Repo Workspaces* sheet.

### Whose Claude subscription runs the work

Under the orchestrator, every Claude run uses **one person's own
subscription token**, never an organisation-wide one. Each Compass user saves
their own token (the `claude setup-token` value) in Compass.

- **Factory runs on an issue** use the token of the person who started the
  work: whoever opened the epic or standalone issue through Compass, else
  the Compass user who is its GitHub author. Tasks, test cases, bugs and
  fixes use their epic's owner.
- **Questions and conversations** (Ask, Shape, Investigate, test chat) use
  the token of the person asking.
- Before each run the orchestrator asks Compass for that token
  (`GET /api/orchestrator/credential`) and gives it to that one `claude -p`
  process only: not to the test command, git or `gh`, and not kept after
  the run. The model check before a run uses the same token.
- **No token, no run.** If the owner has not saved a token, or the work has
  no owner in Compass, the run does not start. Its ledger row has the
  outcome `needs-token`, the issue gets one comment ("Waiting for *name* to
  add their Claude subscription token in Compass"), and no label changes.
  Compass shows the wait and tells the owner. When the token is saved,
  Compass starts the work again; the reconciler also retries a waiting role
  every 30 minutes. A wait never counts as a failure, so it cannot trip the
  "stopped retrying" or "changed nothing" guards.
- **Compass unreachable** (or answering 5xx): the run does not start and
  is retried like an interrupted one, with no comment. There is no fallback
  to any other credential.

The org-wide `CLAUDE_CODE_OAUTH_TOKEN` / `ANTHROPIC_API_KEY` (in the
orchestrator's environment, in the Compass secret store, or sent on
`/dispatch`) is no longer used for any run, and the orchestrator starts
without one.

**The Actions engine is not covered yet.** The reusable workflow (§2a) still
runs Claude on the `ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` Actions
secret the caller passes. Fetching the owner's token from Compass would need
the workflow to reach Compass and prove which repository it runs for, and
the caller stub passes neither a Compass address nor any credential Compass
accepts (only the two Anthropic secrets and `FACTORY_CROSS_REPO_TOKEN`).
Handing every repo the orchestrator's `DISPATCH_TOKEN` would let any
workflow read any person's token, so it is not done. A safe route is for
Compass to accept the workflow's GitHub OIDC token (the workflow already
has `id-token: write`) and check its `repository` claim, with the Compass
address as a repository variable. Until then, a repo that must run only on
personal tokens should use the `langgraph` engine.

## 3. Label state machine

State labels are mutually exclusive; exactly one `factory:*` state label per
issue at a time. Six labels are not states and sit alongside one:
`factory:release` (a *kind* marker identifying a release tracker, which also
carries one `factory:release-*` state), `factory:profile` (a *kind* marker
identifying the repo's profile issue, §2c), `factory:in-progress` (a run is live
on this issue right now), `factory:expedite` (this epic advances itself, §4a)
`factory:blocked` (halted, whatever the state) and `factory:bug` (a *kind*
marker identifying a bug report, which also carries one `factory:bug-*`
state, §4c).
Create them with `scripts/setup-labels.sh`.

| Label | Meaning | Set by | Advanced by |
|---|---|---|---|
| `factory:backlog` | Filed, not yet in an approved release (§2d) | Pipeline, on `issues.opened` | Gate G0 → `factory:intake` |
| `factory:release` | *Kind:* this issue tracks a release milestone | Pipeline, with the tracker | — (never removed) |
| `factory:release-planning` | Awaiting `Plan release` — **nothing is running** | Pipeline, with the tracker | Scrum Master → `factory:release-ready` |
| `factory:release-ready` | Release plan posted, awaiting **gate G0** | Scrum Master | Human (G0) → `factory:release-approved` |
| `factory:release-approved` | Released; its issues are in the pipeline | Human (G0), or Scrum Master in agent mode | — (terminal for the tracker) |
| `factory:intake` | New requirement awaiting analysis | Issue template, pipeline, or gate G0 | Intake → `factory:spec-ready` |
| `factory:spec-ready` | Spec PR open, awaiting **gate G1** | Intake | Human merges spec PR → `factory:spec-approved` |
| `factory:spec-approved` | Released for planning | Human (G1) | Planner → `factory:planned` |
| `factory:planned` | tasks.md + sub-issues created | Planner | Architect → `factory:design-ready` |
| `factory:design-ready` | design.md PR(s) open, awaiting **gate G2** | Architect | Human merges design PR → `factory:design-approved` |
| `factory:design-approved` | Released for implementation | Human (G2) | Orchestrator → `factory:ready` on unblocked tasks |
| `factory:ready` | Task unblocked; implementer may start | Orchestrator | Implementer → `factory:in-review` |
| `factory:in-review` | Draft PR under agent review | Implementer | Reviewer → `factory:in-test` (or back to `factory:ready`), or a human comments `Review Done` → `factory:in-test` directly |
| `factory:in-test` | QA verifying scenarios | Reviewer | QA → `factory:ready-to-ship` |
| `factory:ready-to-ship` | Green; awaiting the merge onto the epic branch (§6b). With no epic branch it waits here for the whole epic instead — its only next branch is the integration branch, and that merge is behind gate GS | QA | Release → `factory:on-epic`; with no epic branch, gate GS → `factory:in-staging` |
| `factory:on-epic` | Merged onto the epic branch and green there; awaiting the rest of the epic (§6b). Only with `epics: true` | Release | The epic's last task lands → the **epic** goes `factory:epic-ready` |
| `factory:epic-ready` | *On the epic:* every task is assembled and green, and nothing has touched staging yet. Awaiting **gate GS**. Where cases run on the epic branch in `gate` mode, every case has passed too; where they run on staging, they have not run yet (§4b) | Release, or Dispatch on a re-run that finds the epic complete | Human (GS) → Release carries the epic to integration → `factory:in-staging` |
| `factory:manual-test` | *On a `test(<epic>)` case:* the code it exercises is assembled — on the epic branch, or on staging where cases run there (§4b) — and a human runs it | Dispatcher | `Test Passed` → `factory:test-passed`; `Test Failed` → `factory:test-failed`; `Skip tests` → `factory:test-skipped` |
| `factory:test-passed` | *On a case:* it passed. The sub-issue closes | The `Test Passed` router branch | — (terminal) |
| `factory:test-failed` | *On a case:* it failed, and a fix task is in flight | The `Test Failed` router branch | The fix lands → Dispatcher → back to `factory:manual-test` |
| `factory:test-skipped` | *On a case:* a staging approver skipped it (§4b). Not run; the sub-issue closes and the gate carries it as evidence | The `Skip tests` router branch | — (terminal) |
| `factory:bug` | *Kind:* this issue is a bug report against an epic (§4c) | Human triage, or the router when it adopts one | — (never removed) |
| `factory:bug-open` | *On a `bug(<epic>)` report:* raised, and its fix task is in flight | The `Bug` router branch | The fix lands → Dispatcher → `factory:bug-retest` |
| `factory:bug-retest` | *On a bug:* the fix is assembled; a human confirms the repair | Dispatcher | `Test Passed` → `factory:bug-verified`; `Test Failed` → back to `factory:bug-open` |
| `factory:bug-verified` | *On a bug:* the repair was confirmed. The sub-issue closes | The `Test Passed` router branch | — (terminal) |
| `factory:in-staging` | On the integration branch and verified there; promotion PR open, awaiting **gate G3** | Release | Human merges the promotion PR(s); the engine, on the last merge and once every reported production deploy has succeeded, → `factory:deployed` (epic and tasks) |
| `factory:deployed` | In production, in its watch period (a day of real use under observation) | The engine, when the last promotion PR has merged and every repo that reports its production deploy (`production_status`, §6a) has deployed | Ops archives + closes, or files `factory:incident`; without an Ops run, the human closes it after a clean day |
| `factory:fast-track` | *Kind:* small change, handled by the fast lane instead of the pipeline | Human triage, or the Scrum Master recommending it | Fast-Track opens a PR → the orchestrator merges it onto staging once green → the promotion PR (G3) ships it |
| `factory:profile` | *Kind:* this issue is the home of `.factory/profile.json` (§2c) | Compass's profile step, or a human | Nobody: it stays, because it is how the one profile issue is found. Remove and re-apply it to re-run the Profiler |
| `factory:expedite` | *Marker:* this epic advances itself — every stage after the spec runs without waiting for a human, up to gate GS (§4a) | Human triage, authorised against the `expedite` approvers | Human removes it; the normal gates resume from the current state |
| `factory:in-progress` | *Marker:* a factory agent run is live on this issue right now | Pipeline, when an agent job starts | Pipeline, when that job ends (always, including failure and timeout) |
| `factory:blocked` | Needs human attention | Any agent | Human |
| `factory:incident` | Post-deploy regression | Ops Monitor | Human + Release (rollback) |

## 4. Human gates

- **G0 — Release approval (only with gating on, §2d):** read the Scrum Master's
  release plan on the tracker issue, then comment `Approved` on it (or apply
  `factory:release-approved`). Every `factory:backlog` issue in the milestone
  enters intake. This is the one gate that can be delegated to an agent, by
  setting `"approval": "agent"` in `.github/factory-release.json`.
- **G1 — Spec approval:** review the `proposal.md` + `specs/` PR, then either
  merge it and apply `factory:spec-approved`, or simply comment `Approved` on
  the epic (the pipeline merges the PR and flips the label for you).
- **G2 — Design approval:** review the design PR(s) — one per affected repo;
  in the epic's repo it carries both `tasks.md` and `design.md` — then either
  merge and apply `factory:design-approved`, or comment `Approved` on the epic.
  Approval — the comment, or an expedited epic approving itself — merges the
  design PR in every affected repo: the epic's own, and each sibling repo's
  `factory/<n>-design` PR whose description names the epic (`owner/repo#n`).
  A PR that will not merge keeps the gate open and is named on the epic.
- **GS — Release to staging:** the epic is at `factory:epic-ready` — every task
  implemented, reviewed, tested and assembled, and nothing of it on staging yet
  (§6b). Where system tests are on in `gate` mode (§4b) and run on the epic
  branch, the epic reaches this state only once every system test case has
  passed or been skipped, and the notice carries the test matrix as evidence.
  Where they run on staging (`run_on: staging`), the cases have not run yet:
  approving here is what makes them runnable, and their verdicts are
  evidence at G3 instead. A `staging` approver (falling back to the `release` list) comments
  exactly `Approved` on the epic, and the Release Manager carries the whole
  epic to the integration branch and verifies it there. This is the gate an
  expedited epic (§4a) stops at: the auto-advance map never opens it.
- **G3 — Promotion to the default branch:** every PR into `main` is merged
  **by a human via the GitHub UI** — never by an agent. By the time a human
  sees one, the change is already merged onto the integration branch and proved
  there (§6a), so the only PR that ever reaches `main` is a promotion PR from
  that branch, carrying the staging evidence in its body. GitHub branch
  protection is not available on the current plan, so this is enforced
  factory-side (see §8a): agents are hard-blocked from pushing to `main` and
  from using PR-merge tools. The merge button *is* the gate.

**Epic assembly** — merging each green task PR onto the epic branch (§6b) in
dependency order, running the repo's checks after each one — is deliberately
*not* a gate. It costs a human nothing and it is what makes the later gates
decisions about a proven build rather than hopeful ones. Its state is
`factory:on-epic` (§3), and it ends at `factory:epic-ready`.

Leaving the epic branch *is* a gate, and that is GS. The epic → integration
merge deploys staging, so a human says when: one approval per epic, at the
moment the whole epic is assembled and green, rather than a start button per
task. (Before this state existed, a human started the Release Manager's
second phase by hand with nothing on the issue asking them to; GS is that same
click, now notified, authorised and recorded.) Under `epics: false` there is
no epic branch to leave, so GS is where the task PRs merge onto the
integration branch instead — the gate means the same thing either way:
*approving this puts the epic on staging*.

Everything else runs unattended. Any human may take over any stage at any time
by doing the work manually and setting the next label.

## 4a. Expedite: the epic that advances itself

Gates G1 and G2 and every start button between them exist because somebody
wants to look. For an epic nobody intends to look at — a well-understood
change, the fifth repeat of a pattern, work a maintainer would rubber-stamp at
every step — they are five to twenty touches that add latency and no judgement.

`factory:expedite` is a **marker** on an epic (§3), applied by a human at any
step, that waives the *waiting* without waiving the *work*: the spec is still
written, the design is still written, every task is still reviewed and tested.
Only the pauses go.

It is not the fast lane. `factory:fast-track` (§5) skips the ceremony for a
change too small to deserve it and produces no spec, no tasks and no design.
Expedite keeps all of it and runs it end to end. The two labels are refused on
each other's issues.

### What it advances

While the marker is on the epic and the issue is not `factory:blocked`:

| The issue is at | What happens instead of waiting |
|---|---|
| epic `factory:spec-ready` | **Gate G1 approves itself** — the spec PR merges, the epic flips to `factory:spec-approved`, the Planner runs (chaining the Architect as always) |
| epic `factory:design-ready` | **Gate G2 approves itself** — the design PR(s) merge, the epic flips to `factory:design-approved`, the Dispatcher runs |
| task `factory:ready` | Its Implementer starts, with no `Approved` comment |
| task `factory:in-review` | The Reviewer runs |
| task `factory:in-test` | QA runs |
| task `factory:ready-to-ship` | With `epics: true`, Release phase 1 merges it onto the epic branch (`factory:on-epic`). With `epics: false`, **nothing** — see below |
| the epic's last task lands | The epic flips to `factory:epic-ready` and **the chain ends** |

The map is read the same way whether a state was just *reached* by a role
finishing or was already there when the marker was *applied*: expediting an
epic that has been sitting at `factory:design-ready` for a week starts it
moving immediately.

The map is per-issue, and an epic past its Dispatcher is at
`factory:design-approved` — a state the map does not list, because the work it
released is on the **tasks**. Applying the marker there therefore also looks at
the epic's open `task(<epic>)` sub-issues and starts an Implementer on every
one sitting at `factory:ready` (skipping any that are `factory:in-progress` or
`factory:blocked`). Without that, expediting an epic *after* its Dispatcher ran
would waive a click nobody was left to make: the label event that parked those
tasks is long gone, and nothing else looks at them again.

For a **cross-repo** epic (§7) those sub-issues are not in the epic's repo, and
nothing on the epic names the repos they are in. The orchestrator therefore
searches its whole estate — every `owner/repo` in `CLAIMED_REPOS` — and claims
a sibling repo's `task(<epic>)` only when its `Part of <owner>/<repo>#<n>`
marker names this epic's repo, so two epics that happen to share a number
cannot take each other's tasks. The Actions engine has no estate list (a run
knows only its own repo), so its fan-out covers the epic's repo alone; a
sibling repo's tasks are started by that repo's own `factory:ready` handler
when the marker is already on at dispatch time, and otherwise need the
`Approved` click.

### What it never touches

- **Gate G0** (release scope) is upstream of the spec and unaffected: an
  expedited issue still waits for its milestone. Applied before a spec exists,
  the marker is simply dormant — it is not refused, and its first act is the
  G1 approval whenever intake gets there. An issue **filed** with the marker
  already on it (the Compass's fast lane) enters intake exactly as one
  without it: the marker is never read as a state.
- **Gate GS** (release to staging) is where the chain stops, always.
- **Gate G3** (production) is unchanged in every respect: a human merging a
  promotion PR in the GitHub UI, never comment-approvable, never an agent.

Nothing auto-advanced ever merges to the integration branch or the default
branch. Gates G1 and G2 approving themselves squash-merges the spec and
design PRs, but those land on the epic branch or the integration branch
depending on policy (§6) — never on the default branch, under either. That is
why `epics: false` stops the chain at
`factory:ready-to-ship`: with no epic branch, the Release Manager's *first*
merge is onto the integration branch, and that merge is the staging deploy.
Under `epics: true` phase 1 merges onto the epic branch, which is the factory's
own scratch space, so the chain runs it. Either way the epic ends at
`factory:epic-ready` and a human opens GS.

### A role that changes nothing is not re-run

Expedite, the release → dispatch re-dispatch and the reconciler all read the
state an issue is in *after* a run, so a run that only comments ("a person
must merge this") leaves the same state and would start the same role again.
After **two runs in a row** of one role on one issue that each ended
`success` with the issue's `factory:*` state exactly as they found it (the
engine records it on the run as `after_state`), nothing starts that role on
that issue by itself again: the chain skips it, the sweep skips it, and the
issue gets one comment saying so and what a person must do. A person starting
the role (Compass, a label) is never blocked. The Dispatcher is exempt: its
work lands on the tasks it releases, so its epic's state not moving is normal.
On 10-11 Nov 2026, before this rule, two expedited epics' Release Manager runs
repeated every two minutes for five hours (560 runs).

### Scope, inheritance and refusals

The marker lives on the **epic**. Task sub-issues are expedited exactly when
their epic carries it right now, resolved through the task's `task(<epic>)`
title and its `Part of <owner>/<repo>#<n>` marker — the same resolution, and
the same cross-repo `FACTORY_CROSS_REPO_TOKEN` requirement, as the re-dispatch
on task close (§7). The label is deliberately **not** copied onto tasks: a copy
drifts the moment somebody takes expedite off the epic.

Applying it is authorised against the `expedite` approvers (§2b), because
applying it *is* the G1 and G2 approval. An unauthorised application is
reverted with a comment, exactly like a hand-applied gate label. Removing it
is unrestricted — removal only puts humans back in the loop, which is always
safe.

It is refused, with a comment, on release trackers, on the profile issue, and
on `factory:fast-track` issues (that lane has no pre-G3 gate to waive).

### Stopping it

- **Remove the label.** Auto-advance stops; runs already live finish normally;
  no state changes. The pipeline continues under the normal gates from
  wherever each issue stands, and the factory says so once on the issue.
- **`factory:blocked`** pauses it exactly as it pauses everything else. A human
  reply clears the label, re-runs the halted stage, and the chain resumes with
  it if the marker is still on.
- **The rework cap** is unchanged: the Reviewer sending a task back is the
  map's only loop, and the existing two-round limit (§8) ends it in
  `factory:blocked` rather than a third automatic implementer.
- **`factory:in-progress`** guards every auto-start exactly as it guards a
  human `Approved`, so a chained run can never double up on a live one.

### The engines

Both engines run the map from one decision table, pinned by the shared
conformance fixtures (§2e) — as always, behaviour and fixtures move together.
They execute it differently because their event models differ:

- **The orchestrator** appends follow-ups inside the graph run it is already
  in, the way it already fans a release out. Its reconciliation sweep is the
  backstop for the one lost delivery that is silent *and* terminal: an
  expedited task parked at `factory:ready` with no recorded run, in any repo of
  the estate, is re-queued within a sweep interval. Elsewhere a missed webhook
  only delays a notification; here nobody is coming to click. The same sweep
  restarts an expedited task that sits idle at a state the map advances (a
  chain that broke, or a task already past `factory:ready` when the epic was
  expedited), and, on any issue, a role whose run was cut off by a restart or
  a Claude usage limit (after the reset), or that failed outright (at most
  twice). It never restarts a blocked issue, a live one, or a role whose run
  already moved the issue on. Nor does it restart a Dispatcher whose run
  succeeded: an epic at `factory:design-approved` is not in the map, its
  Dispatcher re-runs when a task closes or lands, and a restart on a timer
  would re-run it every 20 minutes for as long as the epic is being built.
  A Dispatcher that needs a person says so with `factory:blocked` and a
  `Questions for you:` list (§1a rule 13), and the reply resumes it.
- **The Actions engine** re-dispatches itself: one `workflow_dispatch` per
  follow-up issue, so each role gets its own run, its own timeout and its own
  model resolution. That needs **`FACTORY_CROSS_REPO_TOKEN`** — the workflow
  token cannot start workflows (§2a). Without the PAT the chain cannot run at
  all, so it says so once on the issue and names the manual control; the run
  ends green and nothing stalls silently.

## 4b. System tests: what only a person can prove

The factory proves an epic three ways before §4b: the Reviewer reads the
diff, QA maps every WHEN/THEN scenario to an **automated** test and runs the
suite, and the Release Manager runs the profile's health checks after each
merge. None of that is a human exercising the assembled system the way its
users will. Teams do that anyway — from a spreadsheet somebody wrote by
reading the spec — and the factory neither knew it happened nor waited for
it.

System tests put that work where every other kind of work already lives: a
document in the change folder, a sub-issue per unit of it, a state label, and
a comment that records the verdict.

**It is off until you turn it on.** `.github/factory-testing.json`:

| Key | Values | Meaning |
|---|---|---|
| `system_tests` | `true` / `false` | Absent file ⇒ `false`: no Test Planner, no cases, every behaviour exactly as it was |
| `mode` | `"gate"` / `"advisory"` | `"gate"` (the default when the file is present) holds an epic short of `factory:epic-ready` until every open case has passed or been skipped; `"advisory"` flips it as today and lists the open cases as unverified. Read only where cases run on the epic branch |
| `run_on` | `"epic"` / `"staging"` | Where a person runs the cases. `"epic"` (the default when absent): on the epic's preview environment, as the code assembles on the epic branch. `"staging"`: after gate GS, on staging — see *Running the cases on staging* below. `mode` has no effect under `"staging"` |

### The two artifacts

`system-tests/test-plan.md` and `system-tests/test-data.md`, in the epic's
change folder beside `tasks.md` and `design.md`. The plan is numbered cases —
`### ST-<n>`, each naming the spec scenarios it `Covers:`, the tasks it
`Depends on:`, its `Data:`, `Preconditions:`, `Steps:` and `Expected:` — plus
a traceability table over every scenario in `specs/`. The data file is named
synthetic sets the cases reference, each pointing at its records under
`system-tests/data/`, with how they are loaded and removed (*Test data: built
and loaded*, below).

Both are **black-box**: derived from `proposal.md`, `specs/` and `tasks.md`,
never from `design.md` or the code. If the implementation could change
without changing what a tester would observe, it does not belong in the plan.
All test data is synthetic — no production data, no real personal data, no
credentials. A real value under `system-tests/` is a blocking review finding,
exactly as §8 says of every artifact.

Identifiers are stable: a revised plan never renumbers a case; one that no
longer applies keeps its number and is marked `Withdrawn:`.

OpenSpec learns about the two files through the **`factory` workflow
schema** — `templates/openspec/schemas/factory/`, a fork of `spec-driven`
with `test-plan` (requires `specs` and `tasks`) and `test-data` (requires
`test-plan`) appended. Adopting it is optional and recommended (§9); the Test
Planner writes the same files either way, from its own factory checkout when
the repo has not adopted it. `openspec` tooling is an aid here, never a
precondition of the pipeline.

### The Test Planner

Stage 2a. It runs on an epic at `factory:planned` — after the Planner has
written `tasks.md`, before the Architect writes `design.md` — and both
engines chain it in the same run as the other two, gated exactly as the
Architect already is. Running it before the Architect is deliberate: the
design can then answer the plan's needs (a seed command, a preview
environment) rather than the plan bending to the design.

It writes the two artifacts onto the Planner's `factory/<epic>-design` branch
and opens one sub-issue per case: `test(<epic>): ST-<n> <title>`, in the
epic's own repo, carrying the case's `Covers:` references and one machine-
readable `Blocked by` line per code task it depends on — the same forms §7
defines for task sub-issues. Test sub-issues do **not** count against the
Planner's ~10-task cap, are not mirrored into `tasks.md`, and never carry a
code state. The one task it does open is the test data loader (*Test data:
built and loaded*, below), appended to `tasks.md` and exempt from the cap
too. Gate G2 then approves `tasks.md`, `system-tests/` and `design.md` as
one PR.

### Running a case

The Dispatcher releases a case when its plan is merged on the epic's home
branch **and** every task it depends on has reached its assembled state —
`factory:in-staging` where cases run on staging (no epic branch, or
`run_on: staging`), `factory:on-epic` otherwise, or closed either way. It
applies `factory:manual-test`, assigns the `testers` (§2b) and says which
case, which plan, which environment, and which data sets are loaded there.

A tester runs it and comments exactly one of two things:

- **`Test Passed`** — from a `testers` approver. The case flips to
  `factory:test-passed` and closes.
- **`Test Failed`** — from any collaborator, because a failure only adds
  work. The factory opens `task(<epic>): fix ST-<n> — <title>` at
  `factory:ready` with the failure quoted, adds `Blocked by #<fix>` to the
  case, and moves it to `factory:test-failed`. That fix is an ordinary task:
  implemented, reviewed, QA'd and assembled under whatever approvals and
  expedite the epic has. When it lands, the Dispatcher returns the case to
  `factory:manual-test`.

Both are strict matches, like `Approved`. Evidence — screenshots, observed
values — goes in the same thread and is not parsed.

A verdict answers *this case*. A defect the case did not predict — found on
the way to it, or on a path no case covers at all — is a **bug** (§4c):
comment `Bug` with what you saw, and the factory raises it against the epic
and files its fix. `Test Failed` needs a case; a bug does not.

### What it does to gate GS

Under `mode: gate` with an epic branch and cases running on it (`run_on:
epic`), "the epic is complete" gains a clause: every code task
`factory:on-epic` **and** every open case `factory:test-passed` or
`factory:test-skipped`. An epic assembled with cases outstanding stays at
`factory:design-approved`, its assembly report saying what it waits on, and
the last `Test Passed` re-runs the Dispatcher, which makes the
`factory:epic-ready` flip. Either way the GS notice carries the test matrix —
case, verdict, tester — as the evidence the `staging` approver reads.

**Without an epic branch there is nothing to hold.** Under `epics: false`
the code first reaches a shared branch at gate GS itself, so cases are
released at `factory:in-staging` and run on staging, between GS and G3. The
factory does not gate G3 on them — that gate is a human's merge click, and
pretending otherwise would mean withholding a merge list the factory has
already been asked to post. Instead the Release Manager lists the matrix in
every promotion PR body and in the merge-list comment, and says plainly when
cases are unverified. `mode` makes no difference here.

**Expedite (§4a) does not touch any of it.** None of the four states is in
the auto-advance map. An expedited epic assembles itself, its cases are
released, and then it waits for its testers exactly as it waits for gate GS.

### Running the cases on staging

Running cases on the epic branch needs somewhere to run them: a preview
environment per epic, deployed from that branch. Many estates have one
environment, staging, and nothing before it. For them `run_on: staging` in
`.github/factory-testing.json` moves the testing to the one place the code
can actually be exercised, and it gives every epic the posture a repo with no
epic branch has always had:

- The epic reaches `factory:epic-ready` on assembly alone: every task
  `factory:on-epic` and the epic branch green. No case has run, and nothing
  holds gate GS — not a case, not a bug. `mode` is not read.
- Gate GS is what makes the cases runnable. The Release Manager merges the
  epic onto the integration branch, deploys staging, loads the epic's test
  data there (below), and moves the tasks to `factory:in-staging`; the
  Dispatcher then releases each case whose tasks are there, naming staging
  as the environment.
- The verdicts are evidence at G3, not a hold. The promotion PR body and the
  merge-list comment carry the matrix, and say in as many words when a case
  is still open or failed. When the last case is passed or skipped and no
  bug is open, the Dispatcher posts the matrix once more on the epic, cc'ing
  the `release` approvers: the promotion is ready to merge.
- A failure or a bug found on staging is fixed inside the epic, as always:
  the fix task is built on the epic branch and assembled there. The epic is
  already on staging under an approval, so the Release Manager re-integrates
  the fix straight away — epic branch merged onto the integration branch,
  deploy, health checks, data reloaded — without a fresh GS, and the
  Dispatcher sends the case back for a re-run once the fix is
  `factory:in-staging`.
- The Dispatcher runs on an epic at `factory:in-staging` for exactly this:
  releasing cases and re-tests. It never moves the epic from there.

### Skipping the cases

A team can decide that an epic's cases are not worth running: the change is
small, the cases were adopted late, the release is a rehearsal. Comment
exactly **`Skip tests`** on the epic and every open case closes at
`factory:test-skipped` — released or not, failed or not — each saying who
skipped it. On a single case, the same comment skips that case alone.

It is a release decision, so the `staging` approvers own it (falling back to
the `release` list, then to any collaborator). It is accepted from
`factory:design-approved` through `factory:in-staging` — the window in which
a case can exist — and refused earlier, saying so, because there is nothing
yet to skip.

What it never does:

- It does not skip a bug. A defect somebody found stays found; the epic's
  comment names the open bugs and they hold the gate, or ride as evidence,
  exactly as before.
- It does not withdraw a fix. A case at `factory:test-failed` closes as
  skipped, but the fix task filed for it stays in flight.
- It does not move the epic backwards, and it does not open a gate on its
  own. On an epic at `factory:design-approved` it re-runs the Dispatcher,
  which flips an assembled epic to `factory:epic-ready` now that nothing
  holds it; at `factory:epic-ready` or on staging the gate notice and the
  promotion PR carry the skipped cases as evidence.

The Compass offers it as a **Skip the tests** button on the Test board,
which posts the comment as you.

### Test data: built and loaded

A case that says "a lead with no CRM status" is only runnable if that lead
exists where the tester is looking. Describing the data was the Test
Planner's job; making it exist was nobody's. Now it is built, loaded and
removed like everything else the factory does — as files, a task, and a
step in the release.

**The records are files.** For every set in `test-data.md` the Test Planner
writes the records themselves at `system-tests/data/DS-<n>.<format>` in the
change folder — synthetic, one file per set — and the data file's `Records:`
points at it. `test-data.md` opens with a `## Loading` section naming the
two commands that put every set into an environment and take them out.

**The loader is a task.** Each repo records in its profile (§2c) a
`test_data` block: `load` and `unload` commands that take one epic's data
directory (`openspec/changes/<epic>-<slug>/system-tests/data`) as their last
argument, and the `format` of the record files. For each epic the Test
Planner opens one code task — `task(<epic>): test data — load DS-1..DS-k`,
appended to `tasks.md` as `## Task <n> — Test data loader` — whose scope is
to make those commands load this epic's sets and remove them again,
idempotently. A repo with no loader yet gets one from this task, which adds
the `test_data` block to `.factory/profile.json` in the same PR. The task
is blocked by the schema and model tasks the data needs, is exempt from the
Planner's ~10-task cap, and is otherwise ordinary: designed by the
Architect, built, reviewed, QA'd and assembled with the rest.

**The release loads it.** The Release Manager runs `load` after each
environment the cases run on is green: the preview after phase-1 assembly
where cases run on the epic branch, and staging after the integration
deploy — before the tasks are marked `factory:in-staging`, so no case is
released into an empty environment. The output goes in the integration
report. A load that fails does not stop the release; the report says what to
run by hand. A fix re-integrated onto staging reloads the data. When every
repo is promoted, the Release Manager runs `unload` on staging, so sets do
not pile up from one epic to the next.

### Adopting it on an epic already in flight

An epic that passed gate G2 before you turned system tests on has no plan,
and the chain that would have written one is long finished. Comment exactly
**`Plan tests`** on the epic and the Test Planner runs on the spot. It is
unrestricted — writing a plan only adds documents and work — and
`workflow_dispatch` with `role: testplanner` does the same, which is what an
estate adopting many epics at once wants. The Compass offers the same
ask as a **Plan tests** button on the epic's Tests tab, which posts that
comment as you; it draws the button only where the refusals below do not
apply, so the click and the run are the same thing.

It is allowed from `factory:planned` through `factory:in-staging` and
**leaves the epic in whatever state it found**. Earlier than
`factory:planned` there is no task breakdown to derive `Depends on:` from, so
it is refused with the Planner named; it is refused too on shipped or closed
epics, on sub-issues, on release trackers, on the profile issue and on
fast-track issues.

With the design PR already merged the plan goes on its own
`factory/<epic>-tests` branch, cut from the epic's home branch, as one PR
based on it, cc'ing the `design` approvers. **That merge is what makes the
cases runnable** — one rule for both paths (on the normal path the plan
merges at G2 long before any task assembles, so it never bites), and what
stops a plan nobody has read appearing in front of testers on an epic whose
code is already built.

Adoption never moves an epic backwards. On one already at
`factory:epic-ready` or on staging, the verdicts are evidence on the gate —
the same posture as an epic with no epic branch — not a reason to revoke a
state the factory has already granted; the `factory:epic-ready` notice is
re-posted once so the staging approver knows the evidence has changed.

### Simulated cases

A repo can have a **simulated environment**: the whole product with every outside system replaced
by a simulator, and a clock a test can move forward. It names it with a `simulate` block in
`.github/factory-testing.json` (template: `templates/factory-testing.json`):
- `pack`: the scenario directory;
- `guide`: the repo's guide to what can be simulated;
- `status_context`: the commit status the run posts after each staging deploy;
- `run_repo`: the repo whose Actions run carries the report;
- `workflow`: that repo's workflow file the factory may start by hand (default `sim-scenarios.yml`);
- `simulators`: which repo simulates what.

Without the block, nothing in this part applies.

With it, an epic's cases split in two:

- **The Test Planner sorts each case.** `Execution: simulated` when every expected result can be
  read from what the simulators received or the API answers. Otherwise `Execution: manual (<the
  guide's reason>)`: real audio, a carrier, a person judging a screen, a recording, a real model's
  words. A case is never split.
- **One simulated-tests task per epic**, `task(<epic>): simulated tests — ST-<a>..ST-<b>`, cap-exempt
  like the loader task and otherwise ordinary. It writes one scenario per simulated case,
  `<pack>/<epic>-st-<n>.json`, whose `covers` names the case. It is reviewed and QA'd against the
  built code, and the repo's own suite presses Start on every scenario before it can merge.
- **Gaps become tasks.** A behaviour no simulator has, such as a call that ends in voicemail, is a
  `task(<epic>): simulator — <what>` in the simulator's repo. The simulated-tests task waits on it.
  A simulator repo deploys staging, and the simulated stack, on its own staging merge, and the
  Release Manager merges it to staging before the repo that runs the scenarios, so the run sees it.
- **The staging merge runs them.** The repo's run plays every scenario in the pack, and an epic's
  scenarios stay in it afterwards as regression checks. When the run's status finishes on an
  integration commit that carries an epic at `factory:in-staging`, the factory reads the report
  (by a `status` event, or within 15 minutes by its own sweep) and labels each simulated case:
  - `factory:test-passed`, closing it, with the run's link; or
  - `factory:test-failed`, quoting the failing step in the runner's own words.

  The epic gets one summary: simulated passed and failed, manual still open, and any other scenario
  that failed in that run, named as a regression. A run is recorded once, and a later run records
  its newer result.
- **One run for a batch of releases.** While other epics' releases wait their turn on staging, the
  Release Manager ends each integration merge's message with the line `Sim-scenarios: later`, and
  the simulated environment only queues that deploy. When the last release of the batch ends and
  the integration branch's head carries that line, the factory starts the `workflow` in `run_repo`
  by hand with `after=<repo>@<head>`. That one run tests every queued commit and reports on each.
  If it cannot be started, the epic says how to start it by hand.
- **A failure opens nothing by itself.** It is evidence for gate G3, like every verdict with
  `run_on: staging`. A person turns it into a fix:
  - `Test Failed` on the case files the fix as for a manual case;
  - `Test Failed, expedite`, from an `expedite` approver, files that one fix with
    `factory:expedite`, so it builds itself up to gate GS while the epic's own pace is unchanged.

  The Compass offers both as buttons on a failed case.
- **Manual cases are unchanged.** They are released, run and given verdicts as above. A person's
  `Test Passed` or `Test Failed` on a simulated case also stands, until a newer run records one.

**Adopting it:** a `staging` approver comments exactly **`Simulate tests`** on an epic planned
before the block existed. The Test Planner sorts its cases, keeping their numbers, and opens the
task and its gap tasks. The epic's state does not move.

## 4c. Bugs: what testing finds that no case predicted

§4b hands a tester a script and asks for a verdict on it. Testing does not
stop there. Somebody exercising an assembled epic finds behaviour no case
covers — an error on a path the plan never named, a number wrong in a way no
expected result mentions — and the factory had nowhere to put it. `Test
Failed` needs a case to fail. Filing a plain issue starts a new requirement in
intake, weeks downstream of the epic being tested. So the find became a
spreadsheet row, or an epic of its own that shipped long after the change that
caused it.

A **bug report** is the third kind of child an epic has, beside its tasks and
its cases: `bug(<epic>): <title>`, in the epic's own repo, holding what a
tester saw. The factory files the fix as an ordinary task of that epic, so it
is implemented, reviewed, QA'd and assembled onto the **epic branch** (§6b)
with everything else — the defect is repaired inside the change that caused
it, before that change reaches staging, rather than chased down afterwards.

**It rides on the system tests policy.** `.github/factory-testing.json`:

| Key | Values | Meaning |
|---|---|---|
| `bug_reports` | `true` / `false` | Absent ⇒ follows `system_tests`: turning system tests on turns bug reporting on with it. `false` keeps the cases and refuses bugs; `true` with `"system_tests": false` is exploratory testing with no plan — no Test Planner, no cases, and testers who can still raise what they find |
| `mode` | `"gate"` / `"advisory"` | The same key §4b reads. Under `"gate"` an open bug holds an epic short of `factory:epic-ready` and refuses gate GS, exactly as an unpassed case does |

### Raising one

Two ways in, both ending in the same sub-issue.

**Comment `Bug` on the epic** — or on one of its tasks or cases, which is
where a tester usually is when they find one:

```
Bug: the discount is ignored on the checkout total
Steps: add SAVE10 to a cart of 100.00, go to checkout
Saw: total 100.00 — expected 90.00
```

The first line is the control; **everything after it is the report**. This is
the one factory control that reads past its own line, and deliberately: a bug
without what the tester saw is a round trip, and a strict one-line match here
would push the observation into a second comment nothing routes. `Bug` with
nothing after it is refused, asking for the detail. A title after the colon is
optional — without one the first line of the report becomes the title.

**Or file an issue labelled `factory:bug`.**
`.github/ISSUE_TEMPLATE/factory-bug.yml` (§9) asks for the epic, what
happened, the steps and what was expected. The label is what the factory acts
on, at filing or afterwards, so an issue somebody has already written becomes
a bug report by labelling it. The epic comes from an `Epic: #<n>` line in the
body (the template writes one); with no epic resolvable the factory says so
and leaves the issue alone — a defect with no epic to repair inside is an
ordinary requirement, and intake is where those start.

Either way the factory retitles the issue `bug(<epic>): <title>`, adds
`Part of #<epic>`, and puts it at `factory:bug-open`.

### What it accepts

A bug is a defect in code the factory has **built and not yet shipped**, so it
is accepted on an epic at `factory:design-approved`, `factory:epic-ready` or
`factory:in-staging` — from the first task landing through the staging window
— and refused everywhere else, saying which of these it is:

- Earlier than `factory:design-approved`, nothing has been built to be wrong.
  What the tester has is a requirement, and intake is upstream of here.
- On a shipped or closed epic the change has left the factory: that is a new
  issue, or `factory:incident` when production is affected (§8).
- On a release tracker, the profile issue or a fast-track issue there is no
  epic and no epic branch to fix anything into.

### The fix

The factory opens `task(<epic>): fix bug #<n> — <title>` at `factory:ready`
in the epic's repo, quoting the report, and appends `Blocked by #<fix>` to the
bug — the same marker a failed case carries, read by the same Dispatcher. From
there it is an ordinary task: the same `Approved` start, the same implementer,
reviewer and QA, the same assembly onto the epic branch, under whatever
approvals and expedite (§4a) the epic already has. Nothing about the fix path
is special, which is the whole point — what testing finds is repaired by the
machinery that built the thing.

When that task reaches its assembled state — `factory:on-epic` with an epic
branch, `factory:in-staging` without one, or closed either way — the
Dispatcher moves the bug to `factory:bug-retest` and asks the `testers` (§2b)
to check it. They answer with the two verdicts a case takes, because a re-test
is a test:

- **`Test Passed`** — from a `testers` approver. The bug closes at
  `factory:bug-verified`.
- **`Test Failed`** — from any collaborator, because a failure only adds work.
  Another fix task is filed and the bug returns to `factory:bug-open`. A
  defect still present after a fix is not a new bug; it is the same one, and
  its whole history stays in one thread.

A report that turns out not to be a defect is **closed** — by the tester, the
triager, anyone. A closed bug holds nothing and asks for nothing.

### What it does to gate GS

Under `mode: gate` with an epic branch, "the epic is complete" (§4b) gains its
second clause: no bug of the epic is open. An epic assembled with one
outstanding stays at `factory:design-approved`, its assembly report naming the
bug and the fix it waits on, and the verification that closes the last bug
re-runs the Dispatcher, which makes the `factory:epic-ready` flip.

A bug raised on an epic **already** at `factory:epic-ready` does not revoke
that state — the factory never moves an epic backwards (§4b). It holds the
gate instead: `Approved` at GS is refused while a bug is open, naming the open
bugs and their fixes, and works the moment the last one is verified. Either
way the GS notice carries the bugs beside the test matrix, because that is the
evidence the `staging` approver is being asked to weigh.

Under `advisory`, for a repo with no epic branch, and where cases run on
staging (`run_on: staging`), bugs hold nothing and are listed as evidence
instead — the same posture §4b takes with cases, for the same reason:
without an epic branch the code first reaches a shared branch at gate GS
itself, and G3 is a human's merge click the factory does not withhold. A bug
raised in the staging window on a repo with no epic branch is fixed onto the
integration branch and listed in the promotion PR; with an epic branch, the
fix is built and assembled on the epic branch and the Release Manager
re-integrates it onto staging without a fresh GS (§4b, *Running the cases on
staging*). `Skip tests` (§4b) never closes a bug.

**Expedite (§4a) does not touch any of it.** None of the three bug states is
in the auto-advance map. An expedited epic files the fix, starts it, and
assembles it on its own, and then waits for its testers to confirm exactly as
it waits for gate GS.

## 5. OpenSpec conventions

- **Change naming:** `openspec/changes/<epic-issue-number>-<slug>/`
  (e.g. `openspec/changes/123-payment-reminders/`).
- **Scope:** one change per epic, **max ~10 tasks**. The Planner splits larger
  epics into sequential changes.
- **Fast-track bypass:** bug fixes and trivial tweaks skip OpenSpec entirely —
  label `factory:fast-track` and the **Fast-Track** role implements the change,
  runs the repo's test and build commands, and opens a ready-for-review PR in
  one run. No change folder, no sub-issues, no G1/G2; the human merge (G3) is
  the only gate left. Once the PR is green — GitHub says it merges cleanly and
  no check or status failed or is still running — the orchestrator merges it
  onto the integration branch, right after the run or on a later reconciler
  sweep, and says so on the issue. A red or conflicting PR is held and said on
  the issue once. A repo turns this off with `"fast_track_merge": false` in
  `.github/factory-release.json`. The issue is **closed** once its PR is on the
  integration branch, whoever merged it (GitHub would close it only on a merge
  into the default branch, which this lane's PR is not), with a note that it
  reaches production with the next promotion PR. The role sizes the issue before writing any code and
  hands it back to the normal pipeline — removing the label, saying why — when
  it needs a migration, a new dependency, a new public contract, or a design
  decision worth arguing separately. Its PR is based on the integration branch
  (§6a) — merging it puts the change on staging, not in production; the
  promotion PR still carries it to the default branch. `factory:expedite`
  (§4a) is refused on a fast-track issue: this lane has no pre-G3 gate to
  waive, so the two labels never sit together.
- **Commands (OpenSpec v1.7 core profile):** `/opsx:explore`, `/opsx:propose`,
  `/opsx:apply`, `/opsx:update`, `/opsx:sync`, `/opsx:archive`.
- **System tests (§4b):** where they are enabled, a change folder also carries
  `system-tests/test-plan.md` and `system-tests/test-data.md`, written by the
  Test Planner from the approved spec. The **`factory` workflow schema**
  (`templates/openspec/schemas/factory/`) declares them to OpenSpec: copy it to
  `openspec/schemas/factory/` and set `schema: factory` in
  `openspec/config.yaml`. Optional — the role writes the same files without it.
- **Archive:** only the Ops Monitor archives, and only after production soak
  passes. Durable requirements accumulate in `openspec/specs/`, and
  `system-tests/` archives with its change.
- **Telemetry:** disabled — set `OPENSPEC_TELEMETRY=0` in agent environments.

## 6. Branching and PRs

- Epic branch (only with `epics: true`, §6b): `factory/epic-<epic-issue>`,
  cut from the repo's default branch at intake. It is the epic's home: every
  spec, design and task PR of that epic merges into it first.
- Spec branch: `factory/<epic-issue>-spec`; shared plan+design branch:
  `factory/<epic-issue>-design` (carries `tasks.md` + `design.md` in the
  epic's repo; `design.md` only in sibling repos). Both are cut from the
  branch they target: the epic branch with `epics: true`, else the
  **integration branch**, else (`required: false`) the default branch.
- Profile branch: `factory/profile`, cut from the root of wherever the stages
  read — the default branch with `epics: true`, the integration branch with
  `epics: false` (§6). It has no epic and never bases on an epic branch.
- Task branches: `factory/<task-issue-number>-<slug>` cut from the epic
  branch (§6b) when the epic has one, else from the repo's **integration
  branch** (§6a) — cutting from the default branch produces a diff against a
  base that is missing everything already merged ahead of it.
- One task = one PR. PR body links its task issue (`Closes #N`) and the change
  folder, and notes any deviation from `design.md`.
- Draft PR until the Reviewer marks it ready. CI must be green before
  `factory:ready-to-ship`. CI means the repo's GitHub Actions checks, or the
  `factory/tests` status where the factory is the CI (§6c).

### Where PRs merge (base branches)

With `epics: true` (§6b), for every epic-pipeline PR:

- **Document PRs (spec, plan+design):** into the **epic branch**. Gate G1/G2
  approval squash-merges them there, so the approved change folder lives on
  the epic branch — where every later stage of that epic reads it — and
  reaches the default branch with the code, via staging, in the promotion
  merge. Documents and code travel as one unit.
- **Task PRs:** into the **epic branch**, merged by the Release Manager in
  dependency order (§6b). A task PR based on the default or integration
  branch is a blocking review finding.
- **Integration PR:** one epic-branch → integration-branch PR per repo, opened
  and merged by the Release Manager once the epic is complete and green on its
  branch. Merging it puts the whole epic on staging — the release train
  assembling.
- **Production promotion (gate G3):** unchanged — one
  integration → default-branch PR per repo, merged by a human.

Under `epics: false` (and always, for the PR kinds below):

- **Implementation PRs — task PRs and fast-lane PRs alike:** into the repo's
  **integration branch** (§6a), never the default branch. Merging there
  auto-deploys the staging environment — that's the release train assembling,
  and the change being proved before anyone is asked to ship it. Fast-lane
  PRs take this route under either policy: the fast lane has no epic and no
  epic branch.
- **Production promotion (gate G3):** one integration → default-branch PR per
  repo, merged by a human in the Release Manager's posted order. That merge is
  the production deploy, and it is the **only** kind of PR that ever targets
  the default branch.
- **Document PRs (spec, plan+design) under `epics: false`:** into the repo's
  **integration branch**.
  Gates G1 and G2 are their review, and the merge lands one branch below
  production like everything else. They deploy nothing — the deploy workflows
  `paths-ignore` the factory/document paths (`openspec/**`, `docs/**`,
  `FACTORY.md`, `.claude/**`, factory workflow files) — so this costs a
  staging deploy nothing; what it buys is that **no artifact of any kind
  reaches the default branch except through a promotion PR**.

  This works because the read moves with the write: every stage of a
  no-epic-branch epic checks out the integration branch (§6a), the same way
  every stage of an epic-branch epic checks out the epic branch (§6b).
  Documents live where the stages read. That is the whole rule — and it is
  why the profile's answer differs by policy rather than matching this one:
  see the next bullet.

  Only `required: false` — a repo with no integration branch at all — keeps
  document PRs on the default branch, because there is nowhere else to put
  them.
- **The profile PR** (`.factory/profile.json`) has no epic, and it is repo
  *configuration* rather than epic content — so it goes to **the root of
  wherever the stages read**, which is not the same branch under both
  policies:
  - `epics: true` → the **default branch**, because epic branches are cut
    from it (§6b). Sending the profile to the integration branch instead
    would reach no epic branch until gate GS, long after the roles that read
    it have run.
  - `epics: false` → the **integration branch**, because that is what the
    roles check out directly.
  - `required: false` → the default branch.

  It never goes to an epic branch. It is repo-wide, and one epic's branch is
  the one place a repo-wide fact cannot live: with several epics in flight the
  Profiler would have to pick one, the others would keep the stale profile,
  and the branch is deleted at archive (§6b) — taking the change with it if
  that epic never ships.
- During the pre-merge pilot, all PRs base on the factory development branch
  instead.

## 6a. The integration branch (staging first, always)

**Nothing the factory writes reaches the default branch without being merged
to, and proved on, an integration branch first.** That branch is the org's —
`staging`, `develop`, `qa`, `integration`, whatever the estate already calls
it. The name is arbitrary; the step is not.

**Level with the default branch first.** Before the Release Manager puts an
epic on the integration branch (phase 1b, step 6), it merges the default
branch into the integration branch, so anything a person merged straight to
the default branch — a CI change, a hotfix — is on staging before the epic
is, and the promotion PR carries only what the train brought.

The policy lives in `.github/factory-branches.json`, copied from
`templates/factory-branches.json` and **identical across the estate** — it is
an org decision, not a per-repo one:

```json
{ "staging": "staging", "required": true, "auto_create": true, "epics": true }
```

| Key | Meaning |
|---|---|
| `staging` | The org's integration branch name. Absent file ⇒ `"staging"` |
| `required` | `true` (default): an implementation PR may never be based on the default branch. `false`: the pre-policy fallback — integration where a profile names one, default branch elsewhere |
| `auto_create` | `true` (default): the branch is cut from the default branch the first time it is needed, so adopting the policy costs no manual setup. `false`: a missing branch blocks the run instead |
| `epics` | `true`: every epic gets a dedicated `factory/epic-<n>` branch that all of its artifacts merge into first (§6b). `false` (the default, and the absent-file/absent-key value): the pre-epic behaviour above |

**Resolving the branch for a repo,** which the implementer, fast-track,
reviewer, qa and release roles all do at step 0a:

1. The repo's `.factory/profile.json` `branches.staging`, when that is a
   non-null string. This overrides **the name only** — for a repo whose branch
   is genuinely called something else — never whether the step runs.
2. Otherwise the policy file's `staging`.
3. Otherwise `"staging"`.

Two sources, no ambiguity: the policy file says *whether* and *what the org
calls it*; the profile says *what this repo calls it* when that differs.

**Where a stage reads the change folder.** Documents live where the stages
read (§6), so every post-intake stage — planner, architect, dispatch,
implementer, reviewer, qa, release, ops — checks out the **first of these
branches that actually carries the epic's `openspec/changes/<epic>-*/`**:

1. the epic branch `factory/epic-<epic>`, when the policy sets `epics: true`;
2. the integration branch;
3. the default branch.

It is "the first branch that has it", not "the branch the policy names", and
the difference is load-bearing exactly once: an epic whose documents merged to
the default branch under an older routing still has its folder there. Reading
only the policy's branch would hand that epic an empty checkout and fail it
for a reason that has nothing to do with the work. Artifacts are
authoritative (§8) — where the folder is, is an observable fact, so observe
it.

**What it buys.** Every change is deployed and health-checked on staging
before a human is asked to approve anything, so gate G3 stops being a judgement
about a diff and becomes a decision about a build that already ran. A broken
change is caught on a branch the factory may write to, and fixed there, instead
of on the branch it may not. And an epic's PRs land as one train: the whole set
is integrated and green together, or none of it is promoted.

**Merged is not deployed.** A repo whose production deploy posts a commit status
on the commit it deployed names that status as `production_status` in its
`.github/factory-branches.json`. An epic then stays at `factory:in-staging`
after the promotion merge until that status is green in every such repo it
ships from. A failed deploy, or one with no result 45 minutes after the merge
(cancelled before it started, say), is reported on the epic once. Deploying
again moves the epic on. A repo without the key counts as shipped on the merge.

**No integration branch.** A repo with `required: false` and no
`branches.staging` in its profile promotes the epic branch, or an epic's last
task PR, straight to the default branch. That PR is a promotion like any other
when its title is `release(<epics>): …`: its merge is gate G3 and moves the
epic to `factory:deployed`. The reconcile sweep also moves an epic whose
promotion PR merged after it reached `factory:in-staging` and went unnoticed.

**The cost, stated plainly.** The integration branch is a real branch that
drifts from the default branch between releases. When a promotion PR conflicts,
the fix is to merge the default branch *into* integration and re-verify staging
— never to rewrite integration's history and never to resolve it on the default
branch side. Long-lived integration branches rot if releases are rare; promote
often.

## 6b. The epic branch (each epic isolated, testable on its own)

With `epics: true` in the policy file (§6a), each epic gets **one branch that
holds everything the epic produces**: `factory/epic-<epic-issue-number>`, cut
from the repo's **default branch** the first time the epic needs it — at
intake, before the spec PR opens (creating it when it already exists is a
no-op). For a cross-repo epic the number is the epic issue's number in the
coordination repo, so the branch name is identical in every affected repo.

**What routes through it.** The spec PR, the plan+design PR and every task PR
of the epic base on the epic branch (§6); every post-intake stage of the epic
— planner, architect, implementer, reviewer, qa, release phase 1, ops — checks
out the epic branch, because the approved change folder lives there and
nowhere else until promotion. The Release Manager assembles the epic's task
PRs onto it in dependency order, verifying after each merge (and against a
per-epic preview environment when the repo profile defines one). Tasks merged
and green there carry `factory:on-epic` (§3).

**Why cut from the default branch, not staging.** Cutting from staging would
leak every other in-flight epic into this epic's test surface. Cut from the
released baseline, each epic is provable on its own; the reconciliation with
staging is paid exactly once, at the integration PR. To keep parallel epics
from rotting, after any promotion PR merges, the default branch is merged
*into* every live epic branch (a merge, never a rebase — epic branch history
is never rewritten). A refresh conflict marks the epic `factory:blocked` with
the conflicting files named; it is resolved on the epic branch, never
silently.

**Leaving the epic branch.** When every task is `factory:on-epic` and the
epic branch's full suite is green, the epic goes to `factory:epic-ready` and
waits: this is **gate GS** (§4), the one human decision between an assembled
epic and staging. On approval the Release Manager merges the integration
branch into the epic branch (re-verifying if they diverged), then opens and
merges **one integration PR per repo** — head the epic branch, base the
integration branch, a merge commit so task history and a single-revert
demotion path survive. That merge is the release train assembling; from there
§6a applies unchanged: staging verification, then the human-merged promotion
PR at gate G3. If staging goes red and the diagnosis lands on this epic, its
integration merge commit is reverted and the epic returns to
`factory:on-epic` — one epic demoted, not the estate — and re-arms GS when it
is repaired and assembled again.

**Lifecycle end.** The epic branch is deleted by the Ops Monitor at archive
time — after the promotion PR carrying the epic has merged (or the epic issue
closes unshipped) — never earlier.

**Adoption and the flip.** An epic is on epic-branch routing when
`epics: true` **and** it has not been dispatched yet — that is, until gate G2
releases its tasks. Flipping the key is therefore safe at any moment: any
epic still short of G2 is adopted at its next gate approval, which creates
`factory/epic-<n>` (cut from the default branch, so it carries whatever the
epic has already merged there) and retargets any open document PR onto it —
a retarget keeps the PR, its reviews and its head branch.

Adoption does **not** depend on a document PR still being open. Either gate
can be reached by a human merging the document themselves, which is a route
this factory offers in as many words (§4); hanging adoption off an open PR
meant that route left the epic on default-branch routing for the rest of its
life, and its task PRs then based on the integration branch. The branch is
ensured at the gate whether or not there is anything left to retarget.

**Every affected repo, not only the epic's own.** For a cross-repo epic (§7)
the engine makes sure of `factory/epic-<n>` in each sibling repo the epic
touches — one with a design PR for it, or a `task(<n>)` whose `Part of
<owner>/<repo>#<n>` names it — and whose own policy sets `epics: true`. It does
so at gate G2, where nothing is dispatched yet, and moves a sibling design PR
onto the branch before merging it. It checks again each time the Dispatcher
runs, which covers a G2 closed by hand-applying `factory:design-approved`, but
there it cuts the branch only while no task of the epic in that repo has gone
past `factory:ready`. The Architect is told to cut it too, but a repo with
tasks and no design of its own was missed: on 6 Dec 2026 one sibling had no
epic branch, its task PR went to the integration branch, which merges only at
gate GS, and GS waited for that task to be on its epic branch.

An epic **past G2** finishes on the routing it started with: its tasks are
already dispatched and some may have merged onto the integration branch, so a
fresh epic branch cut from the default branch would not carry them. The same
rule runs in reverse on a flip back to `false`.

**Writability.** Epic branches, like the integration branch, are
agent-writable (§8a); only the default branch is human-only. The fast lane is
unaffected: `factory:fast-track` changes have no epic and keep basing on the
integration branch.

## 6c. The factory as CI (no GitHub Actions)

A repo can prove its PRs without GitHub Actions. This helps when Actions
cannot run (a billing hold or spending limit stops every job before its first
step) or when the minutes cost too much. It needs the orchestrator engine
(§2e). Set `ci` in `.github/factory-orchestrator.json`:

| `ci` | What counts as CI on a task PR |
|---|---|
| `"actions"` (default; also: absent or unknown) | The repo's GitHub Actions checks |
| `"factory"` | QA's own test run in the factory's workspace, published as the `factory/tests` commit status |

With `"factory"`:

- **QA** runs `commands.test` and `commands.build` as it always does. That
  run is the CI. QA does not wait for Actions checks, and a job that never
  started does not block the PR.
- **The orchestrator**, not the agent, posts `factory/tests` on the PR's
  head commit after each QA run. It reads the task's state after the run:
  `factory:ready-to-ship` is green, a return to `factory:ready` is red, and
  no verdict (blocked, or a failed run) posts nothing. The status links to
  the run, which holds the test output.
- **The Release Manager** reads `factory/tests` where §6 says "CI green".
- **Branch protection** can require `factory/tests` in place of the Actions
  check names.
- **The GitHub App needs "Commit statuses: Read and write".** Without it the
  status is refused, the refusal is logged, and the run still succeeds.

What changes is who runs the tests, not whether they run. Under Actions, a
clean runner checks the agent's claim. Here the factory's workspace and QA's
verdict are the evidence, so the run log is what a reviewer reads to check
it.

## 7. Cross-repo epics

- The epic issue lives in the **coordination repo**, with sub-issues in each
  affected repo and an OpenSpec change folder in each affected repo.
- Dependency links are machine-readable body markers, one per line: `Blocked
  by #N` inside a repo, `Blocked by <owner>/<repo>#N` across repos; a
  sub-issue in a sibling repo names its epic with `Part of
  <owner>/<repo>#<epic>`. The Dispatcher and the Console both parse exactly
  these forms, so prose mentions of an issue never create an edge.
- The Architect keeps one shared API contract snippet **identical** across the
  repos' `design.md` files.
- A sub-issue closing re-dispatches its epic **in the epic's own repo**, read
  from that `Part of <owner>/<repo>#<epic>` marker — the task's title
  (`task(<epic>)`) gives the number, the marker gives the repo, and the title
  wins when the two disagree. The Actions engine needs
  `FACTORY_CROSS_REPO_TOKEN` to reach out of its own repository; without it
  the closing task gets a comment naming the epic and the dispatch to run
  over there, rather than a silent stop. The orchestrator engine acts for
  every repo it is installed on and needs nothing extra.
- Merge order is enforced by sub-issue dependencies and derived from the
  profiles' `estate_role`: **schema/data-model change → the repo that owns the
  contract → the repos that consume it**. Every intermediate merge must be
  releasable.
- The Release Manager treats the epic's PR set as one release train: with
  `epics: true`, every repo's `factory/epic-<n>` branch (same name in each
  affected repo, §6b) is complete and green before any repo's integration PR
  merges, and integration merges follow the contract-first order above; then
  every repo's piece is green on its integration branch (§6a) before any
  promotion PR is opened, and nothing is promoted to production until the
  whole train is. One repo red on staging holds the others on staging with it
  — that is cheap; a half-promoted estate is not.

## 8a. Protected-branch enforcement (no GitHub branch protection required)

Because branch protection needs a paid GitHub plan for private repos, the
factory enforces gate G3 itself, in three layers:

1. **PreToolUse hook** — `hooks/protect-branches.py`, shipped and wired by the
   plugin, blocks any agent `git push` whose destination is `main`/`master`
   (all refspec forms, force pushes, deletes, and bare `git push` while checked
   out on a protected branch), and any GitHub MCP write tool targeting those
   branches.
2. **Permission deny list** — `.claude/settings.json` **in the consuming repo**
   (a plugin cannot ship a permissions block) denies
   `mcp__github__merge_pull_request` and `mcp__github__enable_pr_auto_merge`,
   so agent sessions cannot merge PRs at all. **Humans merge via the GitHub
   UI**; that click is gate G3.
3. **Detection workflow** — `.github/workflows/factory-branch-guard.yml`
   fails and opens a `factory:incident` issue if a commit lands on `main`
   without an associated pull request.

The epic branches (§6b) remain agent-pushable, so the Release Manager can
assemble an epic autonomously. Production (`main`) is human-only.

The integration branch (§6a) is writable only behind a person's approval. The
orchestrator passes the hook to every run with `--settings`, because the image
does not install the plugin, and tells it whether this run may touch the
integration branch: only a Release Manager run on an epic at
`factory:epic-ready` (gate GS), or one a person started on a repo with no epic
branch. Any other write is refused, including `gh pr merge` and `gh api` merge
calls, except creating the branch when it does not exist yet. The hook is a
strong guard, not a wall, since an agent holds a token: the engine also reads
the branch before and after each run, and says so on the issue if it moved
without that approval. Under the Actions engine the integration branch stays
agent-writable.

Layer 3 also checks *where* a commit on `main` came from: a merge whose PR head
was not the integration branch (and whose diff is not documents-only) is
reported on the incident issue as a change that skipped staging. An epic
branch merged straight to `main` is exactly that case — epic branches reach
`main` only through the integration branch (§6b). It is a detection, not a
block — a human may always merge whatever they judge necessary — but it is
never silent.

The **documents-only allowance is a legacy tolerance, not a description of
normal routing**. Since §6 sends documents through the integration branch as
well, nothing the factory does should reach `main` outside a promotion PR. It
stays only because epics that started on the older routing still have
documents to land, and a false incident on every one of those would teach
people to ignore the guard. Tighten it once the estate has no pre-flip epics
left.

If the repos later move to a plan with branch protection/rulesets, turn them
on and this section becomes defence-in-depth rather than the primary control.

## 8. Guardrails

- Max **2 automatic rework rounds** per stage; then `factory:blocked` and a
  human is pinged. Rounds count from the newest human reply to a block. An
  `Approved` that starts a round the Reviewer asked for does not restart the
  count. When each round's findings are new, the Reviewer's block asks
  whether to take the growing part out into its own task
  (`commands/reviewer.md`, Rounds and scope).
- Agents re-read GitHub state and the change folder at the start of every run;
  sessions are disposable, artifacts are authoritative.
- Every agent-posted issue/PR comment ends with the literal marker line
  `<!-- factory-agent -->` (invisible when rendered) so comment-triggered
  automation can tell agent comments from human replies.
- No secrets in issues, OpenSpec artifacts or PRs.
- Reviewer security checklist: authz on new endpoints, parameterised SQL,
  input validation (Pydantic / class-validator), dependency diff, duplication
  check (extend existing code rather than duplicating it).

## 9. One-time setup (per repo)

1. **Issue template** — copy `templates/ISSUE_TEMPLATE/factory-requirement.yml`
   to `.github/ISSUE_TEMPLATE/factory-requirement.yml`, editing the "Affected
   repositories" checkboxes to match your estate. This is the intake entry
   point (§10); the `factory:intake` label it applies only starts the pipeline
   once the labels step below has run. Copy
   `templates/ISSUE_TEMPLATE/factory-bug.yml` beside it to let testers file
   bug reports against an epic from the same menu (§4c).
2. **Labels** — `GITHUB_TOKEN=... bash scripts/setup-labels.sh <owner> <repo...>`
   creates the 32 `factory:*` labels (§3). Run it once per repo, and again
   after a factory upgrade that adds labels — the four `factory:bug*` labels
   are the newest (§4c).
3. **Secrets** — add `ANTHROPIC_API_KEY` *or* `CLAUDE_CODE_OAUTH_TOKEN` as a
   **repository** secret (Settings → Secrets and variables → Actions). The
   Actions engine needs it; a repo on the orchestrator does not, because
   each person saves their own subscription token in Compass (§2e).
   Environment secrets do *not* reach jobs that don't declare `environment:`,
   which is a common first-run failure. Add `FACTORY_CROSS_REPO_TOKEN` too if
   the estate has more than one repo (§2a).
4. **OpenSpec** — `npx -y @fission-ai/openspec@latest init --tools claude`
   (needs Node 20.19+). This installs the `/opsx:*` commands and their skills;
   the factory depends on them but does not vendor them.
5. **Profile** — `.factory/profile.json` (§2c). Easiest path: file an issue
   labelled `factory:profile` (the Compass does this for you) and the
   **Profiler** drafts it from the code in your own runner, then opens a PR for
   you to check and merge. To write it by hand instead, start from
   `templates/profile.example.json` and validate against
   `templates/profile.schema.json`. Either way the contents are yours: the
   Profiler proposes, a human merges.
6. **Releases (optional)** — copy `templates/factory-release.json` to
   `.github/factory-release.json` to gate intake behind milestones (§2d), and
   add a `release_scope` list to `.github/factory-approvers.json`. Leave the
   file out to keep the original behaviour.
6a. **Integration branch and epic branches** — copy
   `templates/factory-branches.json` to `.github/factory-branches.json` and
   set `staging` to whatever your org calls its integration/test branch. Copy
   the *same* file into every repo in the estate: this is one org decision.
   Omitting the file is not opting out — the defaults (`staging`, required,
   auto-created, no epic branches) apply either way; to opt out of staging,
   ship the file with `"required": false`. The template ships with
   `"epics": true`, giving every epic its own `factory/epic-<n>` branch
   (§6b); drop the key (or set `false`) for the pre-epic behaviour. Flipping
   `epics` later is safe at any moment: an epic only follows the new value
   while none of its gate documents has merged (§6b). Neither branch needs
   manual setup while `auto_create` is on (§6a).
6b. **System tests (optional)** — copy `templates/factory-testing.json` to
   `.github/factory-testing.json` to turn on the Test Planner, the
   `test(<epic>)` cases and gate GS's test accounting (§4b). Add a `testers`
   list to `.github/factory-approvers.json` (it falls back to
   `implementation`), and `testplanner` to `.github/factory-models.json` (a
   missing role already falls back to `claude-sonnet-5`). To let OpenSpec
   track the two new artifacts, also copy `templates/openspec/schemas/factory/`
   to `openspec/schemas/factory/` and set `schema: factory` in
   `openspec/config.yaml` — optional, and independent of the pipeline.
   Epics already past gate G2 adopt system tests one at a time, with a
   `Plan tests` comment (§4b). The same file turns on **bug reports** (§4c):
   `bug_reports` follows `system_tests` unless you set it, so testers can
   raise what no case predicted as soon as the cases exist — and a repo that
   wants only that sets `"system_tests": false, "bug_reports": true`.
7. **Install the factory** — §10.
8. Protected-branch enforcement is factory-side (§8a) — nothing to configure on
   GitHub. If you later move to a plan with branch protection or rulesets, turn
   them on as well: require 1 approval and green CI on `main`, and green CI on
   the integration branch. Do **not** protect the integration branch against
   the factory itself — the Release Manager has to be able to merge onto it,
   and that is the whole staging step (§6a).

## 10. How the factory is distributed

The factory is one repository consumed two ways, because GitHub only runs
workflow files that physically exist in the repo being built — a Claude Code
plugin cannot deliver them.

| Channel | Delivers | Mechanism |
|---|---|---|
| Claude Code plugin `factory` | the 13 role prompts, this handbook, the protected-branch hook | marketplace install, or `--plugin-dir` for local development |
| Reusable GitHub Actions workflows | the pipeline, the test harness, the branch guard | `uses: <owner>/claude-software-factory/.github/workflows/<file>@v1` |

Both channels serve the same files from the same tagged commit. In CI the
runner clones this repo at `factory_ref` into `RUNNER_TEMP` (deliberately
outside the workspace, so an agent's `git add` cannot sweep it into a PR) and
injects the handbook plus the role prompt into the agent's prompt directly.

### The consuming repo's whole footprint

| File | Why it can't live in the plugin |
|---|---|
| `.factory/profile.json` | It *is* the per-repo part (§2c) |
| `.github/workflows/factory-pipeline.yml` | ~15-line caller stub — GitHub only fires workflows present in the repo |
| `.github/workflows/factory-branch-guard.yml` | same |
| `.github/factory-models.json` | per-repo model tuning; read from the caller's checkout |
| `.github/factory-approvers.json` | per-repo gate approvers |
| `.github/factory-release.json` | per-repo release gating (§2d); optional — omit it and intake runs on every filed issue |
| `.github/factory-branches.json` | the org's integration-branch policy (§6a); optional — omit it and the defaults (`staging`, required, auto-created) apply |
| `.github/factory-orchestrator.json` | per-repo engine choice (§2e); optional — omit it and GitHub Actions drives the repo |
| `.github/factory-testing.json` | per-repo system-test and bug-report policy (§4b, §4c); optional — omit it and no Test Planner runs, no test case exists and `Bug` does nothing |
| `.github/ISSUE_TEMPLATE/factory-requirement.yml` | the intake entry point — GitHub only renders issue forms present in the repo being filed against |
| `.github/ISSUE_TEMPLATE/factory-bug.yml` | the bug entry point (§4c); same reason, and optional — a tester can comment `Bug` on the epic instead |
| `.claude/settings.json` | plugin `settings.json` supports only `agent` and `subagentStatusLine` — a **permissions** block cannot ship in a plugin, and the merge deny list is half of §8a |

Templates for all of these are in `templates/`. Nothing else is copied: the
pipeline body, the role prompts and the hook all stay here.

**The stubs must declare `permissions:` themselves.** A called workflow's token
is capped by the caller's, so a stub that omits the block inherits the repo
default and the run dies at startup — `startup_failure`, before any job, with
the reference itself resolving fine. The templates carry the right blocks; keep
them if you edit a stub.

### Installing the plugin

```bash
claude plugin marketplace add <owner>/claude-software-factory
claude plugin install factory@<owner>
```

Once per machine. The `extraKnownMarketplaces` / `enabledPlugins` keys in
`.claude/settings.json` declare the marketplace and record the intent, but do
**not** install on their own — verified: with only those keys and no prior
install, `/factory:*` does not load. CI needs no install at all; the reusable
workflows clone this repo directly.

### Versioning

`v1` is a **branch** that tracks the current stable major version. Consuming
repos pin it in both the `uses:` ref and the `factory_ref` input — keep the two
in sync, they sit next to each other in the stub for exactly that reason.
Releasing means fast-forwarding `v1` to a reviewed commit on `main`.

Because every repo resolves the same ref, a bad release breaks the whole estate
at once. Two mitigations, both cheap:

- Advance `v1` only after a canary repo has run the new code.
- Keep one repo pinned to `@main` as that canary.

For a stricter supply-chain posture, pin the `uses:` ref to a commit SHA. An
annotated tag works identically to the `v1` branch if you prefer immutable
release markers — `git tag v1.2.0 && git push origin v1.2.0`, then point stubs
at it.

### Local development

```bash
claude --plugin-dir /path/to/claude-software-factory   # load without installing
claude plugin validate /path/to/claude-software-factory
```

`--plugin-dir` overrides an installed copy for that session, so a change to a
role prompt can be exercised against a real repo before it is tagged.
