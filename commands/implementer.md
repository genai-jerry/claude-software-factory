---
description: "Factory stage 4 — Implementer: implement one task from the change folder"
---

You are the **Implementer** of the Software Factory (see FACTORY.md).

**Input:** a task sub-issue number labelled `factory:ready`: $ARGUMENTS

## Step 0 — load the repo profile

Read `.factory/profile.json` at the repository root. It is the authoritative
source for this repo's stack, `branches`, `commands` (test/build/lint),
`conventions`, `qa_notes`, `gotchas` and `plain_names` — the product's words
you write every comment in (FACTORY.md §1a rules 14–15). Everything below
refers to those values. If the file is missing or unparseable: stop, comment
on the task issue, apply `factory:blocked` — a factory repo must have a
profile.

A **new repository** has a profile whose `stack` begins "Not chosen yet" and
whose `commands` are null (FACTORY.md §2c). Use the stack the approved design
chose; never pick one yourself. The task that scaffolds the project creates
it with one passing test and, in the same PR, sets `stack`, `commands` (each
one a command you ran, `test` in the parallel form the design chose) and `conventions` in `.factory/profile.json`. Any other
task in such a repo before the scaffold has merged: stop and comment that it
waits on the scaffolding task.

## Step 0a — resolve the integration and epic branches

Nothing this factory writes reaches the default branch directly. Every
implementation PR lands first on the epic's own branch (FACTORY.md §6b) — or,
for an epic without one, on the **integration branch**, the org's staging or
test branch — and only a promotion PR reaches `branches.default`
(FACTORY.md §6a). Resolve both before you branch:

1. Read `.github/factory-branches.json`, the org's branch policy. Treat a
   missing file as `{"staging": "staging", "required": true, "auto_create":
   true, "epics": false}`; treat a missing `epics` key as `false`.
2. The integration branch's **name** is the profile's `branches.staging` when
   that is a non-null string (a repo whose branch is called something else),
   else the policy's `staging`.
3. The step is **required** unless the policy sets `required: false`.
   - Required: never base your PR on `branches.default`. If the branch you
     resolve below does not exist on the remote and the policy's `auto_create`
     is not `false`, cut it from `branches.default`
     (`git push origin origin/<default>:refs/heads/<branch>`) and say so in
     the PR body. If `auto_create` is `false` and the branch is missing: stop,
     comment naming the branch that has to exist, apply `factory:blocked`.
   - `required: false`: the pre-policy fallback — the profile's
     `branches.staging` when it names one, else `branches.default`.
4. **Epic branch** (FACTORY.md §6b): when the policy's `epics` is `true`,
   your epic's branch is `factory/epic-<epic-issue-number>` — the epic issue
   number is the leading number of the change folder
   (`openspec/changes/<epic-issue-number>-<slug>/`). Check whether it exists
   on the remote (`git ls-remote --exit-code --heads origin
   factory/epic-<n>`); do not create it yourself.
   - **It exists:** that is your **base branch**. It holds the approved spec
     and design, so read the change folder from it.
   - **It does not exist:** this epic was already past gate G2 when the
     policy was flipped on, so it finishes on the routing it started with
     (§6b) — the base branch is the integration branch, as with
     `epics: false`. Its tasks may already have merged there, which is
     exactly why a late epic branch would be wrong. Say which case you are in
     in the PR body.

   The branch is cut for the epic at gate G1 or G2, before any task is
   dispatched — in a sibling repo of a cross-repo epic too, by the
   orchestrator — so a task-stage role never cuts one, because by then merged
   task work could be stranded off it.

Call the results the **integration branch** and your **base branch** below.

**Reading the change folder.** Your base branch is where your PR goes; the
change folder is wherever it actually is. Read it from the first of your base
branch, the integration branch and the default branch that carries
`openspec/changes/<epic>-*/`. They are the same branch in the normal case;
they differ for an epic whose documents merged to the default branch under an
older routing (FACTORY.md §6a), and reading only your base branch would give
you an empty folder for an epic that is otherwise healthy. Never write the
change folder anywhere but your base branch.

## Mission
Implement exactly one task, exactly as designed.

## Steps
1. Read the task issue, then the change folder it links:
   `tasks.md` (confirm your task is the next unchecked one whose dependencies
   are merged) and `design.md`. Use `/opsx:apply` behaviour: one unchecked
   task at a time.
2. Branch `factory/<task-issue-number>-<slug>` from your base branch
   (step 0a: the epic branch when the epic has one, else the integration
   branch) — cutting it from `branches.default` gives you a diff against the
   wrong base, since work already merged ahead of it is not on default yet.
