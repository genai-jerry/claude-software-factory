import json
import os
import stat
import subprocess
from pathlib import Path

import yaml

from factory_orchestrator.config import load_config
from factory_orchestrator.repo_cache import RepoCache
from factory_orchestrator.role_runner import (
    ALLOWED_TOOLS,
    PROMPT_BODY,
    FactorySource,
    RoleRunner,
    assemble_prompt,
    inspect_pushable_branch,
    load_test_command,
)

from .test_config import BASE

REPO_ROOT = Path(__file__).resolve().parents[2]


def make_local_factory(tmp_path: Path) -> Path:
    src = tmp_path / "factory"
    (src / "commands").mkdir(parents=True)
    (src / "FACTORY.md").write_text("# The Software Factory\nHANDBOOK BODY\n")
    (src / "commands" / "intake.md").write_text("# Intake\nROLE BODY\n")
    (src / "commands" / "fasttrack.md").write_text("# Fasttrack\nFASTTRACK BODY\n")
    return src


FACTORY_COMMIT_HOOK = """\
if [ ! -f .factory-committed ]; then
  git config user.email "factory@test"
  git config user.name "factory"
  git checkout -b factory/5-x
  echo change > observed.txt
  git add observed.txt
  git commit -qm "feat: observed change"
  touch .factory-committed
fi
"""


def make_fake_claude(tmp_path: Path, out_dir: Path, *, exit_code: int = 0,
                     sleep: float = 0, on_run: str | None = None) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    hook_line = ""
    if on_run:
        hook = tmp_path / "claude-hook.sh"
        hook.write_text(on_run)
        hook.chmod(hook.stat().st_mode | stat.S_IEXEC)
        hook_line = f'bash "{hook}"'
    script = tmp_path / "claude"
    script.write_text(f"""#!/bin/bash
# fake claude: record prompt, argv, cwd, env for assertions
out="{out_dir}"
n=$(date +%s%N)
shift  # -p: the prompt arrives on stdin, never as an argument
cat > "$out/prompt-$n.txt"
printf '%s\\n' "$@" > "$out/argv-$n.txt"
pwd > "$out/cwd-$n.txt"
echo "GH_TOKEN=$GH_TOKEN" > "$out/env-$n.txt"
echo "CLAUDE_CODE_OAUTH_TOKEN=$CLAUDE_CODE_OAUTH_TOKEN" >> "$out/env-$n.txt"
echo "ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY" >> "$out/env-$n.txt"
{hook_line}
sleep {sleep}
echo "fake transcript with $GH_TOKEN inside"
exit {exit_code}
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return script


def make_consuming_repo(tmp_path: Path, *, profile=None, extra_files=None) -> Path:
    repo = tmp_path / "origin" / "r"
    repo.mkdir(parents=True)
    (repo / "README.md").write_text("hello")
    if profile is not None:
        (repo / ".factory").mkdir(parents=True, exist_ok=True)
        (repo / ".factory" / "profile.json").write_text(json.dumps(profile))
    if extra_files:
        for rel, content in extra_files.items():
            path = repo / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    init = subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, env=env,
                          capture_output=True)
    if init.returncode != 0:
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True, env=env, capture_output=True)
    for cmd in (["git", "add", "."], ["git", "commit", "-qm", "init"]):
        subprocess.run(cmd, cwd=repo, check=True, env=env, capture_output=True)
    return repo


def make_bare_origin(work: Path, dest: Path) -> Path:
    subprocess.run(["git", "clone", "--bare", "-q", str(work), str(dest)],
                   check=True, capture_output=True,
                   env={"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0"})
    return dest


def install_fake_gh(tmp_path: Path, monkeypatch, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    script = bindir / "gh"
    script.write_text(f"""#!/bin/bash
log="{out_dir}/gh.log"
{{
  printf 'gh'
  for a in "$@"; do printf ' %q' "$a"; done
  printf '\\n'
}} >> "$log"
if [ "$1" = pr ] && [ "$2" = list ]; then
  echo '[]'
  exit 0
fi
if [ "$1" = pr ] && [ "$2" = create ]; then
  echo 'https://github.com/o/r/pull/42'
  exit 0
fi
if [ "$1" = api ]; then
  echo '[]'
  exit 0
fi
exit 0
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bindir}:{os.environ['PATH']}")


def git_branches(repo: Path) -> set[str]:
    out = subprocess.check_output(
        ["git", "branch", "--format=%(refname:short)"], cwd=repo, text=True)
    return {line.strip() for line in out.splitlines() if line.strip()}


