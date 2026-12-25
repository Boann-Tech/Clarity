"""Free, keyless connectors to authoritative publishers.

General web search needs an API key or a self-hosted SearXNG. These work out
of the box:

- World Bank Open Data: annual country indicators (documented API). Returns
  the published figures themselves, so nothing needs to be scraped.
- FactCheck.org: published fact checks, through its WordPress search API.
  Returns candidate pages, which are fetched and read like any other result.
"""

from __future__ import annotations

import logging
import re
from html import unescape

import httpx

from app.config import settings
from app.text import content_terms

logger = logging.getLogger("clarity.connectors")

# ── World Bank ──

# (pattern, indicator code, decimal places, True when the figure is an annual
# average that says nothing about one month)
_INDICATORS: list[tuple[re.Pattern[str], str, int, bool]] = [
    (re.compile(pattern, re.IGNORECASE), code, places, monthly)
    for pattern, code, places, monthly in [
        (r"\bunemploy", "SL.UEM.TOTL.ZS", 1, True),
        (r"\binflation\b|\bconsumer prices?\b|\bcpi\b", "FP.CPI.TOTL.ZG", 1, True),
        (r"\b(?:gdp|gross domestic product) per (?:capita|person|head)\b", "NY.GDP.PCAP.CD", 0, False),
        (r"\b(?:economy|gdp|gross domestic product)\b.*\b(?:gr[eo]w|growth|shr[aiu]nk|contract)", "NY.GDP.MKTP.KD.ZG", 1, False),
        (r"\b(?:gdp|gross domestic product)\b(?! per )", "NY.GDP.MKTP.CD", 0, False),
        (r"\bpopulation\b", "SP.POP.TOTL", 0, False),
        (r"\blife expectancy\b", "SP.DYN.LE00.IN", 1, False),
        (r"\bfertility rate\b|\bbirths per woman\b", "SP.DYN.TFRT.IN", 2, False),
        (r"\binfant mortality\b", "SP.DYN.IMRT.IN", 1, False),
        (r"\b(?:military|defen[cs]e) (?:spending|expenditure|budget)\b", "MS.MIL.XPND.GD.ZS", 2, False),
    ]
]

_COUNTRIES: dict[str, str] = {
    "argentina": "ARG", "australia": "AUS", "austria": "AUT", "belgium": "BEL", "brazil": "BRA",
    "bulgaria": "BGR", "canada": "CAN", "chile": "CHL", "china": "CHN", "colombia": "COL", "croatia": "HRV",
    "cyprus": "CYP", "czechia": "CZE", "czech republic": "CZE", "denmark": "DNK", "egypt": "EGY",
    "estonia": "EST", "finland": "FIN", "france": "FRA", "germany": "DEU", "greece": "GRC", "hungary": "HUN",
    "iceland": "ISL", "india": "IND", "indonesia": "IDN", "ireland": "IRL", "israel": "ISR", "italy": "ITA",
    "japan": "JPN", "kenya": "KEN", "latvia": "LVA", "lithuania": "LTU", "luxembourg": "LUX", "malta": "MLT",
    "mexico": "MEX", "netherlands": "NLD", "new zealand": "NZL", "nigeria": "NGA", "norway": "NOR",
    "pakistan": "PAK", "philippines": "PHL", "poland": "POL", "portugal": "PRT", "romania": "ROU",
    "russia": "RUS", "saudi arabia": "SAU", "slovakia": "SVK", "slovenia": "SVN", "south africa": "ZAF",
    "south korea": "KOR", "spain": "ESP", "sweden": "SWE", "switzerland": "CHE", "turkey": "TUR",
    "ukraine": "UKR", "united kingdom": "GBR", "uk": "GBR", "britain": "GBR", "united states": "USA",
    "usa": "USA", "vietnam": "VNM",
    # Adjectives that name the country unambiguously.
    "american": "USA", "australian": "AUS", "british": "GBR", "canadian": "CAN", "chinese": "CHN",
    "french": "FRA", "german": "DEU", "greek": "GRC", "irish": "IRL", "italian": "ITA", "japanese": "JPN",
    "spanish": "ESP", "ukrainian": "UKR",
}
_COUNTRY_PATTERN = re.compile(
    r"\b(" + "|".join(sorted(map(re.escape, _COUNTRIES), key=len, reverse=True)) + r")\b", re.IGNORECASE
)
# "Northern Ireland" is not Ireland, and case tells "US" from "us".
_NOT_A_COUNTRY = re.compile(r"\bnorthern ireland\b|\bnew mexico\b|\bnorth korea\b", re.IGNORECASE)
_US = re.compile(r"\bUS\b|\bU\.S\.")

