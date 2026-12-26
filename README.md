<div align="center">
  <img src="src/icons/icon.svg" width="80" alt="Clarity logo" />
  <h1 align="center">Clarity</h1>
  <p align="center"><strong>Evidence for what you read.</strong></p>
  <p align="center">
    A Chrome extension that checks factual claims against authoritative sources.
    <br />
    Fights misinformation by <strong>showing evidence</strong>, not telling you what to believe.
  </p>
  <p align="center">
    <img src="https://img.shields.io/badge/version-0.2.0-blue.svg" alt="Version" />
    <img src="https://img.shields.io/badge/Chrome-MV3-yellow.svg" alt="MV3" />
    <img src="https://img.shields.io/badge/license-MIT-lightgrey.svg" alt="License" />
  </p>
  <br />
</div>

## Why Clarity?

Every day, we read articles, watch YouTube videos, and scroll through social media where people make factual claims. Some are true. Some are misleading. Some are outright false. The hard part? **You can't fact-check everything yourself.**

Clarity sits in your browser sidebar and does the legwork — it reads the page, identifies checkable claims, finds evidence from curated authoritative sources, and presents a transparent assessment with citations.

**It never tells you what to believe. It shows you the evidence so you can decide.**

## How it works

1. **Open** any article, post or YouTube video
2. **Click** the Clarity icon → the side panel opens
3. **Press** "Check claims on this page" → Clarity picks out the most checkable sentences and lists them
4. **Review** each claim as its result arrives: the verdict, and the passage from each source that supports or contradicts it. If a sentence needed its country or year filled in from the page, "Checked as" shows how it was read

To check one sentence, select it, right-click and choose **Check this claim with Clarity**. For a YouTube video, open its transcript first ("…more", then "Show transcript").

Chrome gives Clarity access to a page only when you click its icon. After you move to another site, Clarity asks you to click the icon again.

## Verdict system

Clarity uses five verdicts — none of them claim absolute truth:

| Verdict | What it means |
|---|---|
| **Supported** | The available evidence backs this claim |
| **Contradicted** | The available evidence contradicts this claim |
| **Misleading** | The claim omits important context (requires 2+ independent sources) |
| **Unverified** | No primary or fact-check source was found that settles it |
| **Not checkable** | This is an opinion, prediction, or value statement |

> **No citations? No verdict.** Clarity will never show Supported, Contradicted, or Misleading without at least one cited primary or fact-check source that itself points that way. Without evidence, the answer is always **Unverified** — and that's honest.

## Source quality

Not all sources are equal. Clarity ranks them by authority and independence:

| Tier | Sources |
|---|---|
| **Primary** | Government statistics, WHO, CDC, legislation, central banks, court filings, leading journals, Cochrane reviews |
| **Fact check** | Reuters, AP, PolitiFact, Snopes, FactCheck.org, Full Fact |
| **Research paper** | Papers in PubMed and PubMed Central (shown as evidence, but one study is never enough for a verdict) |
| **Secondary** | BBC, Guardian, NYT (shown as evidence, but never enough for a verdict) |

Unverified blogs, anonymous forum posts, AI-generated content, and social media are never used as evidence.

## Backend

The evidence retrieval backend is a standalone FastAPI service at `backend/`. It needs two things from you: an AI model to compare sources with claims, and a web search. The search is included.

```bash
cd backend
cp .env.example .env         # set CLARITY_LLM_PROVIDER, CLARITY_LLM_API_KEY and CLARITY_LLM_MODEL
docker compose up --build    # the API on http://localhost:8080, plus a private SearXNG for search
```

Then open the extension's Settings and press **Test connection**. It says whether verdicts are possible, and if not, what is missing.

**Fail closed:** a verdict is only issued when evidence is fetched and classified. Without a configured model, every claim is **Unverified**, and the sources found are still shown. Clarity never fabricates support.

### Search

Clarity never treats a search snippet as evidence. Search only discovers candidate URLs; every displayed citation is fetched, source-tiered, passage-classified, and validated.

| Source | Key | Covers |
|---|---|---|
| **SearXNG** (`CLARITY_SEARXNG_URL`) | none | The whole web. Started and connected by `docker compose up`. |
| **Brave** (`CLARITY_BRAVE_SEARCH_API_KEY`) | required | The whole web. Use it, or an alternative below, for shared or heavy use. |
| SerpAPI (`CLARITY_SERPAPI_KEY`), Google (`CLARITY_GOOGLE_API_KEY` + `CLARITY_GOOGLE_CSE_ID`) | required | The whole web. |
| BLS, World Bank, FactCheck.org | none | Built in. US inflation, ten annual statistics by country, and published fact checks. |
| Bing News RSS, DuckDuckGo Lite | none | Fallbacks. News only, and often blocked. On their own they rarely settle a claim. |

