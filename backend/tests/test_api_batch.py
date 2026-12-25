import pytest
from fastapi.testclient import TestClient

from app import config, main
from app.main import app


def _client():
    return TestClient(app, raise_server_exceptions=False)


async def _fake_retrieve(*_args, **_kwargs):
    return [{
        "title": "Reuters fact check",
        "publisher": "reuters.com",
        "url": "https://reuters.com/x",
        "snippet": "Passage text.",
        "tier": "fact_check",
        "accessed_at": "2024-01-01T00:00:00Z",
        "relevance_score": 1.0,
        "retrieval_status": "ok",
        "relation": "supports",
    }]


def _stub_llm(monkeypatch):
    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "supported", "confidence": 0.9, "explanation": "ok", "limitations": [],
    })


def test_batch_preserves_order_and_charges_uncached(monkeypatch, llm_enabled):
    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 10)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(config.settings, "cache_ttl_seconds", 60)
    monkeypatch.setattr(main, "retrieve_evidence_multi", _fake_retrieve)
    _stub_llm(monkeypatch)

    claims = [
        "Inflation fell to 2 percent in 2024.",
        "Unemployment rose to 9 percent in 2024.",
        "GDP grew by 1 percent in 2024.",
    ]
    body = _client().post("/api/check/batch", json={"claims": claims}).json()

    assert [result["claim"] for result in body["results"]] == claims
    assert all(result["assessment"]["verdict"] == "supported" for result in body["results"])


def test_batch_cache_hits_are_free_and_skip_retrieval(monkeypatch, llm_enabled):
    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 1)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(config.settings, "cache_ttl_seconds", 60)

    calls = {"retrieve": 0}

    async def counting_retrieve(*_args, **_kwargs):
        calls["retrieve"] += 1
        return []

    monkeypatch.setattr(main, "retrieve_evidence_multi", counting_retrieve)
    _stub_llm(monkeypatch)

    payload = {"claims": ["Inflation fell to 2 percent in 2024."]}
    first = _client().post("/api/check/batch", json=payload)
    second = _client().post("/api/check/batch", json=payload)

    assert first.status_code == 200
    assert second.status_code == 200
    assert calls["retrieve"] == 1


def test_batch_deduplicates_repeated_claim_and_charges_once(monkeypatch, llm_enabled):
    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 1)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(config.settings, "cache_ttl_seconds", 60)

    calls = {"retrieve": 0}

    async def counting_retrieve(*_args, **_kwargs):
        calls["retrieve"] += 1
        return await _fake_retrieve(*_args, **_kwargs)

    monkeypatch.setattr(main, "retrieve_evidence_multi", counting_retrieve)
    _stub_llm(monkeypatch)

    claim = "Inflation fell to 2 percent in 2024."
    response = _client().post("/api/check/batch", json={"claims": [claim, claim]})

    assert response.status_code == 200
    body = response.json()
    assert [result["claim"] for result in body["results"]] == [claim, claim]
    assert body["results"][0] == body["results"][1]
    assert calls["retrieve"] == 1


def test_batch_over_budget_returns_429(monkeypatch, llm_enabled):
    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 2)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(main, "retrieve_evidence_multi", _fake_retrieve)
    _stub_llm(monkeypatch)

    payload = {"claims": [
        "Inflation fell to 2 percent in 2024.",
        "Unemployment rose to 9 percent in 2024.",
        "GDP grew by 1 percent in 2024.",
    ]}
    assert _client().post("/api/check/batch", json=payload).status_code == 429


def test_batch_rejects_too_many_or_invalid_claims(monkeypatch):
    monkeypatch.setattr(config.settings, "api_token", None)
    too_many = {"claims": [f"Claim number {index} says something." for index in range(11)]}
    assert _client().post("/api/check/batch", json=too_many).status_code == 422
    short = {"claims": ["too short"]}
    assert _client().post("/api/check/batch", json=short).status_code == 422


def test_batch_requires_token(monkeypatch):
    monkeypatch.setattr(config.settings, "api_token", "secret")
    body = {"claims": ["Inflation fell to 2 percent in 2024."]}
    assert _client().post("/api/check/batch", json=body).status_code == 401


