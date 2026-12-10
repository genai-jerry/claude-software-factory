"""Model resolution: the repo's preference chains, probed for access.

Mirrors the Actions engine's "Resolve model" step: `.github/factory-models.json`
maps each role to a list of models in preference order; the first one the
credential can actually reach wins, each fallback is recorded as a warning,
a missing role falls back to the documented default, and an exhausted chain
fails the run with a clear error.

The probe is injectable. The default probe pings each model with the claude
CLI on the credential of the run it resolves for (the run owner's personal
subscription token, from Compass); it never holds a credential of its own.
"""

from __future__ import annotations

import hashlib
import logging
import re
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import Config, agent_path
from .github_app import RepoPort, parse_json_or_empty

log = logging.getLogger("factory-orchestrator.models")

#: The chain for a role the repo's models file does not name. It has to end
#: in something every credential can reach: `ask` (the Compass's Ask and
#: Shape) had no entry anywhere, fell to a single model the subscription
#: could not use, and every question failed with "no model accessible".
DEFAULT_CHAIN = ["claude-sonnet-5", "claude-opus-5", "claude-haiku-4-5-20251001"]
MODELS_PATH = ".github/factory-models.json"

Probe = Callable[[str], bool]


class ModelResolutionError(RuntimeError):
    pass


@dataclass
class ResolvedModel:
    model: str
    fallbacks: list[str] = field(default_factory=list)  # models probed and skipped
    #: Why each skipped model was skipped, as the probe saw it (shown on the run in Compass).
    reasons: dict[str, str] = field(default_factory=dict)


_SECRET = re.compile(r"(sk-ant-[A-Za-z0-9_\-]+|gh[pousr]_[A-Za-z0-9]+|Bearer\s+\S+)")


def probe_reason(text: str) -> str:
    """A probe failure as one short line a person can read, with anything secret-shaped masked."""
    line = next((l.strip() for l in reversed((text or "").splitlines()) if l.strip()), "")
    return _SECRET.sub("[secret]", line)[:300] or "no output"


def why_skipped(probe: Probe, model: str) -> str:
    """The probe's reason for a model, when the probe keeps one."""
    return (getattr(probe, "reasons", None) or {}).get(model) or "no reason recorded"


def chain_for(role: str, models_config: dict[str, Any]) -> list[str]:
    v = models_config.get(role, DEFAULT_CHAIN)
    if isinstance(v, str):
        return [v]
    if isinstance(v, list) and all(isinstance(x, str) for x in v) and v:
        return v
    return DEFAULT_CHAIN


def resolve_model(role: str, models_config: dict[str, Any], probe: Probe) -> ResolvedModel:
    chain = chain_for(role, models_config)
    skipped: list[str] = []
    for model in chain:
        log.info("Probing model access: %s", model)
        if probe(model):
            if skipped:
                log.warning("Model fallback for %s: %s inaccessible, using %s",
                            role, ", ".join(skipped), model)
            return ResolvedModel(model=model, fallbacks=skipped,
                                 reasons={m: why_skipped(probe, m) for m in skipped})
        log.warning("Model %s is not accessible with this credential - trying next in chain", model)
        skipped.append(model)
    raise ModelResolutionError(
        f"No model in the preference chain for '{role}' is accessible "
        f"({', '.join(chain)}) - check credentials/plan or edit {MODELS_PATH}")


def load_models_config(port: RepoPort, ref: str | None = None) -> dict[str, Any]:
    return parse_json_or_empty(port.get_file(MODELS_PATH, ref=ref))


def merged_models(repo_file: dict[str, Any], compass: dict[str, Any]) -> dict[str, Any]:
    """Compass → Models wins phase by phase; the repo's file fills the rest."""
    out = dict(repo_file)
    for role, chain in compass.items():
        if isinstance(chain, list) and chain and all(isinstance(x, str) and x for x in chain):
            out[role] = chain
    return out


PULL_PATH = "/api/orchestrator/models"