def captured_prompts(out_dir: Path) -> list[str]:
    return [p.read_text() for p in sorted(out_dir.glob("prompt-*.txt"))]


PROFILE = {
    "repo": "r",
    "stack": "x",
    "branches": {"default": "main"},
    "commands": {"test": "echo ok"},
}


class LocalCloneRunner(RoleRunner):
    """Clone from the local fixture repo instead of github.com."""

    def __init__(self, *a, origin: Path, **kw):
        super().__init__(*a, **kw)
        self.origin = origin

    def clone_workspace(self, owner, repo, token, dest):
        subprocess.run(["git", "clone", "-q", f"file://{self.origin}", str(dest / repo)],
                       check=True, capture_output=True,
                       env={"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0"})


def build_runner(tmp_path, *, exit_code=0):
    cfg = load_config({**BASE, "ROLE_TIMEOUT_SECONDS": "60"})
    source = FactorySource(cfg, local_path=str(make_local_factory(tmp_path)))
    out_dir = tmp_path / "captured"
    claude = make_fake_claude(tmp_path, out_dir, exit_code=exit_code)
    runner = LocalCloneRunner(cfg, source, workspace_root=str(tmp_path / "ws"),
                              claude_bin=str(claude),
                              origin=make_consuming_repo(tmp_path))
    (tmp_path / "ws").mkdir(exist_ok=True)
    return cfg, runner, out_dir


def test_role_run_copies_from_the_repo_master_and_keeps_it(tmp_path):
    cfg = load_config({**BASE, "ROLE_TIMEOUT_SECONDS": "60"})
    source = FactorySource(cfg, local_path=str(make_local_factory(tmp_path)))
    out = tmp_path / "captured"
    origin = make_bare_origin(make_consuming_repo(tmp_path), tmp_path / "r.git")
    cache = RepoCache(str(tmp_path / "cache"), url_for=lambda o, r, t: str(origin),
                      env={"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0"})
    (tmp_path / "ws").mkdir()
    runner = RoleRunner(cfg, source, workspace_root=str(tmp_path / "ws"),
                        claude_bin=str(make_fake_claude(tmp_path, out)),
                        repo_cache=cache)
    for issue in (5, 6):
        outcome = runner.run(owner="o", repo="r", role="intake", issue=issue,
                             model="claude-sonnet-5", github_token="ghs_secret_token")
        assert outcome.status == "success"
    cwds = [Path(p.read_text().strip()) for p in sorted(out.glob("cwd-*.txt"))]
    assert len(cwds) == 2 and all(c.name == "r" for c in cwds)
    # each run's copy is gone; the master both copies came from is not
    assert not any(c.exists() for c in cwds)
    assert cache.master("o", "r").is_dir()


def test_prompt_longer_than_one_argument_allows_reaches_claude_whole(tmp_path):
    """Linux caps a single argv entry at 128 KiB. The handbook plus the
    Release Manager's instructions crossed it on 5 Nov 2026 and every release
    run died in execve. The prompt now travels on stdin, so size is no limit."""
    cfg, runner, out = build_runner(tmp_path)
    handbook = tmp_path / "factory" / "FACTORY.md"
    handbook.write_text("# The Software Factory\n" + ("HANDBOOK BODY " * 12_000) + "\nTHE END\n")
    assert handbook.stat().st_size > 131_072
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="claude-sonnet-5", github_token="ghs_secret_token")
    assert outcome.status == "success", outcome.error
    prompt = next(out.glob("prompt-*.txt")).read_text()
    assert len(prompt.encode()) > 131_072
    assert "THE END" in prompt and "ROLE BODY" in prompt
    argv = next(out.glob("argv-*.txt")).read_text()
    assert "HANDBOOK BODY" not in argv


def test_role_run_captures_prompt_and_cleans_workspace(tmp_path):
    cfg, runner, out = build_runner(tmp_path)
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="claude-sonnet-5", github_token="ghs_secret_token")
    assert outcome.status == "success"
    prompt = next(out.glob("prompt-*.txt")).read_text()
    assert 'the "intake" role' in prompt
    assert "HANDBOOK BODY" in prompt
    assert "===== ROLE INSTRUCTIONS (intake) =====" in prompt
    assert "ROLE BODY" in prompt
    argv = next(out.glob("argv-*.txt")).read_text()
    assert "--permission-mode\nacceptEdits" in argv
    assert ALLOWED_TOOLS in argv
    assert "--max-turns\n100" in argv
    assert "--verbose" in argv
    # ran inside its own clone of the consuming repo...
    cwd = Path(next(out.glob("cwd-*.txt")).read_text().strip())
    assert cwd.name == "r" and str(cwd).startswith(str(tmp_path / "ws"))
    # ...which is deleted afterwards
    assert not cwd.exists()
    # token reached the agent env but is redacted from the transcript
    assert "GH_TOKEN=ghs_secret_token" in next(out.glob("env-*.txt")).read_text()
    assert "ghs_secret_token" not in outcome.transcript
    assert "***" in outcome.transcript


