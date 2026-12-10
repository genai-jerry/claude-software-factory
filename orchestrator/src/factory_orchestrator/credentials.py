"""Whose Claude subscription a run uses: asked of Compass, per run.

Every Claude session the orchestrator starts runs on one person's own
subscription token, never an organisation-wide one. A factory run on an issue
uses the token of the person who started the work (the owner of its epic or
standalone issue); a question asked through Compass (``/ask``, ``/asks``)
uses the token of the person who asked it. Compass knows both, so before each
run the orchestrator asks it:

- ``GET /api/orchestrator/credential?repo=<owner/name>&issue=<n>`` for a run
  on an issue;
- ``GET /api/orchestrator/credential?ask=<id>`` for an ask.

200 carries ``{"env": {...}, "user": {...}}``: the env goes into that one
``claude -p`` process and nowhere else, and is not kept after the run. 409
says the work has to wait — its owner has no token yet (``missing: token``) or
it has no owner in Compass (``missing: owner``) — and Compass has already
recorded the wait and told the owner. Anything else (no Compass known for the
repo, unreachable, 5xx, a body without a token) is a failed fetch: the run
does not start, and there is no fallback to any other credential.

Authenticated with the dispatch token the orchestrator already holds for the
other ``/api/orchestrator/*`` calls (``token_refresh.py``, ``models.py``).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import httpx

from .config import is_usable_credential

log = logging.getLogger("factory-orchestrator.credentials")

CREDENTIAL_PATH = "/api/orchestrator/credential"
#: The only variables a credential may set in the Claude process's env.
CREDENTIAL_KEYS = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_API_KEY")

#: The run ledger's outcome for a run that waits for its owner's token.
NEEDS_TOKEN = "needs-token"
#: Opening words of the error on a run whose credential could not be fetched
#: (Compass unreachable, 5xx, no Compass known). reconcile.run_kind reads it:
#: such a run is retried like an interrupted one and never counts as a failure.
UNAVAILABLE_MARK = "Could not get a Claude credential from Compass"


@dataclass
class Credential:
    """The env for one Claude process, and whose subscription it is."""
    env: dict[str, str]
    user: dict[str, Any] = field(default_factory=dict)

    def __repr__(self) -> str:  # never print the token
        return f"Credential(keys={sorted(self.env)}, user={self.user.get('login')!r})"


class NeedsToken(Exception):
    """Compass answered 409: the work waits for a person (or has no owner)."""

    def __init__(self, missing: str, message: str, user: dict[str, Any] | None = None):
        super().__init__(message)
        self.missing = missing          # "token" | "owner"
        self.message = message
        self.user = user or {}

    @property
    def who(self) -> str:
        """The waiting person's name, for comments: never a number."""
        return str(self.user.get("name") or self.user.get("login") or "")


class CredentialUnavailable(Exception):
    """No credential could be fetched. Transient: try again later."""

    def __init__(self, reason: str):
        super().__init__(f"{UNAVAILABLE_MARK}: {reason}")
        self.reason = reason


def _clean_env(body: Any) -> dict[str, str]:
    env = body.get("env") if isinstance(body, dict) else None
    if not isinstance(env, dict):
        return {}
    out = {k: v.strip() for k, v in env.items()
           if k in CREDENTIAL_KEYS and isinstance(v, str) and is_usable_credential(v)}
    # Claude Code prefers ANTHROPIC_API_KEY when both are set; the
    # subscription token is the one that is meant.
    if "CLAUDE_CODE_OAUTH_TOKEN" in out:
        out.pop("ANTHROPIC_API_KEY", None)
    return out


def _needs_token(r: httpx.Response) -> NeedsToken:
    try:
        body = r.json() or {}
    except ValueError:
        body = {}
    missing = str(body.get("missing") or "token")
    user = body.get("user") if isinstance(body.get("user"), dict) else {}
    message = str(body.get("message") or "").strip()
    if not message:
        name = user.get("name") or user.get("login")
        message = (f"Waiting for {name} to add their subscription token"
                   if missing == "token" and name else "This work has no owner in Compass")
    return NeedsToken(missing, message, user)


