"""Exercise the signed HTTP ingress with real loopback connections."""

import asyncio
import hmac
import json
import socket
import threading
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection, HTTPResponse
from time import monotonic, sleep
from unittest.mock import Mock

import pytest

from harness.ci import CIWebhookService, WebhookConfig, verify_github_signature
from harness.runtime.health import TunnelHealthMonitor
from harness.runtime.pool import SandboxPool, SandboxPoolConfig

SECRET = "webhook-test-secret"
REPO = "example/demo"


def _signature(body):
    return "sha256=" + hmac.digest(SECRET.encode(), body, "sha256").hex()


def _workflow(run_id=1, *, action="completed", conclusion="failure", repo=REPO, branch="main"):
    return {
        "action": action,
        "repository": {"full_name": repo},
        "workflow_run": {
            "id": run_id,
            "conclusion": conclusion,
            "head_branch": branch,
            "head_sha": "a" * 40,
            "html_url": "https://github.com/example/demo/actions/runs/1",
            "head_commit": {"message": "Synthetic failed commit"},
        },
    }


def _http(service, method, path, body=None, headers=None):
    connection = HTTPConnection("127.0.0.1", service.port, timeout=3)
    try:
        connection.request(method, path, body=body, headers=headers or {})
        response = connection.getresponse()
        assert response.getheader("X-Content-Type-Options") == "nosniff"
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def _post(service, payload=None, *, body=None, event="workflow_run", delivery="delivery-1", **headers):
    body = json.dumps(payload).encode() if body is None else body
    defaults = {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": _signature(body),
    }
    return _http(service, "POST", "/webhook/github", body, defaults | headers)


def _health(service):
    status, data = _http(service, "GET", "/healthz")
    assert status == 200
    return data


def _wait_for_processed(service, expected):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        health = _health(service)
        if health["processed_total"] == expected:
            return health
        sleep(0.005)
    pytest.fail(f"Expected {expected} processed jobs, last health snapshot was {health!r}")


class RecordingHealer:
    def __init__(self):
        self.requests = []
        self.loop = None

    async def heal(self, request):
        await asyncio.sleep(0)
        self.loop = asyncio.get_running_loop()
        self.requests.append(request)


@pytest.fixture
def webhook():
    return CIWebhookService(WebhookConfig(SECRET, frozenset({REPO}), port=0), RecordingHealer())


@pytest.mark.parametrize(("secret", "repos"), [
    ("", {REPO}),
    (SECRET, set()),
    (SECRET, {"not-an-owner-and-name"}),
    (SECRET, {"example/.."}),
])
def test_webhook_rejects_invalid_config(secret, repos):
    with pytest.raises(ValueError):
        WebhookConfig(secret, frozenset(repos))


@pytest.mark.parametrize("field", ["max_body_bytes", "max_queue_size", "worker_concurrency", "dedupe_capacity"])
def test_webhook_requires_positive_limits(field):
    with pytest.raises(ValueError, match=field):
        WebhookConfig(SECRET, frozenset({REPO}), **{field: 0})


def test_signature_matches_raw_bytes():
    body = b"line one\nline two\n"
    signature = _signature(body)
    assert verify_github_signature(SECRET, body, signature)
    assert not verify_github_signature("", body, signature)
    assert not verify_github_signature(SECRET, body.rstrip(), signature)
    assert not verify_github_signature(SECRET, body, "sha1=" + signature[7:])
    assert not verify_github_signature(SECRET, body, "sha256=é")


@pytest.mark.parametrize(("event", "head"), [
    ("pull_request", {"full_name": "synthetic-fork/demo"}),
    ("pull_request_target", {"full_name": "synthetic-fork/demo"}),
    ("push", {"full_name": "synthetic-fork/demo"}),
    ("pull_request", None),
    ("pull_request_target", None),
    ("push", {}),
])
def test_fork_or_unverified_pr_is_ignored_before_queue_and_deduplication(webhook, event, head):
    payload = _workflow()
    run = payload["workflow_run"]
    run["event"] = event
    if head is not None:
        run["head_repository"] = head
    with webhook:
        assert _post(webhook, payload) == (202, {"status": "ignored", "reason": "fork_repository"})
        assert _health(webhook)["accepted_total"] == 0
        run["head_repository"] = {"full_name": REPO}
        assert _post(webhook, payload)[1]["status"] == "queued"
        assert _wait_for_processed(webhook, 1)["ignored_total"] == 1