def test_workspaces_are_isolated_per_run(tmp_path):
    cfg, runner, out = build_runner(tmp_path)
    runner.run(owner="o", repo="r", role="intake", issue=5,
               model="m", github_token="t1")
    runner.run(owner="o", repo="r", role="intake", issue=6,
               model="m", github_token="t2")
    cwds = {p.read_text().strip() for p in out.glob("cwd-*.txt")}
    assert len(cwds) == 2  # never the same checkout


def test_nonzero_exit_is_error(tmp_path):
    cfg, runner, out = build_runner(tmp_path, exit_code=3)
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="m", github_token="t")
    assert outcome.status == "error" and outcome.exit_code == 3


def test_prompt_body_matches_actions_engine():
    """The shared middle of the prompt is byte-identical to the workflow's own
    heredoc — same handbook framing, same operating rules, same cross-repo
    instructions. Only the engine-identity sentence and the triggering note
    are engine-specific."""
    wf = yaml.safe_load((REPO_ROOT / ".github" / "workflows" / "factory-pipeline.yml")
                        .read_text())
    step = next(s for s in wf["jobs"]["agent"]["steps"]
                if s.get("name") == "Run factory role (push)")
    script = step["run"]
    lines = script.splitlines()
    start = next(i for i, l in enumerate(lines) if "cat <<PROMPT" in l) + 1
    end = next(i for i, l in enumerate(lines) if l.strip() == "PROMPT" and i > start)
    heredoc = "\n".join(lines[start:end])
    # undo shell heredoc escaping and substitute the env vars the step fills in
    heredoc = (heredoc.replace("\\`", "`").replace("\\$", "$")
               .replace("${GITHUB_REPOSITORY_OWNER}", "o")
               .replace("$GITHUB_REPOSITORY", "o/r")
               .replace("$ROLE", "intake").replace("$ISSUE", "5"))
    shared_actions = heredoc[heredoc.index("The factory handbook"):
                             heredoc.index("Note on triggering")]
    ours = assemble_prompt(role="intake", repository="o/r", owner="o", issue=5,
                           handbook="H", role_instructions="R")
    shared_ours = ours[ours.index("The factory handbook"):ours.index("Note on triggering")]
    assert shared_ours == shared_actions
    # and PROMPT_BODY is exactly that shared block
    assert PROMPT_BODY.format(issue=5, owner="o") == shared_actions
    assert "one-shot session" in ours
    assert "Never background test, build, or lint" in ours


def _observer_profile(test_command):
    profile = dict(PROFILE)
    profile["commands"] = {"test": test_command}
    return profile


def build_observer_runner(tmp_path, monkeypatch, *, test_command="echo ok",
                          commit_factory_branch=True, on_run=None, exit_code=0):
    cfg = load_config({**BASE, "ROLE_TIMEOUT_SECONDS": "60"})
    source = FactorySource(cfg, local_path=str(make_local_factory(tmp_path)))
    out_dir = tmp_path / "captured"
    if on_run is None and commit_factory_branch:
        on_run = FACTORY_COMMIT_HOOK
    claude = make_fake_claude(tmp_path, out_dir, exit_code=exit_code, on_run=on_run)
    work = make_consuming_repo(tmp_path, profile=_observer_profile(test_command))
    origin = make_bare_origin(work, tmp_path / "origin.git")
    install_fake_gh(tmp_path, monkeypatch, out_dir)
    runner = LocalCloneRunner(cfg, source, workspace_root=str(tmp_path / "ws"),
                              claude_bin=str(claude), origin=origin)
    (tmp_path / "ws").mkdir(exist_ok=True)
    return cfg, runner, out_dir, origin


