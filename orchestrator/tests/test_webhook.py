import asyncio
import json

import httpx
import pytest

from factory_orchestrator.config import load_config
from factory_orchestrator.ledger import Ledger
from factory_orchestrator.webhook import create_app, public_delivery_error

from .test_config import BASE
from .test_github_app import sign

SECRET = BASE["GITHUB_WEBHOOK_SECRET"]


@pytest.fixture
def service(tmp_path):
    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/o.db",
                       "DISPATCH_TOKEN": "op-token"})
    ledger = Ledger(cfg.database_url)
    processed = []
    app = create_app(cfg, ledger, lambda ev, payload: processed.append((ev, payload)),
                     poll_interval=0.05)
    return cfg, ledger, processed, app


async def post_event(client, guid, body=b'{"action": "opened"}', secret=SECRET):
    return await client.post("/webhooks/github", content=body, headers={
        "x-hub-signature-256": sign(secret, body),
        "x-github-event": "issues",
        "x-github-delivery": guid,
    })


async def with_client(app, fn):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                 base_url="http://t") as client:
        # ASGITransport does not drive the lifespan; start the worker by hand.
        await app.state.start_worker()
        try:
            return await fn(client)
        finally:
            await app.state.stop_worker()


async def test_bad_signature_rejected(service):
    _, ledger, processed, app = service
    async def go(client):
        r = await client.post("/webhooks/github", content=b"{}", headers={
            "x-hub-signature-256": "sha256=deadbeef",
            "x-github-event": "issues", "x-github-delivery": "g1"})
        assert r.status_code == 401
    await with_client(app, go)
    assert not processed


async def test_missing_headers_rejected(service):
    *_, app = service
    async def go(client):
        body = b"{}"
        r = await client.post("/webhooks/github", content=body,
                              headers={"x-hub-signature-256": sign(SECRET, body)})
        assert r.status_code == 400
    await with_client(app, go)


async def test_delivery_processed_and_redelivery_noop(service):
    _, ledger, processed, app = service
    async def go(client):
        r1 = await post_event(client, "guid-1")
        assert r1.status_code == 202 and r1.json() == {"queued": True}
        for _ in range(100):
            await asyncio.sleep(0.02)
            if processed:
                break
        assert processed == [("issues", {"action": "opened"})]
        r2 = await post_event(client, "guid-1")
        assert r2.status_code == 200 and r2.json() == {"queued": False}
        await asyncio.sleep(0.1)
        assert len(processed) == 1
    await with_client(app, go)


async def test_processor_failure_stamped(service):
    cfg, ledger, _, _ = service
    def boom(ev, payload):
        raise RuntimeError("kaput")
    app = create_app(cfg, ledger, boom, poll_interval=0.05)
    async def go(client):
        await post_event(client, "guid-err")
        for _ in range(100):
            await asyncio.sleep(0.02)
            rows = ledger.claim_pending()
            assert rows == []
            with ledger.engine.begin() as cx:
                import sqlalchemy as sa

                from factory_orchestrator.ledger import deliveries
                row = cx.execute(sa.select(deliveries.c.status, deliveries.c.error)
                                 .where(deliveries.c.delivery_guid == "guid-err")).first()
            if row and row[0] == "failed":
                assert "kaput" in row[1]
                return
        raise AssertionError("delivery never stamped failed")
    await with_client(app, go)


async def test_requeue_on_restart(service):
    cfg, ledger, processed, app = service
    ledger.record_delivery("stuck", "issues", {"action": "opened"})
    assert ledger.claim_pending()  # simulate a crash mid-processing
    assert ledger.requeue_processing() == 1
    claimed = ledger.claim_pending()
    assert [c["guid"] for c in claimed] == ["stuck"]