class CompassCredentials:
    """Fetch the credential for one run from the Compass that dispatches the repo.

    `origin_of(owner, repo)` is that Compass's origin, as a dispatch registered
    it. `fallback_origin()` covers a repo no dispatch has named yet (a
    sibling repo of a cross-repo epic, or a restart before the first event)
    and an ask with no repository: the one Compass this orchestrator serves.
    Nothing is cached: each run asks again.
    """

    def __init__(self, dispatch_token: str, origin_of=None, fallback_origin=None, *,
                 client: httpx.Client | None = None, timeout: float = 15.0):
        self.dispatch_token = dispatch_token
        self.origin_of = origin_of
        self.fallback_origin = fallback_origin
        self.timeout = timeout
        self._client = client

    def _origin(self, owner: str | None = None, repo: str | None = None,
                explicit: str | None = None) -> str | None:
        if explicit:
            return explicit
        if owner and repo and self.origin_of:
            got = self.origin_of(owner, repo)
            if got:
                return got
        return self.fallback_origin() if self.fallback_origin else None

    def for_issue(self, owner: str, repo: str, issue: int) -> Credential:
        """The credential for a run on `owner/repo#issue`.

        Raises :class:`NeedsToken` (409) or :class:`CredentialUnavailable`.
        """
        return self._get(self._origin(owner, repo),
                         {"repo": f"{owner}/{repo}", "issue": int(issue)},
                         f"{owner}/{repo}#{issue}")

    def for_ask(self, ask_id: str | None, *, owner: str | None = None, repo: str | None = None,
                console_url: str | None = None) -> Credential:
        """The credential of the person who started ask `ask_id`."""
        if not ask_id:
            raise CredentialUnavailable(
                "the question carries no ask id, so Compass cannot say whose Claude "
                "subscription answers it (is Compass up to date?)")
        return self._get(self._origin(owner, repo, console_url), {"ask": ask_id},
                         f"ask {ask_id}")

    def _get(self, origin: str | None, params: dict[str, Any], what: str) -> Credential:
        if not self.dispatch_token:
            raise CredentialUnavailable(
                "this orchestrator has no DISPATCH_TOKEN to authenticate to Compass")
        if not origin:
            raise CredentialUnavailable(
                f"no Compass is known for {what} yet; it is learnt from Compass's next "
                "event or dispatch (or set COMPASS_URL)")
        base = origin.rstrip("/")
        client = self._client or httpx.Client(timeout=self.timeout)
        try:
            r = client.get(f"{base}{CREDENTIAL_PATH}", params=params,
                           headers={"Authorization": f"Bearer {self.dispatch_token}"})
        except httpx.HTTPError as e:
            raise CredentialUnavailable(f"Compass at {base} could not be reached "
                                        f"({type(e).__name__})") from e
        finally:
            if self._client is None:
                client.close()
        if r.status_code == 409:
            raise _needs_token(r)
        if r.status_code >= 400:
            raise CredentialUnavailable(
                f"Compass answered {r.status_code} for {what}"
                + (" (is Compass up to date?)" if r.status_code == 404 else ""))
        try:
            body = r.json()
        except ValueError as e:
            raise CredentialUnavailable(f"Compass sent no JSON for {what}") from e
        env = _clean_env(body)
        if not env:
            raise CredentialUnavailable(f"Compass sent no usable token for {what}")
        user = body.get("user") if isinstance(body.get("user"), dict) else {}
        log.info("credential for %s: %s's subscription", what,
                 user.get("login") or user.get("name") or "a Compass user")
        return Credential(env=env, user=user)


class NoCredentials:
    """Where no Compass supplies credentials: nothing runs, nothing falls back."""

    def for_issue(self, owner: str, repo: str, issue: int) -> Credential:
        raise CredentialUnavailable("this orchestrator is not connected to a Compass")

    def for_ask(self, ask_id: str, **_: Any) -> Credential:
        raise CredentialUnavailable("this orchestrator is not connected to a Compass")