def test_observer_push_on_green(tmp_path, monkeypatch):
    cfg, runner, out, origin = build_observer_runner(tmp_path, monkeypatch)
    phases = []
    outcome = runner.run(owner="o", repo="r", role="fasttrack", issue=5,
                         model="m", github_token="ghs_secret_token",
                         on_phase=phases.append)
    assert outcome.status == "success"
    assert "factory/5-x" in git_branches(origin)
    gh_log = (out / "gh.log").read_text()
    assert "pr create" in gh_log
    assert "issue comment" in gh_log
    assert "factory-fast-track-done" in gh_log
    assert "https://github.com/o/r/pull/42" in gh_log
    assert "waiting for tests" in phases
    assert "pushing the branch" in phases
    cwd = Path(next(out.glob("cwd-*.txt")).read_text().strip())
    assert not cwd.exists()
    assert "ghs_secret_token" not in outcome.transcript


def test_observer_resume_on_red(tmp_path, monkeypatch):
    cfg, runner, out, origin = build_observer_runner(
        tmp_path, monkeypatch, test_command="echo boom; exit 1")
    phases = []
    outcome = runner.run(owner="o", repo="r", role="fasttrack", issue=5,
                         model="m", github_token="t", on_phase=phases.append)
    assert outcome.status == "error"
    assert outcome.error and "Tests failed" in outcome.error
    assert "factory/5-x" not in git_branches(origin)
    prompts = captured_prompts(out)
    assert len(prompts) == 3  # initial + two fix resumes
    assert "Tests failed" in prompts[1]
    assert "boom" in prompts[1]
    assert "echo boom; exit 1" in prompts[1]
    assert "waiting for tests" in phases
    assert "fixing failing tests" in phases
    assert "pushing the branch" not in phases
    assert not (out / "gh.log").exists() or "pr create" not in (out / "gh.log").read_text()
    cwd = Path(next(out.glob("cwd-*.txt")).read_text().strip())
    assert not cwd.exists()


def test_observer_skip_when_no_branch(tmp_path, monkeypatch):
    cfg, runner, out, origin = build_observer_runner(
        tmp_path, monkeypatch, commit_factory_branch=False)
    phases = []
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="m", github_token="t", on_phase=phases.append)
    assert outcome.status == "success"
    assert "factory/5-x" not in git_branches(origin)
    assert len(captured_prompts(out)) == 1
    assert "waiting for tests" not in phases
    assert "pushing the branch" not in phases
    assert not (out / "gh.log").exists()
    cwd = Path(next(out.glob("cwd-*.txt")).read_text().strip())
    assert not cwd.exists()


def test_observer_push_when_test_command_null(tmp_path, monkeypatch):
    cfg, runner, out, origin = build_observer_runner(
        tmp_path, monkeypatch, test_command=None)
    phases = []
    outcome = runner.run(owner="o", repo="r", role="fasttrack", issue=5,
                         model="m", github_token="t", on_phase=phases.append)
    assert outcome.status == "success"
    assert "factory/5-x" in git_branches(origin)
    assert "waiting for tests" not in phases
    assert "pushing the branch" in phases
    assert "pr create" in (out / "gh.log").read_text()


def test_load_test_command_and_inspect_branch(tmp_path):
    origin = make_consuming_repo(tmp_path, profile=_observer_profile("pytest -q"))
    assert load_test_command(origin) == "pytest -q"
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)],
                   check=True, capture_output=True)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path),
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
           "GIT_TERMINAL_PROMPT": "0"}
    subprocess.run(["git", "checkout", "-b", "factory/5-x"], cwd=clone, check=True,
                   env=env, capture_output=True)
    (clone / "x.txt").write_text("x")
    subprocess.run(["git", "add", "x.txt"], cwd=clone, check=True, env=env, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "x"], cwd=clone, check=True, env=env, capture_output=True)
    assert inspect_pushable_branch(clone, env) == "factory/5-x"
    subprocess.run(["git", "checkout", "main"], cwd=clone, check=True,
                   env=env, capture_output=True)
    assert inspect_pushable_branch(clone, env) is None
    null_dir = tmp_path / "null-profile"
    (null_dir / ".factory").mkdir(parents=True)
    (null_dir / ".factory" / "profile.json").write_text(
        json.dumps({"commands": {"test": None}}))
    assert load_test_command(null_dir) is None