async def test_dispatch_requires_token(service):
    *_, app = service
    async def go(client):
        r = await client.post("/dispatch", json={"owner": "o", "repo": "r",
                                                 "role": "reviewer", "issue": 12})
        assert r.status_code == 401
        r = await client.post("/dispatch", json={"owner": "o", "repo": "r",
                                                 "role": "reviewer", "issue": 12},
                              headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200 and r.json()["queued"] is True
    await with_client(app, go)


async def test_dispatch_ignores_an_org_claude_token_and_stores_none(service):
    cfg, ledger, _, app = service

    async def go(client):
        r = await client.post(
            "/dispatch",
            json={"owner": "o", "repo": "r", "role": "profiler", "issue": 12,
                  "claude_code_oauth_token": "oauth-from-console"},
            headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200
        # Runs use their starter's personal token from Compass, never this one.
        assert cfg.claude_code_oauth_token.reveal() != "oauth-from-console"
        row = ledger.get_delivery(r.json()["dispatch_id"])
        assert row is not None
        assert "oauth-from-console" not in row["payload"]
    await with_client(app, go)


def test_public_delivery_error_explains_placeholder_key():
    class InvalidKeyError(Exception):
        pass
    msg = public_delivery_error(InvalidKeyError("Could not parse the provided public key."))
    assert "placeholder" in msg
    assert "GITHUB_APP" in msg


async def test_delivery_status_requires_token_and_reports_failure(service):
    _, ledger, _, app = service
    ledger.record_delivery("dispatch-1", "workflow_dispatch", {"action": "dispatch"})
    ledger.finish_delivery("dispatch-1", error="GitHub App private key is not a valid PEM.")

    async def go(client):
        assert (await client.get("/deliveries/dispatch-1")).status_code == 401
        r = await client.get("/deliveries/dispatch-1",
                             headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200
        assert r.json() == {
            "id": "dispatch-1",
            "event": "workflow_dispatch",
            "status": "failed",
            "error": "GitHub App private key is not a valid PEM.",
            "received_at": r.json()["received_at"],
            "processed_at": r.json()["processed_at"],
        }
    await with_client(app, go)


async def test_health(service):
    *_, app = service
    async def go(client):
        r = await client.get("/healthz")
        assert r.status_code == 200 and r.json()["engine"] == "langgraph"
        root = await client.get("/")
        assert root.status_code == 200
        assert root.json()["service"] == "factory-orchestrator"
        assert root.json()["runs"] == "/runs"
        assert root.json()["events"] == "POST /events"
    await with_client(app, go)


async def test_events_requires_token(service):
    *_, app = service
    async def go(client):
        r = await client.post("/events", json={"event": "issues", "payload": {"action": "opened"},
                                               "delivery_guid": "g-evt"})
        assert r.status_code == 401
        r = await client.post("/events", json={"event": "issues", "payload": {"action": "opened"},
                                               "delivery_guid": "g-evt"},
                              headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200 and r.json() == {"queued": True, "delivery_guid": "g-evt"}
    await with_client(app, go)


async def test_events_processed_and_redelivery_noop(service):
    _, ledger, processed, app = service
    payload = {"action": "labeled", "issue": {"number": 102},
               "label": {"name": "factory:fast-track"},
               "repository": {"full_name": "acme/app"}}

    async def go(client):
        r1 = await client.post("/events", json={"event": "issues", "payload": payload,
                                                "delivery_guid": "gh-102"},
                               headers={"authorization": "Bearer op-token"})
        assert r1.status_code == 200 and r1.json()["queued"] is True
        for _ in range(100):
            await asyncio.sleep(0.02)
            if processed:
                break
        assert processed[0][0] == "issues"
        assert processed[0][1]["action"] == "labeled"
        r2 = await client.post("/events", json={"event": "issues", "payload": payload,
                                                "delivery_guid": "gh-102"},
                               headers={"authorization": "Bearer op-token"})
        assert r2.status_code == 200 and r2.json()["queued"] is False
        await asyncio.sleep(0.1)
        assert len(processed) == 1
    await with_client(app, go)


async def test_events_ignores_an_org_claude_token_and_stores_none(service):
    cfg, ledger, _, app = service

    async def go(client):
        r = await client.post(
            "/events",
            json={"event": "issues", "payload": {"action": "opened", "issue": {"number": 1}},
                  "delivery_guid": "g-secret", "claude_code_oauth_token": "oauth-from-console",
                  "github_token": "ghs_from_console"},
            headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200
        # Runs use their starter's personal token from Compass, never this one.
        assert cfg.claude_code_oauth_token.reveal() != "oauth-from-console"
        row = ledger.get_delivery("g-secret")
        assert row is not None
        stored = row["payload"]
        assert "oauth-from-console" not in stored
        payload = stored if isinstance(stored, dict) else json.loads(stored)
        assert payload["inputs"]["github_token"] == "ghs_from_console"
    await with_client(app, go)


async def test_dispatch_carries_the_token_refresh_route(service):
    """The Console already sends these two; dropping them left a placeholder
    deployment unable to replace a token that ages out mid-run."""
    _cfg, ledger, _, app = service

    async def go(client):
        r = await client.post(
            "/dispatch",
            json={"owner": "o", "repo": "r", "role": "profiler", "issue": 227,
                  "github_token": "ghs_from_console",
                  "github_token_expires_at": "2026-08-29T09:05:01Z",
                  "console_url": "https://console.example/",
                  "installation_id": 4242},
            headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200
        inputs = json.loads(ledger.get_delivery(r.json()["dispatch_id"])["payload"])["inputs"]
        assert inputs["console_url"] == "https://console.example/"
        assert inputs["installation_id"] == 4242
        assert inputs["github_token_expires_at"] == "2026-08-29T09:05:01Z"
    await with_client(app, go)


async def test_dispatch_drops_a_half_written_refresh_route(service):
    """Half a route is no route, and storing it would only mislead a reader."""
    _cfg, ledger, _, app = service

    async def go(client):
        r = await client.post(
            "/dispatch",
            json={"owner": "o", "repo": "r", "role": "profiler", "issue": 227,
                  "console_url": "https://console.example"},
            headers={"authorization": "Bearer op-token"})
        inputs = json.loads(ledger.get_delivery(r.json()["dispatch_id"])["payload"])["inputs"]
        assert "console_url" not in inputs and "installation_id" not in inputs
    await with_client(app, go)


async def test_forwarded_events_take_the_installation_from_the_payload(service):
    """Real deliveries carry `installation.id`; only console_url has to be told."""
    _cfg, ledger, _, app = service

    async def go(client):
        r = await client.post(
            "/events",
            json={"event": "issues", "delivery_guid": "console-kick-1",
                  "github_token": "ghs_from_console",
                  "console_url": "https://console.example",
                  "payload": {"action": "labeled", "repository": {"full_name": "o/r"},
                              "issue": {"number": 227},
                              "installation": {"id": 4242}}},
            headers={"authorization": "Bearer op-token"})
        assert r.status_code == 200
        inputs = json.loads(ledger.get_delivery("console-kick-1")["payload"])["inputs"]
        assert inputs["installation_id"] == 4242
        assert inputs["console_url"] == "https://console.example"
    await with_client(app, go)


def _issue_event(repo, n):
    return json.dumps({"action": "created", "issue": {"number": n},
                       "repository": {"full_name": repo}}).encode()


async def test_a_long_delivery_does_not_hold_up_another_issue(tmp_path):
    # beacon-api#40: a reply on a blocked task sat queued behind an expedited
    # epic's invocation, which held the single worker for hours.
    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/o.db"})
    ledger = Ledger(cfg.database_url)
    release = __import__("threading").Event()
    done = []

    def proc(ev, payload):
        n = payload["issue"]["number"]
        if n == 64:
            release.wait(5)
        done.append(n)

    app = create_app(cfg, ledger, proc, poll_interval=0.02)

    async def go(client):
        await post_event(client, "long", _issue_event("o/r", 64))
        await asyncio.sleep(0.1)
        await post_event(client, "short", _issue_event("o/r", 40))
        for _ in range(100):
            await asyncio.sleep(0.02)
            if 40 in done:
                break
        assert done == [40]  # #40 finished while #64 was still running
        release.set()
    await with_client(app, go)
    assert done == [40, 64]


async def test_one_issues_deliveries_still_run_in_order(tmp_path):
    cfg = load_config({**BASE, "DATABASE_URL": f"sqlite:///{tmp_path}/o.db"})
    ledger = Ledger(cfg.database_url)
    running, seen, overlap = [], [], []

    def proc(ev, payload):
        if running:
            overlap.append(payload["n"])
        running.append(1)
        __import__("time").sleep(0.05)
        seen.append(payload["n"])
        running.pop()

    app = create_app(cfg, ledger, proc, poll_interval=0.02)

    async def go(client):
        for k in range(4):
            body = json.dumps({"n": k, "issue": {"number": 7},
                               "repository": {"full_name": "o/r"}}).encode()
            await post_event(client, f"g{k}", body)
        for _ in range(200):
            await asyncio.sleep(0.02)
            if len(seen) == 4:
                break
    await with_client(app, go)
    assert seen == [0, 1, 2, 3] and overlap == []