def test_batch_failure_cancels_sibling_pipelines(monkeypatch, llm_enabled):
    """All-or-nothing batches must cancel the surviving pipelines promptly.

    Runs check_batch directly rather than through TestClient: the test
    client tears down orphaned tasks at the end of every request, which
    would hide the difference between gather (leaves siblings running) and
    TaskGroup (cancels and awaits them before the exception propagates).
    The sibling_started event pins the ordering explicitly, so the test
    does not rely on the failing task happening to yield before raising.
    """
    import asyncio

    from fastapi import Request

    from app.models import BatchCheckRequest

    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 10)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    _stub_llm(monkeypatch)

    failing = "Inflation fell to 2 percent in 2024."
    slow = "Unemployment rose to 9 percent in 2024."
    observed = {"cancelled": False}
    sibling_started_holder: dict[str, asyncio.Event] = {}

    async def racing_retrieve(claim, *_args, **_kwargs):
        if claim == failing:
            await sibling_started_holder["event"].wait()
            raise RuntimeError("pipeline exploded")
        sibling_started_holder["event"].set()
        await asyncio.sleep(5)
        return await _fake_retrieve()

    monkeypatch.setattr(main, "retrieve_evidence_multi", racing_retrieve)

    original_check = main._check_normalized

    async def observing_check(single, claim, *args):
        try:
            return await original_check(single, claim, *args)
        except asyncio.CancelledError:
            if claim == slow:
                observed["cancelled"] = True
            raise

    monkeypatch.setattr(main, "_check_normalized", observing_check)

    async def scenario():
        # Must be created inside the running loop.
        sibling_started_holder["event"] = asyncio.Event()
        request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
        batch = BatchCheckRequest(claims=[failing, slow])
        with pytest.raises(RuntimeError, match="pipeline exploded"):
            await main.check_batch(batch, request, None)
        # Read the flag before asyncio.run shuts the loop down; loop shutdown
        # would cancel a still-pending sibling and mask the difference.
        return observed["cancelled"]

    assert asyncio.run(scenario()) is True


def test_batch_prefers_http_exception_from_failed_group(monkeypatch, llm_enabled):
    """A deliberate 4xx from one claim must not be masked by an unrelated 500.

    Both branches raise synchronously on their first step (no await at
    all), so both exceptions are collected into the group before
    TaskGroup's call_soon-scheduled cancellation callback ever runs;
    RuntimeError is deliberately first in claim order, to prove that the
    HTTPException preference in check_batch is what picks it over
    completion order.
    """
    import asyncio

    from fastapi import HTTPException, Request

    from app.models import BatchCheckRequest

    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 10)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    _stub_llm(monkeypatch)

    generic = "Inflation fell to 2 percent in 2024."
    http_error = "Unemployment rose to 9 percent in 2024."

    async def failing_check(single, claim, *args):
        if claim == generic:
            raise RuntimeError("generic")
        raise HTTPException(status_code=422, detail="bad claim")

    monkeypatch.setattr(main, "_check_normalized", failing_check)

    async def scenario():
        request = Request({"type": "http", "headers": [], "client": ("127.0.0.1", 1234)})
        batch = BatchCheckRequest(claims=[generic, http_error])
        with pytest.raises(HTTPException) as exc_info:
            await main.check_batch(batch, request, None)
        return exc_info.value

    exc = asyncio.run(scenario())
    assert exc.status_code == 422


def test_batch_charges_only_uncached_claims_in_mixed_request(monkeypatch, llm_enabled):
    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 2)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(config.settings, "cache_ttl_seconds", 60)
    monkeypatch.setattr(main, "retrieve_evidence_multi", _fake_retrieve)
    _stub_llm(monkeypatch)

    cached = "Inflation fell to 2 percent in 2024."
    fresh = "Unemployment rose to 9 percent in 2024."
    extra = "GDP grew by 1 percent in 2024."

    # 1 unit: warms the cache for `cached`.
    assert _client().post("/api/check", json={"claim": cached}).status_code == 200
    # Must charge 1 unit (for `fresh`), not 2 — total now 2 of 2.
    mixed = _client().post("/api/check/batch", json={"claims": [cached, fresh]})
    assert mixed.status_code == 200
    assert [r["claim"] for r in mixed.json()["results"]] == [cached, fresh]
    # Budget is exhausted exactly; one more uncached claim is rejected.
    assert _client().post("/api/check/batch", json={"claims": [extra]}).status_code == 429
    # But an all-cached batch is still free.
    assert _client().post("/api/check/batch", json={"claims": [cached, fresh]}).status_code == 200


def test_batch_returns_not_checkable_for_unfactual_claim(monkeypatch, llm_enabled):
    import app.llm as llm

    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 10)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    monkeypatch.setattr(main, "retrieve_evidence_multi", _fake_retrieve)
    _stub_llm(monkeypatch)

    opinion = "This policy is terrible and everyone knows it."
    factual = "Inflation fell to 2 percent in 2024."

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim,
        "checkable": claim != opinion,
        "search_queries": [claim] if claim != opinion else [],
    })

    response = _client().post("/api/check/batch", json={"claims": [opinion, factual]})
    assert response.status_code == 200
    results = response.json()["results"]
    assert results[0]["claim"] == opinion
    assert results[0]["assessment"]["verdict"] == "not_checkable"
    assert results[0]["citations"] == []
    assert results[1]["assessment"]["verdict"] == "supported"