SearXNG asks free search engines on your behalf, and they throttle bursts of requests. It suits one person checking pages now and then. If claims start coming back with no sources, wait a few minutes or add a Brave key; the sources are combined.

SearXNG is licensed under AGPL-3.0. Clarity runs the published image, unmodified, as a separate service.

### Without Docker Compose

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8080
```

This has no web search until you set one of the search variables above in `.env`. `backend/.dockerignore` excludes `.env`, so credentials are passed at runtime and are never baked into the image.

**Locked dependencies:** `requirements.in` and `requirements-dev.in` hold top-level dependencies; `requirements.txt` and `requirements-dev.txt` are hash-pinned locks generated with pip-tools. After editing a `.in` file, regenerate under Python 3.12 (the lock target; pip-compile resolves against the interpreter it runs on, and current pip-tools has no `--python-version` flag):

```bash
cd backend
python3.12 -m pip install pip-tools
python3.12 -m piptools compile --generate-hashes --output-file requirements.txt requirements.in
python3.12 -m piptools compile --generate-hashes --allow-unsafe --output-file requirements-dev.txt requirements-dev.in
```

`--allow-unsafe` is needed for the dev lock because pip-tools otherwise leaves `pip` and `setuptools` unpinned, which breaks `--require-hashes` installs. Docker and CI install only the lock files with `--require-hashes`, and CI runs `pip-audit` and `npm audit`.

**Endpoints:**
- `POST /api/check` — Check a claim. Request: `{"claim": "..."}` → Response with citations and assessment
- `POST /api/check/batch` — Check 1–10 claims in one request. Request: `{"claims": ["...", ...]}` → `{"results": [...]}` in input order; charges one rate-limit unit per uncached claim
- `GET /api/health` — Health check
- `GET /` — The landing page, with the address to enter in the extension's Settings
- `GET /api/metrics` — Per-process operational counters (see [Operational metrics](#operational-metrics) below)

**Evidence pipeline:** Normalize claim → LLM-generated search queries → Look up official statistics and search, trying a further query only if the last found too few authoritative pages → If no trusted source settles the claim, search once more for published fact checks → Merge and deduplicate candidate URLs *before* fetching (a URL surfaced by more than one generated query is fetched and classified once, not once per query) → Fetch pages → Extract relevant passages → Classify source tier → Deduplicate and rank → the configured LLM classifies passages and synthesizes a constrained verdict. The "misleading" verdict's 2-independent-sources rule also collapses citations under common ownership (e.g. bbc.co.uk/bbc.com, or PolitiFact/its owner the Poynter Institute) so they can't satisfy the requirement together.

### LLM providers

Clarity sends LLM traffic to any provider that exposes the OpenAI Chat Completions API. Three values configure it: base URL, API key, and model. Named presets supply the base URL.

| Provider | Preset | Base URL | Key |
|---|---|---|---|
| OpenAI | `openai` | `https://api.openai.com/v1` | required |
| DeepSeek | `deepseek` | `https://api.deepseek.com/v1` | required |
| Groq | `groq` | `https://api.groq.com/openai/v1` | required |
| OpenRouter | `openrouter` | `https://openrouter.ai/api/v1` | required |
| Together | `together` | `https://api.together.xyz/v1` | required |
| Mistral | `mistral` | `https://api.mistral.ai/v1` | required |
| xAI | `xai` | `https://api.x.ai/v1` | required |
| Perplexity | `perplexity` | `https://api.perplexity.ai` | required |
| Ollama | `ollama` | `http://localhost:11434/v1` | not required |
| LM Studio | `lmstudio` | `http://localhost:1234/v1` | not required |
| llama.cpp | `llamacpp` | `http://localhost:8080/v1` | not required |
| vLLM | `vllm` | `http://localhost:8000/v1` | not required |
| Bifrost (gateway) | `bifrost` | `http://localhost:8081/v1` | required |
| Anything else | `custom` | set `CLARITY_LLM_BASE_URL` | required |

