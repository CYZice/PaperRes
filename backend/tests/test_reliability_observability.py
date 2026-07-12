import base64
import json
import os
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests

from app.core.config import ModelEndpointConfig, Settings
from app.schemas.v1 import SystemHealthComponent
from app.services import task_queue
from app.services.model_gateway import DashScopeModelGateway
from app.services.provider_control_service import ProviderError, SecretCipher
from app.services.task_queue import _is_retryable, _retry_details
from app.services.trace import trace_operation


class _Response:
    def __init__(self, status_code: int, retry_after: str | None = None) -> None:
        self.status_code = status_code
        self.headers = {"Retry-After": retry_after} if retry_after else {}


class _Http:
    def __init__(self, responses: list[_Response]) -> None:
        self.responses = responses
        self.calls = 0
        self.kwargs = []

    def post(self, *_args, **_kwargs):
        self.kwargs.append(_kwargs)
        response = self.responses[self.calls]
        self.calls += 1
        return response


class _Job:
    retries_left = 3


def test_endpoint_limits_default_to_unlimited():
    endpoint = ModelEndpointConfig(role="embedding", model="test")

    assert endpoint.rpm_limit is None
    assert endpoint.tpm_limit is None


def test_model_gateway_retries_only_transient_http_statuses(monkeypatch):
    http = _Http([_Response(503), _Response(200)])
    gateway = DashScopeModelGateway(Settings(app_env="test", model_retry_max_attempts=3), http)
    delays = []
    monkeypatch.setattr("app.services.model_gateway.time.sleep", delays.append)

    assert gateway._post_with_retry("https://provider.example") is http.responses[1]
    assert http.calls == 2
    assert delays and 1 <= delays[0] <= 1.5


def test_retry_details_keep_task_queued_until_retry_is_exhausted():
    details = _retry_details({"attempt": 1}, requests.Timeout("provider timed out"), _Job(), "dashscope")

    assert _is_retryable(requests.Timeout("provider timed out"))
    assert details["error_code"] == "PROVIDER_TIMEOUT"
    assert details["next_retry_at"]
    assert details["max_attempts"] == 4
    assert not _is_retryable(RuntimeError("HTTP 400 Bad Request"))


def test_trace_operation_redacts_query_body_and_records_hash(caplog):
    caplog.set_level("INFO", logger="app.trace")
    with trace_operation("papers.search", request_id="req_test", query_length=7, query_sha256="hash") as trace:
        trace.record("papers_search_candidates", {"lexical_candidates": 3})

    payloads = [json.loads(record.message) for record in caplog.records]
    start = next(payload for payload in payloads if payload["event"] == "trace_start")
    assert start["operation"] == "papers.search"
    assert start["metadata"] == {"query_length": 7, "query_sha256": "hash"}


def test_worker_enables_rq_scheduler_for_delayed_retries():
    source = (Path(__file__).parents[1] / "app" / "worker.py").read_text(encoding="utf-8")

    assert "with_scheduler=True" in source


def test_workflow_queue_uses_configured_job_timeout(monkeypatch):
    captured = {}

    class Connection:
        def get(self, _key):
            return None

    class FakeQueue:
        def __init__(self, name, connection):
            captured["name"] = name
            captured["connection"] = connection

        def enqueue(self, function, *args, **kwargs):
            captured["function"] = function
            captured["args"] = args
            captured["kwargs"] = kwargs
            return SimpleNamespace(id="job_test")

    monkeypatch.setattr(
        task_queue,
        "get_settings",
        lambda: Settings(app_env="test", workflow_job_timeout_seconds=900),
    )
    monkeypatch.setattr(task_queue.redis.Redis, "from_url", lambda _url: Connection())
    monkeypatch.setattr(task_queue, "Queue", FakeQueue)

    assert task_queue.enqueue_workflow("run_test") == "job_test"
    assert captured["name"] == task_queue.INTERACTIVE_QUEUE
    assert captured["kwargs"]["job_timeout"] == 900


def test_system_health_accepts_structured_scheduler_details():
    component = SystemHealthComponent(
        name="rq_scheduler", status="healthy", latency_ms=0,
        detail={"scheduled": 2, "overdue": 0},
    )

    assert component.detail == {"scheduled": 2, "overdue": 0}


def test_provider_key_encryption_requires_master_key_and_round_trips():
    with pytest.raises(ValueError):
        SecretCipher(None).encrypt("secret-key")
    cipher = SecretCipher(base64.b64encode(os.urandom(32)).decode())
    encrypted = cipher.encrypt("secret-key")

    assert "secret-key" not in encrypted
    assert cipher.decrypt(encrypted) == "secret-key"


def test_structured_provider_error_controls_task_retry():
    retryable = ProviderError(
        "rate limited", role="embedding", provider="dashscope",
        http_status=429, error_code="PROVIDER_RATE_LIMITED", retryable=True,
    )
    permanent = ProviderError(
        "bad key", role="embedding", provider="dashscope",
        http_status=401, error_code="PROVIDER_AUTH_FAILED", retryable=False,
    )

    assert _is_retryable(retryable)
    assert not _is_retryable(permanent)


def test_controlled_provider_retry_rotates_away_from_rate_limited_key(monkeypatch):
    first = ModelEndpointConfig(role="embedding", provider="dashscope", base_url="https://one", api_key="key-one", model="embed", credential_id="one")
    second = first.model_copy(update={"base_url": "https://two", "api_key": "key-two", "credential_id": "two"})
    http = _Http([_Response(429, "0"), _Response(200)])
    gateway = DashScopeModelGateway(Settings(app_env="test", model_retry_max_attempts=2), http)

    class Control:
        def resolve_endpoint(self, _role, _exclude): return second
        def lease(self, *_args): return nullcontext()
        def report_success(self, *_args): pass
        def report_failure(self, *_args): pass
        def record_event(self, *_args): pass

    gateway.control = Control()
    monkeypatch.setattr("app.services.model_gateway.time.sleep", lambda _value: None)
    response = gateway._controlled_post(first, "/embeddings", "embedding", json={})

    assert response.status_code == 200
    assert http.kwargs[0]["headers"]["Authorization"] == "Bearer key-one"
    assert http.kwargs[1]["headers"]["Authorization"] == "Bearer key-two"


def test_online_rerank_can_disable_gateway_retries():
    endpoint = ModelEndpointConfig(
        role="rerank", provider="dashscope", base_url="https://one",
        api_key="key-one", model="rerank", credential_id="one",
    )
    http = _Http([_Response(429, "0"), _Response(200)])
    gateway = DashScopeModelGateway(Settings(app_env="test", model_retry_max_attempts=3), http)

    class Control:
        def lease(self, *_args): return nullcontext()
        def report_success(self, *_args): pass
        def report_failure(self, *_args): pass
        def record_event(self, *_args): pass

    gateway.control = Control()
    with pytest.raises(ProviderError):
        gateway._controlled_post(endpoint, "/reranks", "rerank", max_attempts=1, json={})

    assert len(http.kwargs) == 1