def test_webhook_routes_and_redacted_health(webhook):
    assert SECRET not in repr(webhook)
    assert SECRET not in repr(webhook.config)
    with webhook:
        assert _health(webhook) == {
            "status": "ok", "queue_depth": 0, "in_flight": 0, "accepted_total": 0,
            "processed_total": 0, "ignored_total": 0, "duplicate_total": 0, "rejected_total": 0,
            "queue_full_total": 0, "pool_metrics": None, "tunnel_health": None,
        }
        for method, path in (("POST", "/healthz"), ("GET", "/webhook/github"), ("PROPFIND", "/healthz")):
            assert _http(webhook, method, path)[0] == 405
        assert _http(webhook, "GET", "/unknown")[0] == 404
        assert _http(webhook, "POST", "/unknown")[0] == 404


def test_webhook_checks_size_and_signature_before_parsing():
    config = WebhookConfig(SECRET, frozenset({REPO}), port=0, max_body_bytes=16)
    with CIWebhookService(config, RecordingHealer()) as service:
        path = "/webhook/github"
        assert _http(service, "POST", path, headers={"Content-Length": "-1"})[0] == 400
        assert _http(service, "POST", path, headers={"Transfer-Encoding": "chunked"})[0] == 400
        assert _http(service, "POST", path, b"x" * 17)[0] == 413
        assert _http(service, "POST", path, b"not JSON")[0] == 401
        assert _post(service, body=b"not JSON", **{"X-Hub-Signature-256": _signature(b"{}")})[0] == 401
        assert _post(service, body=b"not JSON")[0] == 400
        assert _post(service, body=b"NaN")[0] == 400
        assert _health(service)["rejected_total"] == 7


def test_webhook_requires_length_and_complete_body(webhook):
    with webhook:
        for length in ("", "Content-Length: 3\r\n"):
            with socket.create_connection(("127.0.0.1", webhook.port), timeout=3) as connection:
                request = f"POST /webhook/github HTTP/1.0\r\n{length}\r\n"
                connection.sendall(request.encode())
                connection.shutdown(socket.SHUT_WR)
                with HTTPResponse(connection, method="POST") as response:
                    response.begin()
                    assert response.status == 400
                    assert response.getheader("X-Content-Type-Options") == "nosniff"
                    response.read()
        assert _health(webhook)["rejected_total"] == 2


@pytest.mark.parametrize(("event", "payload", "reason"), [
    ("push", _workflow(), "unsupported_event"),
    ("workflow_run", _workflow(action="requested"), "not_failed_completion"),
    ("workflow_run", _workflow(conclusion="success"), "not_failed_completion"),
    ("workflow_run", _workflow(branch="ci-autofix/123"), "autofix_branch"),
])
def test_webhook_ignores_unhandled_events(webhook, event, payload, reason):
    with webhook:
        assert _post(webhook, payload, event=event) == (202, {"status": "ignored", "reason": reason})
        assert _health(webhook)["ignored_total"] == 1
        assert _health(webhook)["accepted_total"] == 0


def test_webhook_rejects_non_allowlisted_or_malformed_payloads(webhook):
    with webhook:
        assert _post(webhook, _workflow(repo="other/demo", branch="ci-autofix/123")) == (
            403, {"error": "repository not allowed"},
        )
        assert _post(webhook, _workflow(repo=[]))[0] == 403
        assert _post(webhook, _workflow(True))[0] == 400
        assert _post(webhook, ["not a workflow"])[0] == 400
        assert _post(webhook, _workflow())[1]["status"] == "queued"


def test_webhook_enqueues_and_maps_workflow_to_async_request(tmp_path):
    healer = RecordingHealer()
    config = WebhookConfig(
        SECRET, frozenset({REPO}), port=0, out_dir=tmp_path, max_steps=12, max_cost_usd=0.25,
        docker_image="fixture:latest", regression_cmd="pytest unit", explorer_mode=None, dry_run=False,
    )
    with CIWebhookService(config, healer) as service:
        assert _post(service, _workflow(branch="release")) == (202, {
            "status": "queued", "repo": REPO, "run_id": 1, "branch_name": "ci-autofix/1",
        })
        health = _wait_for_processed(service, 1)
        assert health["accepted_total"] == 1
        assert health["queue_depth"] == health["in_flight"] == 0
        assert healer.loop is not None and healer.loop.is_running()
        request, = healer.requests
        assert request.repo == REPO and request.run_id == 1
        assert request.commit_sha == "a" * 40
        assert request.base_branch == "release"
        assert request.run_url.endswith("/runs/1")
        assert request.commit_message == "Synthetic failed commit"
        assert request.out_dir == tmp_path / REPO / "1"
        assert request.docker_image == config.docker_image
        assert request.regression_cmd == config.regression_cmd
        assert request.max_steps == 12 and request.max_cost_usd == 0.25
        assert request.explorer_mode is None and request.dry_run is False
    assert healer.loop.is_closed()


