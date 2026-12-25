from fastapi.testclient import TestClient

from app import main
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


def test_null_limitations_does_not_500(monkeypatch, llm_enabled):
    monkeypatch.setattr(main, "retrieve_evidence_multi", _fake_retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "supported", "confidence": 0.9, "explanation": "ok",
        "limitations": None, "domain": "economics_finance",
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    assert response.json()["assessment"]["domain"] == "economics_finance"


def test_null_snippet_and_long_title_are_coerced(monkeypatch, llm_enabled):
    async def retrieve(*_args, **_kwargs):
        return [{
            "title": None, "publisher": None, "url": "https://reuters.com/x", "snippet": None,
            "tier": "fact_check", "retrieval_status": "ok", "relation": "supports",
        }]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "supported", "confidence": "0.9", "explanation": "x" * 5000, "limitations": [],
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    body = response.json()
    assert body["citations"][0]["title"] == "Untitled"
    assert len(body["assessment"]["explanation"]) <= 600


def test_context_host_cannot_independently_support_misleading(monkeypatch, llm_enabled):
    async def retrieve(*_args, **_kwargs):
        return [
            {"title": "A", "publisher": "reuters.com", "url": "https://reuters.com/a", "snippet": "A", "tier": "fact_check", "retrieval_status": "ok", "relation": "supports"},
            {"title": "B", "publisher": "reuters.com", "url": "https://reuters.com/b", "snippet": "B", "tier": "fact_check", "retrieval_status": "ok", "relation": "contradicts"},
            {"title": "C", "publisher": "who.int", "url": "https://who.int/c", "snippet": "C", "tier": "primary", "retrieval_status": "ok", "relation": "context"},
        ]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "misleading", "confidence": 0.8, "explanation": "mixed", "limitations": [],
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    assert response.json()["assessment"]["verdict"] == "unverified"


def test_subdomain_citations_cannot_support_misleading(monkeypatch, llm_enabled):
    async def retrieve(*_args, **_kwargs):
        return [
            {"title": "A", "publisher": "reuters.com", "url": "https://www.reuters.com/a", "snippet": "A", "tier": "fact_check", "retrieval_status": "ok", "relation": "supports"},
            {"title": "B", "publisher": "reuters.com", "url": "https://jp.reuters.com/b", "snippet": "B", "tier": "fact_check", "retrieval_status": "ok", "relation": "contradicts"},
            {"title": "C", "publisher": "who.int", "url": "https://who.int/c", "snippet": "C", "tier": "primary", "retrieval_status": "ok", "relation": "context"},
        ]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "misleading", "confidence": 0.8, "explanation": "mixed", "limitations": [],
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    assert response.json()["assessment"]["verdict"] == "unverified"


def test_distinct_publishers_keep_misleading_verdict(monkeypatch, llm_enabled):
    async def retrieve(*_args, **_kwargs):
        return [
            {"title": "A", "publisher": "reuters.com", "url": "https://reuters.com/a", "snippet": "A", "tier": "fact_check", "retrieval_status": "ok", "relation": "supports"},
            {"title": "B", "publisher": "apnews.com", "url": "https://apnews.com/b", "snippet": "B", "tier": "fact_check", "retrieval_status": "ok", "relation": "contradicts"},
            {"title": "C", "publisher": "who.int", "url": "https://who.int/c", "snippet": "C", "tier": "primary", "retrieval_status": "ok", "relation": "context"},
        ]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "misleading", "confidence": 0.8, "explanation": "mixed", "limitations": [],
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    assert response.json()["assessment"]["verdict"] == "misleading"


def test_misleading_requires_support_and_contradiction_at_boundary(monkeypatch, llm_enabled):
    async def retrieve(*_args, **_kwargs):
        return [
            {"title": "A", "publisher": "reuters.com", "url": "https://reuters.com/a", "snippet": "A", "tier": "fact_check", "retrieval_status": "ok", "relation": "supports"},
            {"title": "B", "publisher": "apnews.com", "url": "https://apnews.com/b", "snippet": "B", "tier": "fact_check", "retrieval_status": "ok", "relation": "supports"},
        ]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)

    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {
        "normalized_claim": claim, "checkable": True, "search_queries": [claim]
    })
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": "misleading", "confidence": 0.8, "explanation": "mixed", "limitations": [],
    })

    response = _client().post("/api/check", json={"claim": "Inflation fell to 2 percent in 2024."})
    assert response.status_code == 200
    assert response.json()["assessment"]["verdict"] == "unverified"


# ── What the reader is told when a check cannot be completed ──


def _llm(monkeypatch, verdict="supported"):
    import app.llm as llm

    monkeypatch.setattr(llm, "normalize_claim", lambda claim, page=None: {"checkable": True, "search_queries": [claim]})
    monkeypatch.setattr(llm, "synthesize_verdict", lambda claim, passages: {
        "verdict": verdict, "confidence": 0.9, "explanation": "ok", "limitations": [],
    })


def _retrieving(monkeypatch, **overrides):
    calls = []

    async def retrieve(*_args, **_kwargs):
        calls.append(1)
        return [{**(await _fake_retrieve())[0], **overrides}]

    monkeypatch.setattr(main, "retrieve_evidence_multi", retrieve)
    return calls


CLAIM = {"claim": "Inflation fell to 2 percent in 2024."}


def test_citations_say_which_way_they_point(monkeypatch, llm_enabled):
    _llm(monkeypatch)
    _retrieving(monkeypatch)
    citation = _client().post("/api/check", json=CLAIM).json()["citations"][0]
    assert citation["relation"] == "supports"
    assert citation["snippet"] == "Passage text."