MONTHS = [
    "january", "february", "march", "april", "may", "june",
    "july", "august", "september", "october", "november", "december",
]
# "May" is also a verb, so it only counts as a month beside a year or a
# preposition.
_MONTH = re.compile(
    r"\b(january|february|march|april|june|july|august|september|october|november|december)\b"
    r"|\b(?:in|of|since|by|to|from|until|last)\s+(may)\b|\b(may)\s+(?:19|20)\d{2}\b",
    re.IGNORECASE,
)
_YEAR = re.compile(r"\b(19[5-9]\d|20\d{2})\b")


def month_in(claim: str) -> int | None:
    """Month number (1 to 12) named in the claim, if any."""
    match = _MONTH.search(claim)
    return MONTHS.index(next(filter(None, match.groups())).lower()) + 1 if match else None


def years_in(claim: str) -> list[int]:
    return [int(year) for year in _YEAR.findall(claim)]


def _countries_in(claim: str) -> list[str]:
    text = _NOT_A_COUNTRY.sub(" ", claim)
    codes = [_COUNTRIES[name.lower()] for name in _COUNTRY_PATTERN.findall(text)]
    if _US.search(text):
        codes.append("USA")
    return list(dict.fromkeys(codes))[:3]


async def _world_bank_series(client: httpx.AsyncClient, codes: list[str], indicator: str, places: int,
                             years: list[int]) -> list[dict]:
    # A year either side shows whether a figure rose or fell. Without a year,
    # ask for the most recent ones that have data.
    window = {"date": f"{min(years) - 1}:{max(years) + 1}"} if years else {"mrnev": "4"}
    response = await client.get(
        f"https://api.worldbank.org/v2/country/{';'.join(codes)}/indicator/{indicator}",
        params={"format": "json", "per_page": "200", **window},
    )
    response.raise_for_status()
    payload = response.json()
    rows = payload[1] if isinstance(payload, list) and len(payload) > 1 and isinstance(payload[1], list) else []

    by_country: dict[tuple[str, str], list[dict]] = {}
    for row in rows:
        if row.get("value") is not None:
            by_country.setdefault((row["country"]["id"], row["country"]["value"]), []).append(row)

    evidence = []
    for (iso2, country), points in by_country.items():
        points.sort(key=lambda row: row["date"])
        name = points[0]["indicator"]["value"]
        figures = "; ".join(f"{row['date']}: {row['value']:,.{places}f}" for row in points[-8:])
        evidence.append({
            "title": f"{name}: {country}",
            "url": f"https://data.worldbank.org/indicator/{indicator}?locations={iso2}",
            "snippet": f"World Bank, {name}, {country}. Annual figures. {figures}.",
            "source": "world_bank_api",
            "published_date": None,
            "retrieval_status": "ok",
            "relevance": 1.0,
        })
    return evidence


async def search_world_bank(claim: str) -> list[dict]:
    """Annual World Bank figures for the countries and measure in the claim."""
    matches = [entry for entry in _INDICATORS if entry[0].search(claim)]
    if month_in(claim):
        # An annual average can neither confirm nor refute one month's rate.
        matches = [entry for entry in matches if not entry[3]]
    codes = _countries_in(claim)
    if not matches or not codes:
        return []
    evidence: list[dict] = []
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            for _, indicator, places, _ in matches[:2]:
                evidence += await _world_bank_series(client, codes, indicator, places, years_in(claim))
    except Exception as e:  # noqa: BLE001 - one source failing must not fail the check
        logger.warning("World Bank lookup failed: %s: %s", type(e).__name__, e)
    logger.info("World Bank: %d series for %r", len(evidence), claim[:60])
    return evidence


# ── FactCheck.org ──


async def search_factcheck_org(query: str, max_results: int = 4) -> list[dict]:
    """Fact checks whose text matches the query's main words."""
    # The search requires every word, so figures and long queries match nothing.
    words = [term for term in content_terms(query) if not term[0].isdigit()][:4]
    if len(words) < 2:
        return []
    try:
        async with httpx.AsyncClient(timeout=settings.fetch_timeout) as client:
            response = await client.get(
                "https://www.factcheck.org/wp-json/wp/v2/posts",
                params={"search": " ".join(words), "per_page": str(max_results), "orderby": "relevance",
                        "_fields": "link,title"},
                headers={"User-Agent": settings.user_agent},
            )
            response.raise_for_status()
            posts = response.json()
    except Exception as e:  # noqa: BLE001 - one source failing must not fail the check
        logger.warning("FactCheck.org search failed: %s: %s", type(e).__name__, e)
        return []
    results = [
        {
            "title": unescape(str((post.get("title") or {}).get("rendered") or "FactCheck.org")),
            "url": post["link"],
            "snippet": "",
            "source": "factcheck_org",
        }
        for post in (posts if isinstance(posts, list) else [])
        if isinstance(post, dict) and post.get("link") and "/es/" not in post["link"]
    ]
    logger.info("FactCheck.org: %d result(s) for %r", len(results), " ".join(words))
    return results