def test_role_run_streams_output_before_exit(tmp_path):
    """on_output must see the first line while Claude is still running.

    The fake agent prints FIRST, then waits for a gate file that on_output
    creates. If we only drained stdout after exit, the wait would time out
    and the script would exit 7.
    """
    cfg = load_config({**BASE, "ROLE_TIMEOUT_SECONDS": "60"})
    source = FactorySource(cfg, local_path=str(make_local_factory(tmp_path)))
    out_dir = tmp_path / "captured"
    gate = tmp_path / "stream-gate"
    script = tmp_path / "claude"
    script.write_text(f"""#!/bin/bash
shift
cat > /dev/null
pwd > "{out_dir}/cwd-1.txt"
echo FIRST
n=0
while [ ! -f "{gate}" ] && [ "$n" -lt 40 ]; do sleep 0.05; n=$((n+1)); done
if [ ! -f "{gate}" ]; then
  echo GATE_MISSING
  exit 7
fi
echo SECOND
exit 0
""")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    out_dir.mkdir(parents=True)
    runner = LocalCloneRunner(cfg, source, workspace_root=str(tmp_path / "ws"),
                              claude_bin=str(script),
                              origin=make_consuming_repo(tmp_path))
    (tmp_path / "ws").mkdir(exist_ok=True)
    chunks: list[str] = []

    def on_output(text: str) -> None:
        chunks.append(text)
        if "FIRST" in text:
            gate.write_text("go")

    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="m", github_token="t", on_output=on_output)
    assert outcome.status == "success"
    joined = "".join(chunks)
    assert "FIRST" in joined and "SECOND" in joined
    assert "GATE_MISSING" not in joined
    assert gate.is_file()



def test_a_run_asks_for_the_json_stream_and_keeps_its_usage(tmp_path):
    cfg = load_config({**BASE, "ROLE_TIMEOUT_SECONDS": "60"})
    source = FactorySource(cfg, local_path=str(make_local_factory(tmp_path)))
    out_dir = tmp_path / "captured"
    result = json.dumps({"type": "result", "result": "All done.", "num_turns": 3,
                         "total_cost_usd": 0.12,
                         "usage": {"input_tokens": 40, "output_tokens": 9}})
    claude = make_fake_claude(tmp_path, out_dir, on_run=f"echo '{result}'\n")
    runner = LocalCloneRunner(cfg, source, workspace_root=str(tmp_path / "ws"),
                              claude_bin=str(claude), origin=make_consuming_repo(tmp_path))
    (tmp_path / "ws").mkdir(exist_ok=True)
    shown: list[str] = []
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="claude-sonnet-5", github_token="ghs_t", on_output=shown.append)
    argv = next(out_dir.glob("argv-*.txt")).read_text().split("\n")
    assert argv[argv.index("--output-format") + 1] == "stream-json"
    assert "All done.\n" in shown and "All done." in outcome.transcript
    assert '"type": "result"' not in outcome.transcript  # people read text, not JSON
    assert outcome.usage["input_tokens"] == 40 and outcome.usage["cost_usd"] == 0.12


def test_run_fetches_the_compass_images_and_names_them_in_the_prompt(tmp_path):
    import httpx
    from factory_orchestrator.attachments import ConsoleAttachments

    png = b"\x89PNG\r\n\x1a\n" + b"0" * 8

    def handler(r):
        if r.url.path == "/api/orchestrator/attachments":
            return httpx.Response(200, json={"attachments": [
                {"id": "a", "source": "work", "name": "shot.png", "mime": "image/png", "size": len(png),
                 "url": "/api/orchestrator/attachments/work/a"}]})
        return httpx.Response(200, content=png)

    cfg, runner, out = build_runner(tmp_path)
    runner.attachments = ConsoleAttachments("tok", client=httpx.Client(transport=httpx.MockTransport(handler)))
    runner.console_origin = lambda o, r: "https://console.test"
    outcome = runner.run(owner="o", repo="r", role="intake", issue=5,
                         model="claude-sonnet-5", github_token="t",
                         attachment_issues=[("o/r", 5)])
    assert outcome.status == "success"
    prompt = next(out.glob("prompt-*.txt")).read_text()
    assert "===== ATTACHMENTS =====" in prompt
    assert "The person attached 1 image to this issue." in prompt
    line = next(l for l in prompt.splitlines() if l.startswith("- ") and l.endswith("(this issue)"))
    path = Path(line[2:].rsplit("  (", 1)[0])
    # Beside the checkout, never inside it: <home>/attachments/<issue>/<name>.
    assert path.parts[-3:] == ("attachments", "5", "shot.png")
    cwd = Path(next(out.glob("cwd-*.txt")).read_text().strip())
    assert path.parent.parent.parent == cwd.parent
    assert PROMPT_BODY.format(issue=5, owner="o") in prompt  # the engine-neutral body is untouched