def test_verdict_against_its_own_evidence_is_refused_at_the_boundary(monkeypatch, llm_enabled):
    _llm(monkeypatch, verdict="supported")
    _retrieving(monkeypatch, relation="contradicts")
    assert _client().post("/api/check", json=CLAIM).json()["assessment"]["verdict"] == "unverified"


def test_missing_model_is_explained(monkeypatch):
    _retrieving(monkeypatch, relation="context")
    body = _client().post("/api/check", json=CLAIM).json()
    assert body["assessment"]["verdict"] == "unverified"
    assert "is not set up" in body["assessment"]["explanation"]
    assert "model_not_configured" in body["limitations"]


def test_model_outage_is_explained_and_not_cached(monkeypatch, llm_enabled):
    _llm(monkeypatch, verdict="unverified")
    calls = _retrieving(monkeypatch, relation="context", classified=False)
    body = _client().post("/api/check", json=CLAIM).json()
    assert "did not respond" in body["assessment"]["explanation"]
    assert "model_unavailable" in body["limitations"]
    _client().post("/api/check", json=CLAIM)
    assert len(calls) == 2, "an outage must not be remembered as the answer"


def test_finding_nothing_is_only_remembered_briefly(monkeypatch):
    ttls = []

    async def nothing(*_args, **_kwargs):
        return []

    async def record(_key, _value, ttl_seconds=None):
        ttls.append(ttl_seconds)

    monkeypatch.setattr(main, "retrieve_evidence_multi", nothing)
    monkeypatch.setattr(main._response_cache, "set", record)
    _client().post("/api/check", json=CLAIM)
    _retrieving(monkeypatch)
    _client().post("/api/check", json=CLAIM)
    assert ttls == [main.NO_EVIDENCE_CACHE_SECONDS, main.settings.cache_ttl_seconds]


def test_model_is_not_asked_without_a_qualifying_source(monkeypatch, llm_enabled):
    import app.llm as llm

    _llm(monkeypatch)
    monkeypatch.setattr(llm, "synthesize_verdict", lambda *_a: (_ for _ in ()).throw(AssertionError("not needed")))
    _retrieving(monkeypatch, tier="secondary_news", url="https://www.rte.ie/x")
    body = _client().post("/api/check", json=CLAIM).json()
    assert body["assessment"]["verdict"] == "unverified"
    assert "news report" in body["assessment"]["explanation"]


ARTICLE = {"title": "Inflation eases to three year low of 1.7% in August", "site": "www.rte.ie", "published_date": "2024-09-12"}
RECREATION = "Recreation and culture prices fell by 1.4% on a monthly basis in August."


def _check_with_page(monkeypatch, resolved, context=ARTICLE):
    import app.llm as llm

    seen = {"pages": [], "claims": []}

    def normalize(claim, page=None):
        seen["pages"].append(page and page.model_dump())
        return {"normalized_claim": resolved, "checkable": True, "search_queries": ["q"]}

    async def retrieve(claim, _queries, **_kwargs):
        seen["claims"].append(claim)
        return []

    monkeypatch.setattr(llm, "normalize_claim", normalize)
    monkeypatch.setattr("app.main.retrieve_evidence_multi", retrieve)
    body = {"claims": [RECREATION]} | ({"context": context} if context else {})
    response = _client().post("/api/check/batch", json=body)
    assert response.status_code == 200, response.text
    return seen, response.json()["results"][0]


def test_page_details_complete_a_claim_that_does_not_stand_alone(monkeypatch, llm_enabled):
    # Regression: "in August" from a 2024 Irish article was checked against UK
    # figures for 2026, so true claims on real pages came back Unverified.
    resolved = "In Ireland, recreation and culture prices fell by 1.4% on a monthly basis in August 2024."
    seen, result = _check_with_page(monkeypatch, resolved)
    assert seen == {"pages": [ARTICLE], "claims": [resolved]}
    assert result["claim"] == RECREATION
    assert result["normalized_claim"] == resolved


def test_a_rewording_that_loses_a_figure_is_not_used(monkeypatch, llm_enabled):
    seen, result = _check_with_page(monkeypatch, "In Ireland, recreation prices fell in August 2024.")
    assert seen["claims"] == [RECREATION]
    assert result["normalized_claim"] == RECREATION


def test_without_page_details_the_sentence_is_checked_as_written(monkeypatch, llm_enabled):
    seen, _ = _check_with_page(monkeypatch, "Something else that fell by 1.4%.", context=None)
    assert seen == {"pages": [None], "claims": [RECREATION]}


def test_the_same_sentence_on_another_page_is_checked_afresh(monkeypatch, llm_enabled):
    first, _ = _check_with_page(monkeypatch, RECREATION)
    second, _ = _check_with_page(monkeypatch, RECREATION, {**ARTICLE, "published_date": "2025-09-11"})
    assert len(first["claims"]) == len(second["claims"]) == 1


def test_malformed_page_details_are_rejected(llm_enabled):
    for context in ({"published_date": "last week"}, {"title": "x" * 301}):
        response = _client().post("/api/check/batch", json={"claims": [RECREATION], "context": context})
        assert response.status_code == 422


def test_unusual_host_names_are_accepted(monkeypatch, llm_enabled):
    for site in ("[::1]", "my_host.local", "localhost", ""):
        _check_with_page(monkeypatch, RECREATION, {"site": site})