```bash
# Example: OpenAI
CLARITY_LLM_PROVIDER=openai
CLARITY_LLM_API_KEY=sk-...
CLARITY_LLM_MODEL=gpt-4o

# Example: DeepSeek
CLARITY_LLM_PROVIDER=deepseek
CLARITY_LLM_API_KEY=sk-...
CLARITY_LLM_MODEL=deepseek-chat

# Example: Groq
CLARITY_LLM_PROVIDER=groq
CLARITY_LLM_API_KEY=gsk_...
CLARITY_LLM_MODEL=llama-3.3-70b-versatile

# Example: Azure OpenAI, through its OpenAI-compatible v1 endpoint
CLARITY_LLM_PROVIDER=custom
CLARITY_LLM_BASE_URL=https://<your-resource>.openai.azure.com/openai/v1
CLARITY_LLM_API_KEY=...
CLARITY_LLM_MODEL=<deployment name>
CLARITY_LLM_MAX_TOKENS_PARAM=max_completion_tokens

# Example: OpenRouter with attribution headers
CLARITY_LLM_PROVIDER=openrouter
CLARITY_LLM_API_KEY=sk-or-...
CLARITY_LLM_MODEL=deepseek/deepseek-chat
CLARITY_LLM_EXTRA_HEADERS={"HTTP-Referer":"https://github.com/Boann-Tech/Clarity"}

# Example: local Ollama
CLARITY_LLM_PROVIDER=ollama
CLARITY_LLM_MODEL=llama3.1

# Example: Bifrost gateway (preset base URL http://localhost:8081/v1;
# set CLARITY_LLM_BASE_URL to point at a remote host)
CLARITY_LLM_PROVIDER=bifrost
CLARITY_LLM_API_KEY=your-bifrost-key
CLARITY_LLM_MODEL=deepseek-pro
```

If a model rejects `max_tokens`, `temperature` or JSON mode, Clarity retries without it and remembers for later calls. Setting `CLARITY_LLM_MAX_TOKENS_PARAM=max_completion_tokens` avoids the first refusal. If the model does not respond at all, the claim is **Unverified**, the panel says why, and the result is not cached.

**Migration from Bifrost-only config:** rename `CLARITY_BIFROST_API_KEY`/`CLARITY_BIFROST_BASE_URL`/`CLARITY_BIFROST_MODEL` to `CLARITY_LLM_API_KEY`/`CLARITY_LLM_BASE_URL`/`CLARITY_LLM_MODEL`, and set `CLARITY_LLM_PROVIDER=bifrost` (or `custom` with the same base URL).

### API security

- **Optional bearer token:** set `CLARITY_API_TOKEN` on the backend, then paste the same value into the extension's Settings **Backend token** field. When configured, `/api/check` and `/api/check/batch` require `Authorization: Bearer <token>` and return 401 otherwise.
- **Rate limits:** `CLARITY_RATE_LIMIT` requests per minute (default 60) and `CLARITY_RATE_LIMIT_HOUR` requests per hour (default 500), per client IP; exceeding them returns 429. Cache hits are free — only uncached claims consume units, so a first scan of a 10-claim page costs 10 units and the defaults are sized for it. The extension sends each claim as its own one-claim `POST /api/check/batch` request, three at a time, so results appear as they are ready and a slow or refused claim affects only itself. This charges the same units as one large batch.
- **Behind a reverse proxy:** by default the client IP used for rate limiting is the direct socket peer, so a proxy in front of Clarity would make every client share one bucket (the proxy's IP). Set `CLARITY_TRUSTED_PROXY_HOPS` to the number of trusted proxies in front of Clarity (usually `1`) to read the real client IP from `X-Forwarded-For` instead. Only raise this for a header your own infrastructure sets — trusting more hops than actually exist lets a client spoof its rate-limit identity.
- **Deploy extension and backend together:** a new extension works with an older backend, but shows every source as "Related", because only 3.1 and later say which way a source points.
- **Response cache:** `CLARITY_CACHE_TTL` seconds (default 1800) controls how long checked-claim responses are cached. A check that found no sources is kept for at most 2 minutes, and one the model did not answer is not kept.
- **Shared cache/rate-limit backend for multiple workers or replicas:** by default the cache and rate limiter are in-memory and per-process — fine for one worker, but each additional worker or replica gets its own cache (more misses) and its own rate-limit counters (the effective limit multiplies by worker count). Set `CLARITY_REDIS_URL` (e.g. `redis://localhost:6379/0`) and `pip install redis` to share both across every process instead. Optional and off by default; if the package isn't installed or the client can't be constructed, Clarity logs a warning and falls back to the in-memory backends rather than failing to start. A Redis outage fails the rate limiter open (not closed) and the cache to a miss — availability over strict enforcement.
- **No baked secrets:** `backend/.dockerignore` excludes `.env`; pass it at runtime with `docker run --env-file backend/.env`.
- **Network egress guard with accepted residuals:** fetches are allowlisted to curated registry domains and every redirect hop is re-validated against the same rules. The transport pins each connection to the resolved addresses, so the DNS-rebinding TOCTOU the earlier README described is closed; private, link-local and non-global answers are rejected, and so are IPv6 answers that embed a non-public IPv4 via IPv4-mapped, 6to4, IPv4-compatible or the NAT64 well-known prefix. Two residuals are accepted rather than guarded: ISATAP addresses and NAT64 with a network-specific (non-well-known) prefix, both of which only matter if the backend's own network runs such a gateway. Run the backend on a network without one, or add those prefixes to the egress guard before exposing it.

### Operational metrics

`GET /api/metrics` reports per-process counters: cache hit/miss, verdict distribution, rate-limit rejections, and LLM call counts + average latency by role (`normalize`, `classify`, `verdict`). Unauthenticated by default, matching `/api/health`; like the in-memory cache and rate limiter, counters are per-process and reset on restart — scrape each replica separately for a fleet-wide view. Firewall it separately from `/api/health` if you'd rather not expose call-volume counts publicly.

### Pipeline logging

`CLARITY_LOG_LEVEL=INFO` (the default) logs every stage of a claim check: each search backend's result count (or why it returned nothing — blocked, no key, request failure), each candidate URL's fetch outcome, and the final verdict/citation count. This requires an explicit `logging.basicConfig()` call at startup (in `app/config.py`) — uvicorn's own logging setup only configures its `uvicorn.*` loggers and never touches the root logger, so without this, `clarity.*` `INFO` logs silently vanish (Python's fallback handler only surfaces `WARNING`+) while `WARNING`/`ERROR` logs keep working, which is a confusing thing to debug from the outside. Set `CLARITY_LOG_LEVEL=WARNING` to quiet it down to failures only.

