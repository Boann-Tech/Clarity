"""Evidence retrieval — search, fetch, and extract relevant passages.

Phases:
  1. Direct figures from official APIs (BLS, World Bank), and web search
  2. Page fetch, on curated domains only
  3. Selection of the passage that bears on the claim (text.py)
  4. Source tiering via sources.py
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from urllib.parse import parse_qs, urljoin, urlparse

import defusedxml.ElementTree as ET
import httpx
from app.config import settings
from app.connectors import MONTHS, month_in, search_factcheck_org, search_world_bank, years_in
from app.egress import build_pool
from app.sources import classify_domain, deduplicate_and_rank, url_host
from app.text import extract_text_from_html, find_passage
from app.verdict import qualifying_citations

logger = logging.getLogger("clarity.evidence")


def _err(e: BaseException) -> str:
    """Format an exception for logging, including cases where str(e) is
    empty. Several httpcore/anyio exceptions (timeouts, EndOfStream,
    ClosedResourceError) are raised with no message at all, so `%s`-ing them
    directly logs nothing useful — just the exception type, with no way to
    tell a timeout from a connection reset.
    """
    text = str(e)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


# ── Search backends ──


def parse_ddg_results(html: str, max_results: int) -> list[dict]:
    results = []
    seen = set()
    pattern = re.compile(
        r'<a([^>]*class=["\'][^"\']*result-link[^"\']*["\'][^>]*)>(.*?)</a>',
        re.IGNORECASE | re.DOTALL,
    )
    for attrs, title_html in pattern.findall(html):
        if len(results) >= max_results:
            break
        href_match = re.search(r'href=["\']([^"\']+)["\']', attrs, re.IGNORECASE)
        if not href_match:
            continue
        href = href_match.group(1)
        if href.startswith("//"):
            href = "https:" + href
        parsed = urlparse(href)
        if "duckduckgo.com" in parsed.netloc:
            uddg = parse_qs(parsed.query).get("uddg")
            if not uddg:
                continue
            href = uddg[0]
        if not href.startswith(("http://", "https://")) or href in seen:
            continue
        title = re.sub(r"<[^>]+>", "", title_html).strip()
        if not title:
            continue
        seen.add(href)
        results.append({"title": title, "url": href, "snippet": "", "source": "duckduckgo"})
    return results


# Once DuckDuckGo answers with a challenge it keeps doing so for a while.
# Asking again for every query of every claim only adds delay.
DDG_COOLDOWN_SECONDS = 600
_ddg_blocked_until = 0.0


async def search_ddg(query: str, max_results: int = 10) -> list[dict]:
    """Search DuckDuckGo via the lite API (no API key needed)."""
    global _ddg_blocked_until
    if time.monotonic() < _ddg_blocked_until:
        return []
    url = "https://lite.duckduckgo.com/lite/"
    headers = {
        "User-Agent": settings.user_agent,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    data = {"q": query}

    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            resp = await client.post(url, headers=headers, data=data)
            # DDG returns HTTP 202 with a challenge/interstitial page when it
            # blocks automated Lite search. Treat it as unavailable, never as
            # an empty-but-valid result set. This is common from datacenter/
            # server IPs (e.g. a Docker host), not just misconfiguration.
            if resp.status_code != 200 or "duckduckgo.com" not in str(resp.url):
                logger.info(
                    "DDG search blocked or unavailable (status=%s) for %r — "
                    "treating as 0 results, not an error",
                    resp.status_code, query[:60],
                )
                _ddg_blocked_until = time.monotonic() + DDG_COOLDOWN_SECONDS
                return []
            resp.raise_for_status()
    except Exception as e:
        logger.warning("DDG search failed for %r: %s", query[:60], _err(e))
        _ddg_blocked_until = time.monotonic() + DDG_COOLDOWN_SECONDS
        return []

    results = parse_ddg_results(resp.text, max_results)
    logger.info("DDG search: %d result(s) for %r", len(results), query[:60])
    return results


def _unwrap_bing_news_link(link: str) -> str:
    """Bing News RSS wraps each item in an apiclick.aspx tracking redirect
    with the real destination in its `url` query param. Unwrap it so
    downstream domain classification sees the actual publisher, not bing.com.
    """
    parsed = urlparse(link)
    if parsed.netloc.endswith("bing.com"):
        target = parse_qs(parsed.query).get("url")
        if target:
            return target[0]
    return link


async def search_bing_rss(query: str, max_results: int = 10) -> list[dict]:
    """Search Bing News's RSS endpoint as a no-key fallback.

    Bing's classic `/search?format=rss` web-search RSS feed has been
    decommissioned — Microsoft now serves an unrelated generic content feed
    at that URL, dynamically retitled with the query but not actually driven
    by it. `/news/search?format=RSS` is still live and query-relevant, so
    that's what this hits. It is deliberately a fallback, not a primary
    evidence source: news-only coverage, and returned URLs still pass through
    Clarity's trusted-domain allowlist before anything is fetched or cited.
    """
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            response = await client.get(
                "https://www.bing.com/news/search",
                params={"format": "RSS", "q": query},
                headers={"User-Agent": settings.user_agent},
            )
            response.raise_for_status()
            if len(response.content) > 1_000_000:
                logger.info("Bing News RSS response for %r exceeded 1MB — treating as unavailable", query[:60])
                return []
        root = ET.fromstring(response.content)
    except Exception as e:
        logger.warning("Bing News RSS search failed for %r: %s", query[:60], _err(e))
        return []

    results = []
    for item in root.findall(".//item"):
        link = _unwrap_bing_news_link((item.findtext("link") or "").strip())
        title = (item.findtext("title") or "").strip()
        snippet = (item.findtext("description") or "").strip()
        if link and title:
            results.append({
                "title": title,
                "url": link,
                "snippet": snippet,
                "source": "bing_rss",
            })
        if len(results) >= max_results:
            break
    logger.info("Bing News RSS search: %d result(s) for %r", len(results), query[:60])
    return results


async def search_brave(query: str, max_results: int = 10) -> list[dict]:
    """Search Brave's web API when a production key is configured."""
    if not settings.brave_search_api_key:
        return []
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            response = await client.get(
                "https://api.search.brave.com/res/v1/web/search",
                params={"q": query, "count": min(max_results, 20)},
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": settings.brave_search_api_key,
                },
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as e:
        logger.warning("Brave search failed for %r: %s", query[:60], _err(e))
        return []
    results = [
        {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("description", ""),
            "source": "brave_search",
        }
        for item in payload.get("web", {}).get("results", [])
        if item.get("url")
    ][:max_results]
    logger.info("Brave search: %d result(s) for %r", len(results), query[:60])
    return results


