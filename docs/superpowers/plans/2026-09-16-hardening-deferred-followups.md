# Hardening Deferred Follow-ups Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the minor findings deferred during the security/throughput hardening work (egress IPv6 gaps, limiter edge cases, fetch robustness, batch cancellation, extension chunking) and bring the docs back in line with the code.

**Architecture:** Each finding is fixed in place in the module that owns it, with a regression test beside the existing tests for that module. No new modules, no interface changes visible to the extension or API clients. The one refactor is moving the extension's per-chunk result mapping out of the service worker into `protocol.ts` so it can be unit-tested without Chrome globals.

**Tech Stack:** Python 3.12 (FastAPI, httpcore, pytest), TypeScript (vitest). Backend tests run from `backend/`; extension tests from the repo root.

**Spec:** No standalone spec. The findings come from the SDD ledger at `.superpowers/sdd/2026-09-12-security-throughput-hardening/progress.md` ("minor (deferred)" lines) and the parent design `docs/superpowers/specs/2026-09-12-security-throughput-hardening-design.md`.

## Global Constraints

- Python target is 3.12 (Dockerfile `FROM python:3.12-slim`, CI `python-version: "3.12"`). `asyncio.TaskGroup` and `ExceptionGroup` are available.
- Backend tests: run `python -m pytest -q` from `backend/`. Baseline before this plan: 162 passed.
- Extension tests: run `npm test` from the repo root. Baseline: 22 passed. `npm run build` must stay green.
- No new runtime dependencies. No changes to `requirements*.in` or lock files.
- Fail closed on the egress path: any doubt about an address means `BlockedHostError`.
- Existing user-facing explanation strings in the extension must remain byte-identical (the panel and history display them).
- Commit after each task with the message given in the task.

## Rulings (decisions made while planning)

- **Global batch semaphore: not doing.** The ledger noted the batch semaphore is per-request rather than process-wide. A module-level `asyncio.Semaphore` binds to the first event loop that blocks on it, and `TestClient` runs each request on its own loop, so a process-wide primitive would be fragile in tests and under uvicorn reloads. The per-request bound of 3 plus the per-IP rate limit already caps pipeline fan-out. Recorded here so it is not re-raised.
- **All-or-nothing batch semantics stay.** The ledger ruled that one failing claim fails the whole batch. Task 4 only makes the failure prompt (siblings are cancelled) rather than partial.
- **`_decode_body` charset "regression"** was confirmed a false positive in the ledger. No task.

---

### Task 1: Reject IPv6 addresses that embed a non-public IPv4 address

The egress guard checks `ipaddress.ip_address(x).is_global`. Python treats the NAT64 well-known prefix `64:ff9b::/96` and the deprecated IPv4-compatible range `::/96` as global even when the embedded IPv4 is private, and IPv4-mapped (`::ffff:a.b.c.d`) handling depends on the patch release. Unwrap every embedding form and require the inner IPv4 to be global too.