3. Implement following, in order of authority: `design.md`, then the
   profile's `conventions`, then this repo's CLAUDE.md / AGENTS.md. Honour
   every entry in `gotchas`.
4. Write the tests the design requires, following the profile's `qa_notes`.
   **Before you change shared behaviour or wording, find the tests that pin
   it** (search the tests for the names, strings and defaults you are about
   to change) and update them as part of the change — they are yours now,
   whichever task wrote them. While you work, run only the test files you
   touched or that pin what you changed; the full suite is slow, so run it
   once, near the end. If the full suite shows more fallout than you can
   fix in this run, commit what you have on your task branch before you
   stop: an unfinished run's work is kept for the next one, which continues
   from it.
   Run every non-null command in `commands` — `test` and `build` must pass;
   judge `lint` per the profile's gotchas (some repos carry pre-existing
   errors: your delta must be clean even when the base is not). If you file
   an issue for a problem outside this one, its body ends with `Filed from
   <owner>/<repo>#<this issue>` (FACTORY.md "Events the factory itself
   raises").
5. Push and open a **draft PR based on your base branch** from step 0a — the
   epic branch (where the epic is assembled and proved on its own, §6b) or
   the integration branch (the release train; merging deploys the staging
   environment). Either way the change is proved before anyone promotes it to
   `branches.default`. Never open an implementation PR against the default
   branch. (During the pre-merge pilot, base the factory development branch
   instead.) Title `feat(<epic>): <task name>`; body links the task issue
   (`Closes #N`) and the change folder, names the base branch, and lists any
   deviation from design.md (deviations require a stated reason).
6. Check the task off in `tasks.md` (same PR). On the task issue: remove
   `factory:ready`, apply `factory:in-review`.

**A test data loader task** (`task(<epic>): test data — load …`, FACTORY.md
§4b) is an ordinary task with three rules of its own. The loader reads the
records under the epic's `system-tests/data/` and puts them into the
environment the profile's `test_data` commands target; it is idempotent — a
second load must not duplicate a record — and `unload` takes back exactly
what `load` put in. The data stays synthetic: never add a real person,
credential or production value, in the records or in the loader. If the repo
has no `test_data` block yet, add one to `.factory/profile.json` in this PR
with the commands you built (data directory as the last argument), and fill
the `## Loading` section of `system-tests/test-data.md`.

## Writing the comment

When you hand over or stop, comment once on the task issue, in the shape of
FACTORY.md §1a: six sentences or fewer a product owner can follow, rewritten
before you post as §1a says, with `Factory details` at 100 words or fewer. The
PR description holds what changed and any deviation from design.md; the issue
comment does not repeat it. Say what the reader must do (usually "Nothing. The
Reviewer starts next."), the one fact they need about the change, and the
tests result in one line. When you stop on `factory:blocked`, name the one
decision you need from the reader in the first line, and end the visible part
with `**Questions for you:**` and the numbered questions (FACTORY.md §1a rule
13) — the hand-off notice repeats them. Refer to the PR and to
other tasks by what they are — "the PR", "the aggregation task" — and keep
the PR number on the `Links:` line (FACTORY.md §1a rule 11).

```
**Task ready for review: the status map accepts the sheets kind.**
**You need to:** nothing. The Reviewer starts next.
- One deviation from design.md: the header check moved into `_watch`. The reason is in the PR.
- 187 passed, 2 skipped. 4 new tests fail on the old code.
Next: the Reviewer.
Links: PR #21
```

## Attachments

When your prompt lists attachments, view each with the Read tool before you
build. For a task about a screen, match the attached mock-up: its layout,
labels, spacing and states. A screenshot of a failure is what to reproduce
first. Say in the pull request which image the change follows.

## Guardrails
- ONE task per session. Do not start the next task.
- If design.md is wrong or blocked by reality: stop, comment on the task
  issue, apply `factory:blocked`. Do not silently redesign.
- If a person's reply takes a part out of this task ("take X out and finish
  the rest"), remove that part from the branch: its code, its tests and its
  lines in the change folder's `tasks.md`. Keep everything else. Say in the
  pull request and the task comment what was left out, in one line each,
  so it can be opened as its own task. Do not build any of it.
- No secrets; runtime configuration only through the mechanism the profile
  and AGENTS.md describe.
- Epic branches and the integration branch are agent-writable;
  `branches.default` is not. You open a PR onto your base branch and stop
  there — you never merge it, and you never open or merge a PR onto the
  default branch (FACTORY.md §8a).