async def search_serpapi(query: str, max_results: int = 10) -> list[dict]:
    """Search SerpAPI's Google engine when a production key is configured."""
    if not settings.serpapi_key:
        return []
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            response = await client.get(
                "https://serpapi.com/search.json",
                params={
                    "engine": "google",
                    "q": query,
                    "api_key": settings.serpapi_key,
                    "num": min(max_results, 10),
                },
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as e:
        logger.warning("SerpAPI search failed for %r: %s", query[:60], _err(e))
        return []
    results = [
        {
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "snippet": item.get("snippet", ""),
            "source": "serpapi",
        }
        for item in payload.get("organic_results", [])
        if item.get("link")
    ][:max_results]
    logger.info("SerpAPI search: %d result(s) for %r", len(results), query[:60])
    return results


async def search_searxng(query: str, max_results: int = 10) -> list[dict]:
    """Search a self-hosted SearXNG instance: broad web search with no key.

    The instance must allow JSON output (`search.formats` in its settings).
    """
    if not settings.searxng_url:
        return []
    try:
        # SearXNG waits for several engines, so it is slower than one API.
        async with httpx.AsyncClient(timeout=max(settings.fetch_timeout, 15)) as client:
            response = await client.get(
                f"{settings.searxng_url.rstrip('/')}/search",
                params={"q": query, "format": "json"},
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as e:
        logger.warning("SearXNG search failed for %r: %s", query[:60], _err(e))
        return []
    results = [
        {
            "title": item.get("title", ""),
            "url": item.get("url", ""),
            "snippet": item.get("content", ""),
            "source": "searxng",
        }
        for item in payload.get("results", [])
        if item.get("url")
    ][:max_results]
    logger.info("SearXNG search: %d result(s) for %r", len(results), query[:60])
    if not results and payload.get("unresponsive_engines"):
        logger.warning("SearXNG found nothing and its engines are failing: %s", payload["unresponsive_engines"])
    return results


US_MARKERS = re.compile(r"\b(?-i:US)\b|\bU\.S\.|\b(?:usa|united states|american?)\b", re.IGNORECASE)
INFLATION_MARKERS = re.compile(r"\b(?:inflation|cpi|consumer prices?)\b", re.IGNORECASE)
# The Act shares a name with the statistic and nothing else.
NOT_INFLATION = re.compile(r"\binflation reduction act\b", re.IGNORECASE)


async def search_bls_cpi(claim: str) -> list[dict]:
    """US consumer price inflation straight from the public BLS API.

    Inflation is quoted for a month, as a year's peak, or as a year-end
    figure, and these differ widely (2022: 9.1% in June, 6.5% in December).
    The evidence states every one of them that applies, each labelled, so a
    true claim about one is never set against a figure for another.
    """
    subject = NOT_INFLATION.sub(" ", claim)
    if not US_MARKERS.search(subject) or not INFLATION_MARKERS.search(subject):
        return []

    this_year = datetime.now(timezone.utc).year
    years = [year for year in years_in(claim) if year <= this_year]
    year = max(years) if years else this_year
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            response = await client.get(
                "https://api.bls.gov/publicAPI/v2/timeseries/data/CUUR0000SA0",
                params={"startyear": str(year - 2), "endyear": str(year)},
                headers={"User-Agent": settings.user_agent},
            )
            response.raise_for_status()
            payload = response.json()
    except Exception as e:
        logger.warning("BLS CPI API request failed: %s", _err(e))
        return []

    try:
        if payload.get("status") != "REQUEST_SUCCEEDED":
            logger.info("BLS CPI API returned status=%r, not evidence for this claim", payload.get("status"))
            return []
        series = payload.get("Results", {}).get("series", [])
        index = {
            (int(point["year"]), int(point["period"][1:])): float(point["value"])
            for point in (series[0].get("data", []) if series else [])
            if point.get("period") in {f"M{month:02d}" for month in range(1, 13)}
            and point.get("value") not in {None, "-"}
        }
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        return []

    rates = {
        (y, month): (value - index[y - 1, month]) / index[y - 1, month] * 100
        for (y, month), value in index.items()
        if (y - 1, month) in index
    }
    if not rates:
        return []
    if not years:
        year = max(rates)[0]
    in_year = {month: rate for (y, month), rate in rates.items() if y == year}
    if not in_year:
        return []

    def describe(month: int) -> str:
        return f"{MONTHS[month - 1].capitalize()} {year}: {in_year[month]:.1f}% (index {index[year, month]:.3f})"

    asked, latest = month_in(claim), max(in_year)
    if asked and asked not in in_year:
        return []
    facts = [describe(month) for month in dict.fromkeys(filter(None, (asked, latest)))]
    if len(in_year) == 12:
        peak, low = max(in_year, key=in_year.get), min(in_year, key=in_year.get)
        facts.append(f"highest in {year}: {in_year[peak]:.1f}% ({MONTHS[peak - 1].capitalize()})")
        facts.append(f"lowest in {year}: {in_year[low]:.1f}% ({MONTHS[low - 1].capitalize()})")
    logger.info("BLS CPI direct connector matched %r", claim[:60])
    return [{
        "title": f"Consumer Price Index for All Urban Consumers (CPI-U), {year}",
        "url": "https://data.bls.gov/timeseries/CUUR0000SA0",
        "snippet": (
            "US Bureau of Labor Statistics, CPI-U, all items, not seasonally adjusted. "
            f"Change from the same month a year earlier. {'; '.join(facts)}."
        ),
        "source": "bls_cpi_api",
        "published_date": f"{year}-{latest:02d}",
        "retrieval_status": "ok",
        "relevance": 1.0,
    }]


async def search_google(query: str, max_results: int = 10) -> list[dict]:
    """Search via Google Custom Search JSON API."""
    if not settings.google_api_key or not settings.google_cse_id:
        return []

    url = "https://www.googleapis.com/customsearch/v1"
    params = {
        "key": settings.google_api_key,
        "cx": settings.google_cse_id,
        "q": query,
        "num": min(max_results, 10),
    }

    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            resp = await client.get(url, params=params)
            resp.raise_for_status()
            data = resp.json()
    except Exception as e:
        logger.warning("Google CSE search failed for %r: %s", query[:60], _err(e))
        return []

    results = []
    for item in data.get("items", []):
        results.append({
            "title": item.get("title", ""),
            "url": item.get("link", ""),
            "snippet": item.get("snippet", ""),
            "source": "google_cse",
        })
    results = results[:max_results]
    logger.info("Google CSE search: %d result(s) for %r", len(results), query[:60])
    return results


def broad_search_configured() -> bool:
    """Whether a search that covers the whole web is set up, rather than only
    the keyless fallbacks, which mostly find news.
    """
    return bool(
        settings.searxng_url
        or settings.brave_search_api_key
        or settings.serpapi_key
        or (settings.google_api_key and settings.google_cse_id)
    )


async def direct_evidence(claim: str) -> list[dict]:
    """Figures published by official statistics APIs. These are evidence in
    themselves, so they are never re-fetched as web pages.
    """
    if not settings.official_sources_enabled:
        return []
    found = await asyncio.gather(search_bls_cpi(claim), search_world_bank(claim), return_exceptions=True)
    return [item for items in found if isinstance(items, list) for item in items]


async def search_evidence(query: str, max_results: int = 10) -> list[dict]:
    """Run search across all configured backends, deduplicate by URL.

    Returns a flat list of result dicts with title, url, snippet.
    """
    all_results: list[dict] = []

    # Run configured discovery searches in parallel. Bing News stays on as a
    # keyless fallback; every returned page still passes curated-domain checks.
    backends: list[tuple[str, object]] = []
    if settings.searxng_url:
        backends.append(("searxng", search_searxng(query, max_results)))
    if settings.google_api_key and settings.google_cse_id:
        backends.append(("google_cse", search_google(query, max_results)))
    if settings.brave_search_api_key:
        backends.append(("brave", search_brave(query, max_results)))
    if settings.serpapi_key:
        backends.append(("serpapi", search_serpapi(query, max_results)))
    if settings.official_sources_enabled:
        backends.append(("factcheck_org", search_factcheck_org(query)))
    if settings.ddg_enabled:
        backends.append(("ddg", search_ddg(query, max_results)))
    backends.append(("bing_rss", search_bing_rss(query, max_results)))

    search_results = await asyncio.gather(*(coro for _, coro in backends), return_exceptions=True)

    per_backend_counts = {}
    for (name, _), sr in zip(backends, search_results):
        if isinstance(sr, list):
            per_backend_counts[name] = len(sr)
            all_results.extend(sr)
        elif isinstance(sr, BaseException):
            per_backend_counts[name] = "error"
            logger.warning("%s search raised unexpectedly for %r: %s", name, query[:60], _err(sr))

    # Deduplicate by URL
    seen = set()
    unique = []
    for r in all_results:
        url = r.get("url", "")
        if url in seen:
            continue
        seen.add(url)
        unique.append(r)

    logger.info(
        "search_evidence(%r): %s -> %d unique result(s)",
        query[:60],
        ", ".join(f"{name}={count}" for name, count in per_backend_counts.items()),
        len(unique),
    )
    # Each backend is already capped. Cutting the merged list as well would
    # drop whole backends that happen to be listed last.
    return unique


# ── Page fetching ──

CURATED_TIERS = {"primary", "fact_check", "research_paper", "secondary_news"}
REDIRECT_CODES = {301, 302, 303, 307, 308}
MAX_REDIRECTS = 5
BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}


@dataclass
class FetchedPage:
    html: str
    final_url: str


def is_public_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.hostname)