def test_webhook_deduplicates_delivery_and_repo_run(webhook):
    duplicate = (202, {"status": "duplicate"})
    with webhook:
        assert _post(webhook, _workflow())[1]["status"] == "queued"
        assert _post(webhook, _workflow(2)) == duplicate
        assert _post(webhook, _workflow(), delivery="delivery-2") == duplicate
        assert _post(webhook, _workflow(2), delivery="delivery-2")[1]["status"] == "queued"
        assert _wait_for_processed(webhook, 2)["duplicate_total"] == 2


def test_webhook_dedupe_is_atomic_across_concurrent_connections(webhook):
    with webhook, ThreadPoolExecutor(max_workers=4) as clients:
        results = list(clients.map(
            lambda n: _post(webhook, _workflow(), delivery=f"delivery-{n}")[1]["status"],
            range(4),
        ))
        assert sorted(results) == ["duplicate", "duplicate", "duplicate", "queued"]


def test_webhook_evicts_both_keys_at_fifo_capacity():
    config = WebhookConfig(SECRET, frozenset({REPO, "example/second"}), port=0, dedupe_capacity=1)
    with CIWebhookService(config, RecordingHealer()) as service:
        assert _post(service, _workflow())[1]["status"] == "queued"
        assert _post(service, _workflow(repo="example/second"), delivery="second")[1]["status"] == "queued"
        assert _post(service, _workflow())[1]["status"] == "queued"


def test_webhook_queue_full_does_not_consume_dedupe_capacity():
    entered = threading.Event()
    release = threading.Event()

    class BlockingHealer(RecordingHealer):
        async def heal(self, request):
            if request.run_id == 1:
                entered.set()
                assert await asyncio.to_thread(release.wait, 5)
            await super().heal(request)

    config = WebhookConfig(
        SECRET, frozenset({REPO}), port=0, worker_concurrency=1, max_queue_size=1,
        dedupe_capacity=2,
    )
    with CIWebhookService(config, BlockingHealer()) as service:
        try:
            assert _post(service, _workflow())[1]["status"] == "queued"
            assert entered.wait(3)
            assert _post(service, _workflow(2), delivery="second")[1]["status"] == "queued"
            assert _post(service, _workflow(3), delivery="third") == (503, {"status": "queue_full"})
            assert _post(service, _workflow())[1]["status"] == "duplicate"
            health = _health(service)
            assert health["in_flight"] == health["queue_depth"] == health["queue_full_total"] == 1
        finally:
            release.set()
        assert _wait_for_processed(service, 2)["accepted_total"] == 2
        assert _post(service, _workflow(3), delivery="third")[1]["status"] == "queued"
        assert _wait_for_processed(service, 3)["accepted_total"] == 3


def test_webhook_drains_and_closes_pool_and_monitor_on_shutdown():
    class FailingHealer(RecordingHealer):
        async def heal(self, request):
            await super().heal(request)
            if request.run_id == 1:
                raise RuntimeError(SECRET)

    monitor = TunnelHealthMonitor()
    monitor.start_background = Mock()
    monitor.stop_background = Mock()
    monitor._last_error = SECRET
    pool = SandboxPool(SandboxPoolConfig(), health_monitor=monitor)
    healer = FailingHealer()
    service = CIWebhookService(
        WebhookConfig(SECRET, frozenset({REPO}), port=0, worker_concurrency=1),
        healer, sandbox_pool=pool, tunnel_monitor=monitor,
    )
    service.start()
    try:
        health = _health(service)
        assert health["pool_metrics"]["active"] == 0
        assert health["tunnel_health"]["state"] == "HEALTHY"
        assert SECRET not in json.dumps(health)
        assert _post(service, _workflow())[1]["status"] == "queued"
        assert _post(service, _workflow(2), delivery="second")[1]["status"] == "queued"
    finally:
        service.shutdown()
    assert [request.run_id for request in healer.requests] == [1, 2]
    assert pool._closed
    monitor.start_background.assert_called_once()
    monitor.stop_background.assert_called_once()