**Files:**
- Modify: `backend/app/egress.py:33-52`
- Test: `backend/tests/test_egress.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `egress.embedded_ipv4(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> ipaddress.IPv4Address | None` (module-level, public so tests can target it directly). `resolve_public_ips` signature unchanged.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_egress.py` after `test_rejects_mixed_public_and_private_answers`:

```python
@pytest.mark.parametrize("address", [
    "::ffff:10.0.0.5",        # IPv4-mapped, private
    "::ffff:169.254.169.254", # IPv4-mapped, link-local metadata endpoint
    "64:ff9b::a00:5",         # NAT64 well-known prefix wrapping 10.0.0.5
    "64:ff9b::7f00:1",        # NAT64 wrapping 127.0.0.1
    "2002:0a00:0005::",       # 6to4 wrapping 10.0.0.5
    "::10.0.0.5",             # deprecated IPv4-compatible, private
])
def test_rejects_ipv6_embedding_private_ipv4(address):
    resolver = asyncio.run(_resolver({"example.com": _infos(address)}))
    with pytest.raises(egress.BlockedHostError):
        asyncio.run(egress.resolve_public_ips("example.com", resolver=resolver))


@pytest.mark.parametrize("address", [
    "::ffff:93.184.216.34",
    "64:ff9b::5db8:d822",     # NAT64 wrapping 93.184.216.34
])
def test_accepts_ipv6_embedding_public_ipv4(address):
    resolver = asyncio.run(_resolver({"example.com": _infos(address)}))
    result = asyncio.run(egress.resolve_public_ips("example.com", resolver=resolver))
    assert result == [str(ipaddress.ip_address(address))]


@pytest.mark.parametrize("address,expected", [
    ("::ffff:10.0.0.5", "10.0.0.5"),
    ("64:ff9b::a00:5", "10.0.0.5"),
    ("2002:0a00:0005::", "10.0.0.5"),
    ("::10.0.0.5", "10.0.0.5"),
    ("2606:2800:220:1::1", None),
    ("93.184.216.34", None),
    ("::", None),
    ("::1", None),
])
def test_embedded_ipv4_unwraps_every_embedding_form(address, expected):
    result = egress.embedded_ipv4(ipaddress.ip_address(address))
    assert (str(result) if result is not None else None) == expected
```

- [ ] **Step 2: Run the tests to verify they fail**

Run from `backend/`: `python -m pytest tests/test_egress.py -q`
Expected: `test_embedded_ipv4_*` FAIL with `AttributeError: module 'app.egress' has no attribute 'embedded_ipv4'`; at least the `64:ff9b::a00:5`, `64:ff9b::7f00:1` and `::10.0.0.5` cases of `test_rejects_ipv6_embedding_private_ipv4` FAIL with `DID NOT RAISE`.

- [ ] **Step 3: Implement `embedded_ipv4` and use it in `resolve_public_ips`**

In `backend/app/egress.py`, add after the `BlockedHostError` class:

```python
_NAT64_WELL_KNOWN = ipaddress.IPv6Network("64:ff9b::/96")
_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def embedded_ipv4(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> ipaddress.IPv4Address | None:
    """Return the IPv4 address an IPv6 address transports, if any.

    Covers IPv4-mapped (::ffff:0:0/96), 6to4 (2002::/16), the NAT64
    well-known prefix (64:ff9b::/96) and the deprecated IPv4-compatible
    range (::/96, excluding :: and ::1). Each of these can smuggle a private
    IPv4 target past an `is_global` check on the outer IPv6 address.
    """
    if not isinstance(address, ipaddress.IPv6Address):
        return None
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address in _NAT64_WELL_KNOWN or (
        address in _IPV4_COMPATIBLE and address not in {ipaddress.IPv6Address("::"), ipaddress.IPv6Address("::1")}
    ):
        return ipaddress.IPv4Address(int(address) & 0xFFFFFFFF)
    return None
```

Then change the loop body of `resolve_public_ips` so it reads:

```python
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except (IndexError, ValueError) as exc:
            raise BlockedHostError(f"unparseable DNS answer for {host}") from exc
        if not address.is_global:
            raise BlockedHostError(f"non-public DNS answer for {host}")
        inner = embedded_ipv4(address)
        if inner is not None and not inner.is_global:
            raise BlockedHostError(f"non-public embedded IPv4 in DNS answer for {host}")
        addresses.append(str(address))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run from `backend/`: `python -m pytest tests/test_egress.py -q`
Expected: all PASS.

- [ ] **Step 5: Run the full backend suite and commit**

Run from `backend/`: `python -m pytest -q`
Expected: 162 + 16 new = 178 passed.

```bash
git add backend/app/egress.py backend/tests/test_egress.py
git commit -m "fix: reject IPv6 answers that embed a non-public IPv4 address"
```

---

### Task 2: Make the in-memory limiter safe at `max_keys=0` and evict only on accept

`SlidingWindowLimiter.allow_many` pops from an empty `OrderedDict` when `max_keys=0`, raising `KeyError`. It also evicts the least-recently-used key before deciding whether the new key's request is even allowed, so a rejected first request from a new client can push out a legitimate client's state.

**Files:**
- Modify: `backend/app/ratelimit.py:23-59`
- Test: `backend/tests/test_api_ops.py`

**Interfaces:**
- Consumes: nothing new.
- Produces: `SlidingWindowLimiter.__init__` clamps `max_keys` to at least 1. `allow_many` signature and return unchanged.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_api_ops.py`:

```python
def test_rate_limiter_max_keys_zero_does_not_raise():
    limiter = SlidingWindowLimiter(max_keys=0)
    assert asyncio.run(limiter.allow("a", 10, 100)) is True
    assert asyncio.run(limiter.allow("b", 10, 100)) is True
    assert len(limiter._events) == 1


def test_rate_limiter_rejected_new_key_does_not_evict_existing_key():
    limiter = SlidingWindowLimiter(max_keys=1)
    assert asyncio.run(limiter.allow("existing", 10, 100)) is True
    # A brand-new key asking for more than the whole minute budget is rejected
    # and must leave the existing key's state untouched.
    assert asyncio.run(limiter.allow_many("newcomer", 11, 10, 100)) is False
    assert list(limiter._events) == ["existing"]
    assert len(limiter._events["existing"]) == 1
```

- [ ] **Step 2: Run the tests to verify they fail**

Run from `backend/`: `python -m pytest tests/test_api_ops.py -q -k "max_keys_zero or rejected_new_key"`
Expected: `max_keys_zero` FAIL with `KeyError: 'dictionary is empty'`; `rejected_new_key` FAIL on `list(limiter._events) == ["existing"]` (it is `[]`).

- [ ] **Step 3: Rewrite `__init__` and `allow_many`**

Replace lines 24-59 of `backend/app/ratelimit.py` with:

```python
    def __init__(self, max_keys: int = 10_000) -> None:
        # At least one key must fit, otherwise every request would evict itself.
        self.max_keys = max(1, max_keys)
        self._events: OrderedDict[str, deque[float]] = OrderedDict()
        self._lock = asyncio.Lock()

    def _evict_stale(self, now: float) -> None:
        while self._events:
            events = next(iter(self._events.values()))
            if events and now - events[-1] <= 3600:
                break
            self._events.popitem(last=False)

    async def allow_many(self, key: str, count: int, per_minute: int, per_hour: int) -> bool:
        """Check capacity for `count` events and append them atomically.

        A new key is only inserted (and an LRU key only evicted) once the
        request has been accepted, so a rejected newcomer cannot displace
        another client's window.
        """
        if count <= 0:
            return True
        now = time.monotonic()
        async with self._lock:
            self._evict_stale(now)
            events = self._events.get(key)
            is_new = events is None
            if is_new:
                events = deque()
            else:
                self._events.move_to_end(key)
                while events and now - events[0] > 3600:
                    events.popleft()
            minute_count = sum(1 for ts in events if now - ts <= 60)
            if minute_count + count > per_minute or len(events) + count > per_hour:
                if not is_new and not events:
                    self._events.pop(key, None)
                return False
            events.extend([now] * count)
            if is_new:
                while len(self._events) >= self.max_keys:
                    self._events.popitem(last=False)
                self._events[key] = events
            return True
```

- [ ] **Step 4: Run the tests to verify they pass**

Run from `backend/`: `python -m pytest tests/test_api_ops.py -q`
Expected: all PASS, including the pre-existing `test_allow_many_is_atomic`, `test_rate_limiter_bounds_key_state`, `test_rate_limiter_evicts_stale_keys`, `test_rejected_request_does_not_consume`.

- [ ] **Step 5: Run the full backend suite and commit**

Run from `backend/`: `python -m pytest -q`
Expected: 180 passed.

```bash
git add backend/app/ratelimit.py backend/tests/test_api_ops.py
git commit -m "fix: clamp limiter max_keys and evict LRU state only for accepted requests"
```

---

### Task 3: Harden the page fetch against encoded bodies and a failing pool close

`_request` sends no `Accept-Encoding`, so a server that compresses anyway returns gzip bytes that `_decode_body` turns into mojibake. Separately, `fetch_page` awaits `pool.aclose()` in a `finally` outside the `except`, so a close failure escapes to callers that expect `None` on any problem.

**Files:**
- Modify: `backend/app/evidence.py:439-512`
- Test: `backend/tests/test_fetch_safety.py`

**Interfaces:**
- Consumes: `FakePool`, `FakeStreamResponse`, `use_pool` from `backend/tests/fake_http.py` (unchanged).
- Produces: `_request` always sends `Accept-Encoding: identity`. `fetch_page` returns `None` for any response whose `content-encoding` is not `identity` or absent. `fetch_page` never raises from `pool.aclose()`.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_fetch_safety.py`:

```python
def test_fetch_page_requests_identity_encoding_on_every_hop(monkeypatch):
    redirect = FakeStreamResponse(status_code=302, headers={"location": "https://www.bbc.com/news/story"})
    page = FakeStreamResponse(body=b"<html>final</html>")
    pool = use_pool(monkeypatch, FakePool([redirect, page]))
    assert _run(evidence.fetch_page("https://www.reuters.com/story")) is not None
    assert len(pool.headers_seen) == 2
    for headers in pool.headers_seen:
        assert headers["Accept-Encoding"] == "identity"


def test_fetch_page_retry_with_browser_headers_keeps_identity_encoding(monkeypatch):
    forbidden = FakeStreamResponse(status_code=403)
    page = FakeStreamResponse(body=b"<html>ok</html>")
    pool = use_pool(monkeypatch, FakePool([forbidden, page]))
    assert _run(evidence.fetch_page("https://www.bbc.com/news/story")) is not None
    assert pool.headers_seen[1]["Accept-Encoding"] == "identity"
    assert pool.headers_seen[1]["User-Agent"].startswith("Mozilla/5.0")


def test_fetch_page_rejects_unsolicited_compressed_body(monkeypatch):
    page = FakeStreamResponse(
        headers={"content-type": "text/html", "content-encoding": "gzip"},
        body=b"\x1f\x8b\x08\x00not really gzip",
    )
    use_pool(monkeypatch, FakePool([page]))
    assert _run(evidence.fetch_page("https://www.bbc.com/news/story")) is None


def test_fetch_page_accepts_explicit_identity_encoding(monkeypatch):
    page = FakeStreamResponse(headers={"content-type": "text/html", "content-encoding": "identity"})
    use_pool(monkeypatch, FakePool([page]))
    assert _run(evidence.fetch_page("https://www.bbc.com/news/story")) is not None


def test_fetch_page_survives_pool_close_failure(monkeypatch):
    class ExplodingClosePool(FakePool):
        async def aclose(self):
            self.closed = True
            raise RuntimeError("close failed")

    pool = use_pool(monkeypatch, ExplodingClosePool([FakeStreamResponse(body=b"<html>ok</html>")]))
    fetched = _run(evidence.fetch_page("https://www.bbc.com/news/story"))
    assert fetched is not None
    assert "ok" in fetched.html
    assert pool.closed is True
```

- [ ] **Step 2: Run the tests to verify they fail**

Run from `backend/`: `python -m pytest tests/test_fetch_safety.py -q`
Expected: `requests_identity_encoding` and `retry_with_browser_headers` FAIL with `KeyError: 'Accept-Encoding'`; `rejects_unsolicited_compressed_body` FAIL because a `FetchedPage` is returned; `survives_pool_close_failure` FAIL with `RuntimeError: close failed`; `accepts_explicit_identity_encoding` PASS already.

- [ ] **Step 3: Implement the changes in `evidence.py`**

Change `_request` so the first line inside the function sets the header:

```python
async def _request(pool, url: str, headers: dict[str, str], max_bytes: int):
    """One validated hop. Returns (status, headers, body_or_None).

    Always asks for an uncompressed body: httpcore does not decode content
    encodings, so a compressed payload would otherwise reach _decode_body as
    raw bytes.
    """
    timeout = settings.fetch_timeout
    extensions = {"timeout": {"connect": timeout, "read": timeout, "write": timeout, "pool": timeout}}
    hop_headers = {**headers, "Accept-Encoding": "identity"}
    async with pool.stream("GET", url, headers=hop_headers, extensions=extensions) as response:
```

(The remainder of `_request` is unchanged.)

In `fetch_page`, immediately after the `content_type` check that rejects non-HTML/plain content (the block ending `return None` after `content-type=%r`), add:

```python
            content_encoding = headers.get("content-encoding", "identity").strip().lower()
            if content_encoding not in {"", "identity"}:
                logger.info("fetch_page: rejecting %r — unsolicited content-encoding=%r", current, content_encoding)
                return None
```

Replace the `finally` block at the end of `fetch_page`:

```python
    finally:
        try:
            await pool.aclose()
        except Exception as e:  # noqa: BLE001 - closing must never mask the fetch outcome
            logger.warning("fetch_page: pool close failed for %r: %s", current, _err(e))
```

- [ ] **Step 4: Run the tests to verify they pass**

Run from `backend/`: `python -m pytest tests/test_fetch_safety.py tests/test_backend.py -q`
Expected: all PASS.

- [ ] **Step 5: Run the full backend suite and commit**

Run from `backend/`: `python -m pytest -q`
Expected: 185 passed.

```bash
git add backend/app/evidence.py backend/tests/test_fetch_safety.py
git commit -m "fix: request identity encoding, reject compressed bodies, and guard pool close"
```

---

### Task 4: Cancel sibling pipelines when a batch claim fails, and add batch regression tests

`check_batch` uses `asyncio.gather` without `return_exceptions`, so when one claim's pipeline raises, the other pipelines keep running to completion even though their results will be discarded. Switch to `asyncio.TaskGroup`, which cancels siblings on first failure, while preserving the ruled all-or-nothing behaviour. Add the regression tests the ledger listed as missing: mixed cached/uncached charging and `not_checkable` inside a batch.

**Files:**
- Modify: `backend/app/main.py:1-9` (module docstring), `backend/app/main.py:389-401`
- Test: `backend/tests/test_api_batch.py`

**Interfaces:**
- Consumes: `_client()`, `_fake_retrieve`, `_stub_llm` helpers already in `test_api_batch.py`; `llm_enabled` fixture from `conftest.py`.
- Produces: no signature changes. `check_batch` still returns `BatchCheckResponse` or raises the first pipeline exception.

- [ ] **Step 1: Write the failing tests**

Append to `backend/tests/test_api_batch.py`:

```python
def test_batch_failure_cancels_sibling_pipelines(monkeypatch, llm_enabled):
    import asyncio

    monkeypatch.setattr(config.settings, "rate_limit_per_minute", 10)
    monkeypatch.setattr(config.settings, "rate_limit_per_hour", 100)
    monkeypatch.setattr(config.settings, "api_token", None)
    _stub_llm(monkeypatch)

    observed = {"cancelled": False}
    failing = "Inflation fell to 2 percent in 2024."
    slow = "Unemployment rose to 9 percent in 2024."

    async def racing_retrieve(claim, *_args, **_kwargs):
        if claim == failing:
            raise RuntimeError("pipeline exploded")
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            observed["cancelled"] = True
            raise
        return await _fake_retrieve()

    monkeypatch.setattr(main, "retrieve_evidence_multi", racing_retrieve)

    import time
    started = time.monotonic()
    response = _client().post("/api/check/batch", json={"claims": [failing, slow]})
    elapsed = time.monotonic() - started

    assert response.status_code == 500
    assert observed["cancelled"] is True
    assert elapsed < 4, f"sibling pipeline was not cancelled promptly ({elapsed:.1f}s)"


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

    monkeypatch.setattr(llm, "normalize_claim", lambda claim: {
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
```

- [ ] **Step 2: Run the tests to verify they fail**

Run from `backend/`: `python -m pytest tests/test_api_batch.py -q`
Expected: `cancels_sibling_pipelines` FAIL on `observed["cancelled"] is True` after roughly five seconds (gather lets the slow sibling finish). The two regression tests should PASS already, which confirms the behaviour they pin; if either fails, stop and report rather than "fixing" the test.

- [ ] **Step 3: Replace `gather` with a `TaskGroup` and update the docstring**

Replace line 400 of `backend/app/main.py` (`await asyncio.gather(...)`) with:

```python
    try:
        async with asyncio.TaskGroup() as group:
            for claim, indices in pending.items():
                group.create_task(run(claim, indices))
    except ExceptionGroup as failures:
        # All-or-nothing by design (see plan ruling): surface the first
        # pipeline failure with its original type so FastAPI's HTTPException
        # handling still applies, and let TaskGroup's cancellation of the
        # remaining siblings stand.
        raise failures.exceptions[0] from failures
```

Update the module docstring at the top of `backend/app/main.py`:

```python
"""Clarity API — FastAPI application.

Endpoints:
  POST /api/check        — Check a factual claim against curated evidence sources
  POST /api/check/batch  — Check 1–10 claims in one request (ordered results,
                           cache-first, one rate-limit unit per uncached claim)
  GET  /api/health       — Health check

Evidence-first invariant is enforced at the serialisation boundary:
no verdict without at least one qualifying citation URL.
"""
```

- [ ] **Step 4: Run the tests to verify they pass**

Run from `backend/`: `python -m pytest tests/test_api_batch.py -q`
Expected: all PASS, and the cancellation test finishes in well under a second.

- [ ] **Step 5: Run the full backend suite and commit**

Run from `backend/`: `python -m pytest -q`
Expected: 188 passed.

```bash
git add backend/app/main.py backend/tests/test_api_batch.py
git commit -m "fix: cancel sibling batch pipelines on first failure and pin batch charging"
```

---

### Task 5: Extension - guard `chunkClaims`, extract and test per-chunk result mapping, drop the dead `error?` type

`chunkClaims(claims, 0)` loops forever. The per-chunk success/failure mapping lives inside the service worker's `checkClaims`, which cannot be unit-tested (Chrome globals), so per-chunk failure isolation has no test. `handlePageCheck` and `handleSingleClaimCheck` declare an `error?` field they never set. The `fetchBatchAssessments` docstring says "up to ten claims" as though it enforced the cap; it does not, the caller does.

**Files:**
- Modify: `src/shared/protocol.ts:266-312`
- Modify: `src/background/worker.ts:142-215`
- Test: `src/shared/settings.test.ts`

**Interfaces:**
- Consumes: `assessmentFromResponse`, `mapTier`, `ClaimCheck`, `Citation`, `BatchCheckResponse` (all already in `protocol.ts`).
- Produces (all exported from `src/shared/protocol.ts`):
  - `chunkClaims(claims: string[], size = 10): string[][]` — same signature; `size < 1` or non-integer is coerced to `Math.max(1, Math.floor(size))`.
  - `mapBackendCitations(backendCitations: Array<Record<string, unknown>>): Citation[]` — moved verbatim from `worker.ts`.
  - `applyBatchOutcome(chunk: string[], outcome: BatchCheckResponse | { error: string } | null, now: () => string = () => new Date().toISOString()): ClaimCheck[]` — returns one `ClaimCheck` per claim in `chunk`, in order.
  - `BACKEND_REJECTED_EXPLANATION(error: string): string` and `OFFLINE_EXPLANATION: string` — the two existing failure strings, unchanged in content.

- [ ] **Step 1: Write the failing tests**

Update the import block at the top of `src/shared/settings.test.ts` to add `applyBatchOutcome` and `mapBackendCitations`:

```ts
import {
  DEFAULT_SETTINGS,
  applyBatchOutcome,
  assessPageUrl,
  chunkClaims,
  fetchBatchAssessments,
  isHostMatch,
  mapBackendCitations,
  mergeHistory,
  normalizeBackendUrl,
  resolveSettings,
} from "./protocol"
```

Add inside the existing `describe("chunkClaims", ...)` block:

```ts
  it("never loops forever on a non-positive or fractional size", () => {
    expect(chunkClaims(["a", "b", "c"], 0)).toEqual([["a"], ["b"], ["c"]])
    expect(chunkClaims(["a", "b", "c"], -5)).toEqual([["a"], ["b"], ["c"]])
    expect(chunkClaims(["a", "b", "c"], 2.9)).toEqual([["a", "b"], ["c"]])
  })
```

Append a new block at the end of the file:

```ts
describe("applyBatchOutcome", () => {
  const now = () => "2026-09-16T00:00:00.000Z"
  const chunk = ["Inflation fell to 2 percent in 2024.", "Unemployment rose to 9 percent in 2024."]
  const citation = { title: "CPI", publisher: "BLS", url: "https://www.bls.gov/cpi/", tier: "primary", published_date: "2024-12-31", snippet: "CPI-U rose 2.9%." }

  it("maps successful results by position and keeps backend verdicts", () => {
    const results = applyBatchOutcome(chunk, {
      results: [
        { claim: chunk[0], assessment: { verdict: "contradicted", confidence: 0.9, explanation: "CPI rose." }, citations: [citation], checked_at: "2026-01-01T00:00:00Z" },
        // A citation is present so the verdict gate keeps the backend's own
        // explanation instead of the generic "no validated citations" text.
        { claim: chunk[1], assessment: { verdict: "unverified", confidence: 0, explanation: "Only secondary sources." }, citations: [citation] },
      ],
    }, now)
    expect(results).toHaveLength(2)
    expect(results[0].verdict).toBe("contradicted")
    expect(results[0].citations[0].sourceTier).toBe("primary")
    expect(results[0].checkedAt).toBe("2026-01-01T00:00:00Z")
    expect(results[1].verdict).toBe("unverified")
    expect(results[1].explanation).toBe("Only secondary sources.")
    expect(results[1].checkedAt).toBe("2026-09-16T00:00:00.000Z")
  })

  it("falls back to the claim text and unverified when a result is missing", () => {
    const results = applyBatchOutcome(chunk, { results: [] }, now)
    expect(results.map((r) => r.claim)).toEqual(chunk)
    expect(results.every((r) => r.verdict === "unverified")).toBe(true)
  })

  it("marks every claim in a rejected chunk with the backend error", () => {
    const results = applyBatchOutcome(chunk, { error: "HTTP 429" }, now)
    expect(results).toHaveLength(2)
    for (const result of results) {
      expect(result.verdict).toBe("unverified")
      expect(result.explanation).toBe("The Clarity backend rejected the request (HTTP 429). Check the backend URL/token in Settings.")
      expect(result.needsHumanReview).toBe(true)
    }
  })

  it("marks every claim in an unreachable chunk as offline", () => {
    const results = applyBatchOutcome(chunk, null, now)
    expect(results[0].explanation).toBe("Offline — the Clarity backend could not be reached. Check your connection or backend URL in Settings.")
    expect(results[1].explanation).toBe(results[0].explanation)
  })

  it("isolates a failed chunk from a successful sibling chunk", () => {
    const good = applyBatchOutcome([chunk[0]], {
      results: [{ claim: chunk[0], assessment: { verdict: "supported", confidence: 0.8, explanation: "ok" }, citations: [citation] }],
    }, now)
    const bad = applyBatchOutcome([chunk[1]], { error: "HTTP 500" }, now)
    expect(good[0].verdict).toBe("supported")
    expect(bad[0].verdict).toBe("unverified")
    expect(bad[0].explanation).toContain("HTTP 500")
  })
})

describe("mapBackendCitations", () => {
  it("drops citations without an http url and maps tiers", () => {
    const mapped = mapBackendCitations([
      { title: "A", url: "https://a.example", tier: "fact_check" },
      { title: "B", url: "javascript:alert(1)", tier: "primary" },
      { title: "C", tier: "primary" },
      { title: "D", url: "https://d.example", tier: "blog" },
    ])
    expect(mapped.map((c) => c.title)).toEqual(["A", "D"])
    expect(mapped[0].sourceTier).toBe("fact_check")
    expect(mapped[1].sourceTier).toBe("secondary_news")
  })
})
```

- [ ] **Step 2: Run the tests to verify they fail**

Run from repo root: `npm test`
Expected: the new `chunkClaims` case FAILS (vitest reports a timeout or the test hangs; if it hangs, stop it with Ctrl-C and treat that as the failure). `applyBatchOutcome` and `mapBackendCitations` blocks FAIL with `is not a function` / missing export errors.

- [ ] **Step 3: Implement in `protocol.ts`**

Replace the `chunkClaims` function and the `fetchBatchAssessments` docstring in `src/shared/protocol.ts`, and add the moved/new helpers. The batch section of the file becomes:

```ts
/* ───────── Batch claim-check contract (extension → backend) ───────── */

/**
 * Split claims into consecutive chunks of at most `size`. The caller owns
 * the backend's 10-claim cap; this helper only slices. A non-positive or
 * fractional size is coerced to at least 1 so the loop always terminates.
 */
export function chunkClaims(claims: string[], size = 10): string[][] {
  const step = Math.max(1, Math.floor(size))
  const chunks: string[][] = []
  for (let index = 0; index < claims.length; index += step) {
    chunks.push(claims.slice(index, index + step))
  }
  return chunks
}

export interface BatchCheckResponse {
  results: Array<{
    claim?: string
    assessment?: { verdict?: string; confidence?: number; explanation?: string }
    citations?: Array<Record<string, unknown>>
    checked_at?: string
  }>
}

/**
 * Post one chunk of claims to the backend's batch route.
 *
 * Does not enforce the backend's 10-claim cap; callers must chunk with
 * `chunkClaims` first. Returns the batch results in input order, an
 * `{ error }` marker for a non-ok HTTP response, or null when the backend
 * could not be reached. A single 120 s budget covers the whole chunk.
 */
export async function fetchBatchAssessments(
  claims: string[],
  settings: AppSettings,
  fetchFn: typeof fetch = fetch,
): Promise<BatchCheckResponse | { error: string } | null> {
  const headers: Record<string, string> = { "Content-Type": "application/json" }
  if (settings.backendToken) headers.Authorization = `Bearer ${settings.backendToken}`
  try {
    const response = await fetchFn(`${normalizeBackendUrl(settings.backendUrl)}/api/check/batch`, {
      method: "POST",
      headers,
      body: JSON.stringify({ claims }),
      signal: AbortSignal.timeout(120000),
    })
    if (!response.ok) return { error: `HTTP ${response.status}` }
    return await response.json() as BatchCheckResponse
  } catch {
    return null
  }
}

export function mapBackendCitations(backendCitations: Array<Record<string, unknown>>): Citation[] {
  return backendCitations
    .filter((c) => c.url && typeof c.url === "string" && c.url.startsWith("http"))
    .map((c) => ({
      title: String(c.title ?? "Untitled"),
      publisher: String(c.publisher ?? c.tier ?? "unknown"),
      url: String(c.url),
      publishedDate: String(c.published_date ?? c.publishedDate ?? ""),
      snippet: String(c.snippet ?? "").slice(0, 800),
      sourceTier: mapTier(String(c.tier ?? "secondary_news")),
    }))
}

export const OFFLINE_EXPLANATION =
  "Offline — the Clarity backend could not be reached. Check your connection or backend URL in Settings."

export function BACKEND_REJECTED_EXPLANATION(error: string): string {
  return `The Clarity backend rejected the request (${error}). Check the backend URL/token in Settings.`
}

/**
 * Turn one chunk's batch outcome into a ClaimCheck per claim, in chunk order.
 *
 * A successful outcome is mapped by position; a missing entry degrades to an
 * unverified result for that claim. A rejected or unreachable chunk marks
 * every claim in it unverified with the matching explanation, and never
 * affects any other chunk.
 */
export function applyBatchOutcome(
  chunk: string[],
  outcome: BatchCheckResponse | { error: string } | null,
  now: () => string = () => new Date().toISOString(),
): ClaimCheck[] {
  if (outcome && "results" in outcome) {
    return chunk.map((claim, index) => {
      const raw = outcome.results[index]
      return assessmentFromResponse({
        claim: String(raw?.claim ?? claim),
        verdict: String(raw?.assessment?.verdict ?? "unverified"),
        confidence: Number(raw?.assessment?.confidence ?? 0),
        explanation: String(raw?.assessment?.explanation ?? "No validated citations could be retrieved for this claim."),
        citations: mapBackendCitations(raw?.citations ?? []),
        checkedAt: String(raw?.checked_at ?? now()),
      })
    })
  }
  const explanation = outcome && "error" in outcome
    ? BACKEND_REJECTED_EXPLANATION(outcome.error)
    : OFFLINE_EXPLANATION
  return chunk.map((claim) => assessmentFromResponse({
    claim,
    verdict: "unverified",
    confidence: 0,
    explanation,
    citations: [],
    checkedAt: now(),
  }))
}
```

- [ ] **Step 4: Update `worker.ts` to use the shared helper and drop the dead `error?`**

In `src/background/worker.ts`:

1. Add `applyBatchOutcome` to the value import list from `../shared/protocol.js` (the list that currently includes `chunkClaims` and `fetchBatchAssessments`). After step 3 and 4 below, `assessmentFromResponse` and `mapTier` are no longer used in `worker.ts`, and `Citation` is no longer used in the type import; remove all three. `tsconfig.json` does not set `noUnusedLocals`, so the build will not catch these for you: verify with `git grep -nE "assessmentFromResponse|mapTier|Citation" src/background/worker.ts`, which must return only the import lines you are about to delete.
2. Change the two handler signatures:

```ts
async function handlePageCheck(payload: PagePayload, maxClaims = 10): Promise<{ claims: ClaimCheck[] }> {
```

```ts
async function handleSingleClaimCheck(claimText: string): Promise<{ claims: ClaimCheck[] }> {
```

The `.catch((err) => sendResponse({ error: err.message }))` paths in the message listener are what actually produce `{ error }`, and they are untouched.

3. Replace the body of the `if (pending.length > 0) { ... }` block inside `checkClaims` with:

```ts
  if (pending.length > 0) {
    const settings = await getSettings()
    await Promise.all(
      chunkClaims(pending, 10).map(async (chunk) => {
        const outcome = await fetchBatchAssessments(chunk, settings)
        const results = applyBatchOutcome(chunk, outcome)
        chunk.forEach((claim, index) => {
          claimCache.set(claim, { result: results[index], timestamp: Date.now() })
          resolved.set(claim, results[index])
        })
      }),
    )
  }
```

The cache and `resolved` map stay keyed on the outgoing `claim` string (chunk position), exactly as before the refactor. `applyBatchOutcome` may set `result.claim` from the backend's echoed `raw.claim`; that value is for display only and must not become the cache key.

4. Delete the `mapBackendCitations` function from `worker.ts` (it now lives in `protocol.ts`).

- [ ] **Step 5: Run the tests, typecheck, and build**

Run from repo root:

```bash
npm test
npm run build
```

Expected: all tests PASS (22 + 7 new = 29), build green with no TypeScript errors.

- [ ] **Step 6: Commit**

```bash
git add src/shared/protocol.ts src/shared/settings.test.ts src/background/worker.ts
git commit -m "fix: guard chunkClaims size and make per-chunk batch mapping testable"
```

---

### Task 6: Bring the README back in line with the code

The README badge and quickstart counts have drifted (badge says 182, quickstart says 20 extension tests; actual is 22 before this plan). The rate-limit paragraph says "no partial charging" but a 20-claim scan is two independent requests, the second of which can be refused after the first is charged. The lock-regeneration section omits installing pip-tools into the 3.12 interpreter.

**Files:**
- Modify: `README.md:12`, `README.md:90-98`, `README.md:171`, `README.md:212`, `README.md:218`

**Interfaces:** none.

- [ ] **Step 1: Get the real test counts**

Run from repo root:

```bash
(cd backend && python -m pytest -q 2>&1 | tail -1)
npm test 2>&1 | grep -E "Tests +[0-9]+ passed"
```

Record the two numbers (expected after Tasks 1-5: backend 188, extension 29, total 217). Use the numbers the commands actually print, not these.

- [ ] **Step 2: Update the badge and quickstart lines**

Line 12: change `tests-182%20passing` to `tests-<total>%20passing`.

Line 212: change `# 20 tests — extension, runs in ~190ms` to `# <extension count> tests — extension, runs in under a second`.

Line 218: change `# 162 tests — backend` to `# <backend count> tests — backend`.

- [ ] **Step 3: Fix the rate-limit wording**

Replace the final clause of the paragraph on line 171, from `so no per-claim request fan-out and no partial charging.` to:

```
so there is no per-claim request fan-out. Each batch request is charged and accepted or refused as a unit; a scan larger than 10 claims is sent as two independent batch requests, so the second can be refused with 429 after the first has been charged and answered.
```

- [ ] **Step 4: Add the pip-tools install step**

In the "Locked dependencies" section (around lines 90-98), insert before the two `python3.12 -m piptools compile` lines:

```bash
python3.12 -m pip install pip-tools
```

so the fenced block reads:

```bash
python3.12 -m pip install pip-tools
python3.12 -m piptools compile --generate-hashes --output-file requirements.txt requirements.in
python3.12 -m piptools compile --generate-hashes --allow-unsafe --output-file requirements-dev.txt requirements-dev.in
```

- [ ] **Step 5: Verify and commit**

Run from repo root: `git diff --stat README.md` and confirm only the intended lines changed. Then:

```bash
git add README.md
git commit -m "docs: refresh test counts, batch charging wording, and pip-tools install step"
```

---

## Deferred items intentionally left out

- **Global batch semaphore** and **`_decode_body` charset handling**: see Rulings above.
- **Click 8.5 `--no-index` header drift on lock regeneration** and **dev lock self-upgrading pip under `--allow-unsafe`**: these are properties of pip-tools output, not of this codebase. Revisit when the locks are next regenerated.
- **`build_pool` defaults differing from the replaced httpx defaults**: the ledger recorded this as informational; httpcore's pool defaults (10 connections, no keepalive expiry) are appropriate for a pool that is created and closed per fetch.
- **`delegate or` idiom in `PublicOnlyBackend.__init__`**: cosmetic, no behavioural impact, not worth a commit.

## Self-Review Notes

- Coverage: every ledger "minor (deferred)" line is either implemented in Tasks 1-6 or listed above with a reason.
- Types: `embedded_ipv4` is used with the same name in Task 1 tests and implementation. `applyBatchOutcome`, `mapBackendCitations`, `OFFLINE_EXPLANATION`, `BACKEND_REJECTED_EXPLANATION` are defined in Task 5 Step 3 and consumed in Task 5 Steps 1 and 4 with matching signatures.
- Test-count arithmetic: Task 1 adds 16 (6 + 2 + 8 parametrised cases), Task 2 adds 2, Task 3 adds 5, Task 4 adds 3, Task 5 adds 7 (1 new `chunkClaims` case + 5 `applyBatchOutcome` cases + 1 `mapBackendCitations` case). Running totals in the "Expected" lines follow from 162 and 22. Task 6 tells the executor to use the printed numbers, not these.