class CompassModels:
    """The chains Compass → Models sets for a repo, from the Compass that dispatched it.

    Read before each run and cached per repo for a minute. A Compass that is
    unknown, down or too old (404 on this path) sets nothing, and the repo's
    file and the default decide, as before; it never fails a run.
    """

    def __init__(self, dispatch_token: str, origin_of, *, client: httpx.Client | None = None,
                 ttl_seconds: float = 60.0, timeout: float = 10.0):
        self.dispatch_token = dispatch_token
        self.origin_of = origin_of
        self.ttl = ttl_seconds
        self.timeout = timeout
        self._client = client
        self._cache: dict[str, tuple[float, dict[str, Any]]] = {}

    def __call__(self, owner: str, repo: str) -> dict[str, Any]:
        key = f"{owner}/{repo}"
        hit = self._cache.get(key)
        if hit and time.monotonic() - hit[0] < self.ttl:
            return hit[1]
        origin = self.origin_of(owner, repo) if self.origin_of else None
        got: dict[str, Any] = {}
        if origin and self.dispatch_token:
            client = self._client or httpx.Client(timeout=self.timeout)
            try:
                r = client.get(f"{origin.rstrip('/')}{PULL_PATH}", params={"repo": key},
                               headers={"Authorization": f"Bearer {self.dispatch_token}"})
                if r.status_code < 400:
                    body = r.json() or {}
                    got = body.get("models") if isinstance(body.get("models"), dict) else {}
                elif r.status_code != 404:
                    log.warning("models: Compass %s returned %s for %s", PULL_PATH, r.status_code, key)
            except (httpx.HTTPError, ValueError) as e:
                log.warning("models: could not read Compass → Models for %s: %s", key, e)
                got = hit[1] if hit else {}
            finally:
                if self._client is None:
                    client.close()
        self._cache[key] = (time.monotonic(), got)
        return got


def no_compass_models(owner: str, repo: str) -> dict[str, Any]:
    return {}


class CliProbe:
    """One-token ping per model through the Claude CLI, on one run's credential.

    Always uses the Claude CLI, the same binary the role run uses, so factory
    aliases like ``claude-opus-5`` resolve the way Claude Code does, not
    through the Anthropic Messages API (different ids).

    The probe has no credential of its own: :meth:`bind` gives it the one
    Compass returned for the run (credentials.py), and an unbound probe
    reaches nothing. Successes are remembered per credential (a fingerprint,
    never the token) and model, since one person's plan may reach a model
    another's does not.
    """

    def __init__(self, env: dict[str, str] | None = None,
                 ok: set[tuple[str, str]] | None = None):
        self.env = dict(env or {})
        self._ok = ok if ok is not None else set()
        self.reasons: dict[str, str] = {}

    def bind(self, env: dict[str, str]) -> CliProbe:
        """This probe on `env`: the credential of the run about to start."""
        return CliProbe(env, self._ok)

    def _fingerprint(self) -> str:
        raw = "\n".join(f"{k}={v}" for k, v in sorted(self.env.items()))
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def __call__(self, model: str) -> bool:
        if not self.env:
            self.reasons[model] = "no Claude credential for this run"
            return False
        key = (self._fingerprint(), model)
        if key in self._ok:
            return True
        try:
            r = subprocess.run(
                ["claude", "-p", "Reply with exactly: OK", "--model", model,
                 "--max-turns", "1"],
                env={**self.env, "PATH": agent_path()},
                capture_output=True, timeout=120, text=True)
            ok = r.returncode == 0
            if not ok:
                # The CLI prints an API error on stdout and its own on stderr: the last line of either.
                err = probe_reason((r.stderr or '') + '\n' + (r.stdout or ''))
                self.reasons[model] = f"Claude refused it (exit {r.returncode}): {err}"
                log.warning("probe %s failed code=%s: %s", model, r.returncode, err)
        except subprocess.TimeoutExpired:
            self.reasons[model] = "Claude did not answer the check within 120 seconds"
            log.warning("probe %s timed out", model)
            ok = False
        except OSError as e:
            self.reasons[model] = f"the Claude CLI could not run: {probe_reason(str(e))}"
            log.warning("probe %s could not run: %s", model, e)
            ok = False
        # Success only: a failure is retried on the next run.
        if ok:
            self._ok.add(key)
            self.reasons.pop(model, None)
        return ok


def default_probe(cfg: Config | None = None) -> CliProbe:
    """The process's probe. Unbound: each run binds it to its own credential."""
    return CliProbe()


def bind_probe(probe: Probe, env: dict[str, str]) -> Probe:
    """`probe` on a run's credential, when it is one that takes a credential."""
    bind = getattr(probe, "bind", None)
    return bind(env) if callable(bind) else probe