## Architecture

```
src/
├── shared/claims.ts         — Finds the most checkable sentences on a page
├── shared/checker.ts        — Runs checks a few at a time and reports each result
├── shared/protocol.ts       — Types, verdict contracts, evidence-before-verdict logic
├── content/extractor.ts     — Reads the page's text and highlights checked claims
├── background/worker.ts     — Service worker: opens the panel, right-click menu
└── panel/                   — Side panel UI (HTML + controller)

backend/app/
├── main.py                  — API, caching, the final evidence check
├── evidence.py              — Search, fetching, ranking
├── connectors.py            — World Bank and FactCheck.org lookups
├── text.py                  — Page text and the passage that bears on a claim
├── llm.py                   — Model calls: normalise, classify, explain
├── verdict.py               — Verdict rules
├── sources.py               — Curated source registry
└── site/                    — The landing page: plain HTML, CSS and one script, no build step
```

Key design decisions:

- **Privacy by design:** Text is only extracted when you click "Check claims" — never automatically. Claims are picked out in the browser, and only those sentences are sent to the backend, with the page's title, publication date and site name (never its full address) so that "prices fell in August" can be understood. The backend passes them to your search and model providers. No data leaves without your action. No cookies, full DOM, or browsing history is ever collected.
- **No bundled secrets:** The extension ships with no API keys or service credentials. The backend URL and optional API token are entered in Settings and stored locally.
- **Evidence before verdict:** The protocol contract enforces that a verdict requires fetched-and-validated source citations. The LLM can't fabricate a conclusion.
- **No remote code:** All logic is bundled. No eval, no remote scripts, no CSP violations.

## Quick start

### Install from source

```bash
git clone https://github.com/Boann-Tech/Clarity
cd Clarity
npm install
npm test
npm run build     # → dist/
```

Start the [backend](#backend), then load the extension in Chrome:
1. Go to `chrome://extensions`
2. Enable **Developer mode** (top-right toggle)
3. Click **Load unpacked**
4. Select the `dist/` directory

Click the Clarity icon in the toolbar to open the side panel.

To run the backend tests: `cd backend && pip install -r requirements-dev.txt && python3 -m pytest -q`

## Status

**Phase 1** ✅ — Extension UI, text extraction, verdict protocol, build pipeline
**Phase 2** ✅ — Backend API (FastAPI), evidence retrieval, source tiering, verdict calculation, Docker
**Phase 3** 🏗️ — Cross-platform support (Twitter, Reddit, Facebook), claim history, user settings
**Phase 4** — Audio transcription, multi-language, breaking-news monitoring

## Contributing

Contributions are welcome. Open an issue or PR. Please keep the evidence-before-verdict principle sacred — no verdict without a sourced citation.

## License

MIT — BoannTech, Dundalk, Co. Louth.