def test_run_goes_on_without_images_when_the_compass_is_down_or_unknown(tmp_path):
    import httpx
    from factory_orchestrator.attachments import ConsoleAttachments

    def handler(r):
        raise httpx.ConnectError("down")

    cfg, runner, out = build_runner(tmp_path)
    runner.attachments = ConsoleAttachments("tok", client=httpx.Client(transport=httpx.MockTransport(handler)))
    runner.console_origin = lambda o, r: "https://console.test"
    assert runner.run(owner="o", repo="r", role="intake", issue=5, model="m", github_token="t").status == "success"
    runner.console_origin = lambda o, r: None
    assert runner.run(owner="o", repo="r", role="intake", issue=6, model="m", github_token="t").status == "success"
    for p in out.glob("prompt-*.txt"):
        assert "===== ATTACHMENTS =====" not in p.read_text()


def _commit_factory(src: Path, handbook: str, ref: str = "v1") -> None:
    env = {"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0",
           "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
           "GIT_COMMITTER_EMAIL": "t@t"}
    (src / "FACTORY.md").write_text(handbook)
    if not (src / ".git").exists():
        subprocess.run(["git", "init", "-q", "-b", ref, str(src)], check=True, env=env)
    subprocess.run(["git", "-C", str(src), "add", "-A"], check=True, env=env)
    subprocess.run(["git", "-C", str(src), "commit", "-q", "-m", "factory"], check=True, env=env)


def test_factory_source_follows_the_ref_without_a_restart(tmp_path):
    """The deploy workflow moves v1 on every merge; a role run picks the new
    tip up without the orchestrator being redeployed."""
    src = make_local_factory(tmp_path)
    _commit_factory(src, "# The Software Factory\nFIRST\n")
    bare = make_bare_origin(src, tmp_path / "factory.git")
    cfg = load_config({**BASE, "FACTORY_REF": "v1"})
    source = FactorySource(cfg, cache_dir=str(tmp_path / "cache"), url=str(bare),
                           refresh_seconds=0)
    assert "FIRST" in source.handbook()

    _commit_factory(src, "# The Software Factory\nSECOND\n")
    subprocess.run(["git", "-C", str(src), "push", "-q", str(bare), "v1"], check=True,
                   env={"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0"})
    assert "SECOND" in source.handbook()

    # A refresh that cannot reach the origin keeps what it has.
    source.url = str(tmp_path / "gone.git")
    subprocess.run(["git", "-C", str(source.path()), "remote", "set-url", "origin", source.url],
                   check=True, env={"PATH": os.environ["PATH"]})
    assert "SECOND" in source.handbook()


def test_factory_source_fetches_at_most_once_per_interval(tmp_path):
    src = make_local_factory(tmp_path)
    _commit_factory(src, "# The Software Factory\nFIRST\n")
    bare = make_bare_origin(src, tmp_path / "factory.git")
    cfg = load_config({**BASE, "FACTORY_REF": "v1"})
    source = FactorySource(cfg, cache_dir=str(tmp_path / "cache"), url=str(bare),
                           refresh_seconds=3600)
    assert "FIRST" in source.handbook()
    _commit_factory(src, "# The Software Factory\nSECOND\n")
    subprocess.run(["git", "-C", str(src), "push", "-q", str(bare), "v1"], check=True,
                   env={"PATH": os.environ["PATH"], "GIT_TERMINAL_PROMPT": "0"})
    # Inside the interval the checkout stands; the next interval picks it up.
    assert "FIRST" in source.handbook()
    # Long ago, whatever the clock: monotonic() counts from boot, and a fresh
    # CI runner has been up for less than the interval.
    source._fetched_at = float("-inf")
    assert "SECOND" in source.handbook()


def test_fix_rounds_continue_the_conversation_that_wrote_the_code(tmp_path, monkeypatch):
    hook = FACTORY_COMMIT_HOOK + """
echo '{"type":"system","subtype":"init","session_id":"s-1"}'
echo '{"type":"assistant","message":{"content":[{"type":"text","text":"on it"}]}}'
"""
    cfg, runner, out, origin = build_observer_runner(
        tmp_path, monkeypatch, test_command="echo boom; exit 1", on_run=hook)
    runner.run(owner="o", repo="r", role="fasttrack", issue=5, model="m", github_token="t")
    argvs = [p.read_text() for p in sorted(out.glob("argv-*.txt"))]
    assert len(argvs) == 3
    assert "--resume" not in argvs[0]
    assert all("--resume\ns-1" in a for a in argvs[1:])