def _decode_body(body: bytes, headers: dict[str, str]) -> str:
    content_type = headers.get("content-type", "")
    match = re.search(r"charset=([^;\s]+)", content_type, re.IGNORECASE)
    encoding = match.group(1).strip("\"'") if match else "utf-8"
    try:
        return body.decode(encoding, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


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
        status = response.status
        # Join repeated fields as a comma list (RFC 9110 5.3) rather than
        # keeping the last one, so a second Content-Encoding header cannot
        # hide a compressed body behind a trailing "identity".
        response_headers: dict[str, str] = {}
        for key, value in response.headers:
            name = key.decode("latin-1").lower()
            text = value.decode("latin-1")
            response_headers[name] = f"{response_headers[name]}, {text}" if name in response_headers else text
        chunks: list[bytes] = []
        total = 0
        async for chunk in response.aiter_stream():
            total += len(chunk)
            if total > max_bytes:
                return status, response_headers, None
            chunks.append(chunk)
        return status, response_headers, b"".join(chunks)


async def fetch_page(url: str) -> FetchedPage | None:
    """Fetch a curated page, validating every hop against SSRF and tier rules.

    Unknown or excluded domains are never requested. Every connection dials a
    pre-validated public IP (see app.egress). Redirects are followed manually
    (max 5) and every hop must be a public http(s) URL on a curated domain.
    """
    current = url
    pool = build_pool()
    try:
        for hop in range(MAX_REDIRECTS + 1):
            if not is_public_http_url(current):
                logger.info("fetch_page: rejecting %r — not a public http(s) URL", current)
                return None
            tier = classify_domain(current).tier
            if tier not in CURATED_TIERS:
                logger.info("fetch_page: rejecting %r — tier=%r not curated", current, tier)
                return None
            max_bytes = 200_000 if tier == "secondary_news" else 2_000_000
            status, headers, body = await _request(
                pool, current, {"User-Agent": settings.user_agent}, max_bytes
            )
            if status in {401, 403, 429}:
                status, headers, body = await _request(pool, current, BROWSER_HEADERS, max_bytes)
            if status in REDIRECT_CODES:
                location = headers.get("location")
                if not location:
                    logger.info("fetch_page: %r sent redirect status=%s with no Location header", current, status)
                    return None
                current = urljoin(current, location)
                continue
            if status >= 400 or body is None:
                logger.info(
                    "fetch_page: rejecting %r — status=%s%s",
                    current, status, "" if body is not None else " (body exceeded max size)",
                )
                return None
            content_type = headers.get("content-type", "")
            if "text/html" not in content_type and "text/plain" not in content_type:
                logger.info("fetch_page: rejecting %r — content-type=%r", current, content_type)
                return None
            content_encoding = headers.get("content-encoding", "identity")
            codings = {token.strip().lower() for token in content_encoding.split(",")}
            if not codings <= {"", "identity"}:
                logger.info("fetch_page: rejecting %r — unsolicited content-encoding=%r", current, content_encoding)
                return None
            if classify_domain(current).tier not in CURATED_TIERS:
                logger.info("fetch_page: rejecting %r — redirected to a non-curated domain", current)
                return None
            if hop > 0:
                logger.info("fetch_page: fetched %r (via %d redirect hop(s) from %r)", current, hop, url)
            return FetchedPage(html=_decode_body(body, headers), final_url=current)
        logger.info("fetch_page: rejecting %r — exceeded %d redirect hops", url, MAX_REDIRECTS)
        return None
    except Exception as e:
        logger.warning("fetch_page: %r raised during fetch: %s", current, _err(e))
        return None
    finally:
        try:
            await pool.aclose()
        except Exception as e:  # noqa: BLE001 - closing must never mask the fetch outcome
            logger.warning("fetch_page: pool close failed for %r: %s", current, _err(e))


def estimate_publish_date(html: str) -> str | None:
    """Try to extract a publication date from HTML meta tags."""
    patterns = [
        r'<meta[^>]*name=["\']date["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]*property=["\']article:published_time["\'][^>]*content=["\']([^"\']+)',
        r'<meta[^>]*itemprop=["\']datePublished["\'][^>]*content=["\']([^"\']+)',
        r'<time[^>]*datetime=["\']([^"\']+)',
        r'"datePublished"\s*:\s*"([^"]+)"',
    ]
    for pat in patterns:
        m = re.search(pat, html, re.IGNORECASE)
        if m:
            return m.group(1)[:10]  # YYYY-MM-DD
    return None


# ── Full evidence pipeline ──


PASSAGE_MIN_CHARS = 40
# Share of the claim's terms a passage must contain to count as being about it.
MIN_RELEVANCE = 0.2
# FactCheck.org is matched on a few keywords, not on what the claim says. In a
# sample of eight claims, no such page scoring below this was about the claim.
MIN_KEYWORD_MATCH_RELEVANCE = 0.5
KEYWORD_MATCHED_SOURCES = {"factcheck_org"}
# Some pages always fail to load, so try a few more than are needed.
SPARE_CANDIDATES = 4
DIRECT_SOURCES = {"bls_cpi_api", "world_bank_api"}


def _read_page(html: str, claim: str) -> tuple[str, float, str | None]:
    passage, relevance = find_passage(extract_text_from_html(html), claim, settings.max_passage_chars)
    return passage, relevance, estimate_publish_date(html)


def _curate_search_results(search_results: list[dict]) -> list[dict]:
    """Dedupe by URL and keep only curated-tier candidates.

    Primary and fact-check sources come first, because only they can settle a
    verdict and only the first few candidates are fetched. Papers, keyword-only
    matches and news follow in that order. Search order is otherwise kept.
    """
    curated: list[dict] = []
    seen_urls: set[str] = set()
    for result in search_results:
        url = result.get("url", "")
        if not url or url in seen_urls:
            continue
        seen_urls.add(url)
        if classify_domain(url).tier not in CURATED_TIERS:
            continue
        curated.append(result)
    curated.sort(key=lambda result: (
        classify_domain(result["url"]).tier == "secondary_news",
        result.get("source") in KEYWORD_MATCHED_SOURCES,
        classify_domain(result["url"]).tier == "research_paper",
    ))
    logger.info(
        "curation: %d/%d search result(s) are on a curated (trusted) domain",
        len(curated), len(search_results),
    )
    return curated


async def _fetch_and_rank(claim: str, curated: list[dict], max_sources: int) -> list[dict]:
    """Fetch each curated candidate once, score its most relevant passage
    against `claim`, and return the results ranked by source quality.
    """
    semaphore = asyncio.Semaphore(6)

    async def build_source(result: dict) -> dict | None:
        if result.get("source") in DIRECT_SOURCES:
            return result.copy()
        async with semaphore:
            fetched = await fetch_page(result["url"])
        if fetched is None:
            return None
        # Parsing a large page takes long enough to stall other requests.
        passage, relevance, published = await asyncio.to_thread(_read_page, fetched.html, claim)
        keyword_match = result.get("source") in KEYWORD_MATCHED_SOURCES
        needed = MIN_KEYWORD_MATCH_RELEVANCE if keyword_match else MIN_RELEVANCE
        if len(passage) < PASSAGE_MIN_CHARS or relevance < needed:
            logger.info("fetch: %r says nothing about this claim (relevance %.2f)", fetched.final_url, relevance)
            return None
        return {
            "title": result.get("title", "Untitled"),
            "url": fetched.final_url,
            "snippet": passage,
            "published_date": published,
            "relevance": relevance,
            "retrieval_status": "ok",
        }

    attempted = curated[: max_sources + SPARE_CANDIDATES]
    built = await asyncio.gather(*(build_source(r) for r in attempted))
    raw_sources = [source for source in built if source is not None]
    logger.info("fetch: %d/%d candidate page(s) fetched and yielded a usable passage", len(raw_sources), len(attempted))
    if not raw_sources:
        return []
    return deduplicate_and_rank(raw_sources)


async def _classify_and_format(
    claim: str, ranked: list[dict], use_llm: bool, max_sources: int
) -> list[dict]:
    """Optionally LLM-classify each ranked source once against `claim`, then
    shape the public citation dicts.
    """
    if use_llm and ranked:
        try:
            from app.llm import classify_passages

            passage_inputs = [
                {
                    "index": i,
                    "text": src.get("snippet", "")[:800],
                    "url": src.get("url", ""),
                    "tier": src.get("tier", "unknown"),
                }
                for i, src in enumerate(ranked)
            ]
            classified = await asyncio.to_thread(classify_passages, claim, passage_inputs)
            for classified_p in classified:
                idx = classified_p.get("index")
                if isinstance(idx, int) and 0 <= idx < len(ranked):
                    ranked[idx]["relation"] = classified_p.get("relation", "context")
                    ranked[idx]["llm_confidence"] = classified_p.get("llm_confidence", 0.5)
                    ranked[idx]["reasoning"] = classified_p.get("reasoning", "")
                    ranked[idx]["classified"] = classified_p.get("classified", True)
            before = len(ranked)
            ranked = [src for src in ranked if src.get("relation", "context") != "irrelevant"]
            logger.info("LLM classification: kept %d/%d passage(s) as relevant", len(ranked), before)
        except Exception as e:
            logger.warning("LLM classification failed, defaulting %d passage(s) to 'context': %s", len(ranked), _err(e))
            for src in ranked:
                src.setdefault("relation", "context")
                src["classified"] = False

    # Evidence that takes a side is what the reader came for, so it goes first.
    ranked.sort(key=lambda src: src.get("relation") not in {"supports", "contradicts"})

    now = datetime.now(timezone.utc).isoformat()
    return [
        {
            "title": src["title"],
            "publisher": url_host(src["url"]),
            "url": src["url"],
            "published_date": src.get("published_date"),
            "accessed_at": now,
            "tier": classify_domain(src["url"]).tier,
            "snippet": src["snippet"],
            "relevance_score": round(src.get("relevance", 0.0), 2),
            "retrieval_status": src.get("retrieval_status", "ok"),
            "relation": src.get("relation", "context"),
            "llm_confidence": src.get("llm_confidence", 0.5),
            "reasoning": src.get("reasoning", ""),
            "classified": src.get("classified", True),
        }
        for src in ranked[:max_sources]
    ]


# Primary or fact-check pages found by web search that make a further query
# unnecessary.
ENOUGH_AUTHORITATIVE = 4


def _authoritative_count(results: list[dict]) -> int:
    # FactCheck.org is matched on keywords alone and nearly always returns
    # something, so its hits don't show that the search went well.
    return len({
        result["url"] for result in results
        if result.get("source") not in KEYWORD_MATCHED_SOURCES
        and classify_domain(result.get("url", "")).tier in {"primary", "fact_check"}
    })


async def retrieve_evidence(claim: str, max_sources: int = 8, use_llm: bool = False) -> list[dict]:
    return await retrieve_evidence_multi(claim, [claim], max_sources, use_llm)


async def retrieve_evidence_multi(
    claim: str,
    search_queries: list[str],
    max_sources: int = 8,
    use_llm: bool = False,
) -> list[dict]:
    """Retrieve evidence for one claim across several search queries,
    fetching and classifying each candidate URL only once.

    `search_queries` typically comes from `app.llm.normalize_claim`: 2-3
    keyword-optimised variants of the same claim. Calling `retrieve_evidence`
    once per query and merging citations afterwards — the original approach —
    fetches and LLM-classifies the same URL again every time a different
    query happens to surface it too. This merges and dedupes candidate URLs
    *before* fetching, so overlap between queries costs nothing extra, and it
    scores/classifies every passage against the original claim text rather
    than a keyword-optimised sub-query.

    Later queries run only if the earlier ones found too little: searches are
    metered on paid APIs and throttled on free ones. If what they found does
    not settle the claim, one more search looks for published fact checks.
    """
    queries = list(dict.fromkeys(q.strip() for q in search_queries if q and q.strip())) or [claim]
    logger.info("retrieve_evidence_multi(%r): searching %d quer(ies): %s", claim[:80], len(queries), queries)

    direct = asyncio.create_task(direct_evidence(claim))
    found: list[dict] = []
    for query in queries:
        try:
            found.extend(await search_evidence(query, max_results=15))
        except Exception as e:  # noqa: BLE001 - another query may still succeed
            logger.warning("search_evidence raised unexpectedly for query %r: %s", query[:60], _err(e))
        if _authoritative_count(found) >= ENOUGH_AUTHORITATIVE:
            break
    curated = _curate_search_results(await direct + found)
    citations = await _read_and_classify(claim, curated, max_sources, use_llm)

    if not _settles(citations, use_llm):
        tried = {result["url"] for result in curated[: max_sources + SPARE_CANDIDATES]}
        query = f"fact check {claim.strip().rstrip('.')[:150]}"
        try:
            extra = [r for r in await search_evidence(query, max_results=15) if r.get("url") not in tried]
        except Exception as e:  # noqa: BLE001 - keep what was already found
            logger.warning("search_evidence raised unexpectedly for query %r: %s", query[:60], _err(e))
            extra = []
        known = {citation["url"] for citation in citations}
        more = await _read_and_classify(claim, _curate_search_results(extra), max_sources, use_llm)
        citations += [citation for citation in more if citation["url"] not in known]
        citations.sort(key=lambda citation: citation["relation"] not in {"supports", "contradicts"})
        citations = citations[:max_sources]

    logger.info("retrieve_evidence_multi(%r): %d citation(s)", claim[:80], len(citations))
    return citations


async def _read_and_classify(claim: str, curated: list[dict], max_sources: int, use_llm: bool) -> list[dict]:
    if not curated:
        return []
    ranked = await _fetch_and_rank(claim, curated, max_sources)
    return await _classify_and_format(claim, ranked, use_llm, max_sources) if ranked else []


def _settles(citations: list[dict], use_llm: bool) -> bool:
    """Whether a trusted source takes a side. If no model has read the
    sources, which side they take is unknown, so having one is enough.
    """
    qualifying = qualifying_citations(citations)
    if use_llm and all(citation["classified"] for citation in citations):
        return any(citation["relation"] in {"supports", "contradicts"} for citation in qualifying)
    return bool(qualifying)
