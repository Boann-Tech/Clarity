"""Source tiering and quality ranking for evidence retrieval.

The core ethical invariant of Clarity:
  - No verdict without at least one qualifying citation URL.
  - Misleading requires 2+ independent citations.
  - Unverified = evidence not found, not a judgment on the claim.
"""

from __future__ import annotations

from dataclasses import dataclass

# ── Trusted source registry ──
# Domain → tier mapping. Wildcard support via prefix matching.

TRUSTED_SOURCES: dict[str, str] = {
    # Health (primary)
    "who.int": "primary",
    "cdc.gov": "primary",
    "nih.gov": "primary",
    # An archive of any published paper, whatever its quality. One study is
    # evidence worth showing, but it is not the finding of a health body.
    "ncbi.nlm.nih.gov": "research_paper",
    "clinicaltrials.gov": "primary",
    "fda.gov": "primary",
    "ema.europa.eu": "primary",
    "ecdc.europa.eu": "primary",
    "msdmanuals.com": "primary",
    "cochrane.org": "primary",
    "hse.ie": "primary",
    "hpra.ie": "primary",
    "hpsc.ie": "primary",
    "nhs.uk": "primary",
    # Climate, energy and environment (primary)
    "ipcc.ch": "primary",
    "wmo.int": "primary",
    "copernicus.eu": "primary",
    "ecmwf.int": "primary",
    "unfccc.int": "primary",
    "unep.org": "primary",
    "nasa.gov": "primary",
    "noaa.gov": "primary",
    "usgs.gov": "primary",
    "epa.gov": "primary",
    "eia.gov": "primary",
    "iea.org": "primary",
    "epa.ie": "primary",
    "met.ie": "primary",
    "seai.ie": "primary",
    # Economics (primary)
    "bls.gov": "primary",
    "worldbank.org": "primary",
    "imf.org": "primary",
    "ecb.europa.eu": "primary",
    "federalreserve.gov": "primary",
    "oecd.org": "primary",
    "ec.europa.eu": "primary",  # includes Eurostat at ec.europa.eu/eurostat
    "bea.gov": "primary",
    "treasury.gov": "primary",
    "cbo.gov": "primary",
    "gao.gov": "primary",
    "bankofengland.co.uk": "primary",
    "centralbank.ie": "primary",
    "esri.ie": "primary",
    "cso.ie": "primary",
    "revenue.ie": "primary",
    "garda.ie": "primary",
    "statista.com": "primary",
    # Government & Law (primary)
    "congress.gov": "primary",
    "supremecourt.gov": "primary",
    "gov.ie": "primary",
    "citizensinformation.ie": "primary",
    "eur-lex.europa.eu": "primary",
    "justice.ie": "primary",
    "data.gov.ie": "primary",
    "gov.uk": "primary",
    "legislation.gov.uk": "primary",
    "whitehouse.gov": "primary",
    "usa.gov": "primary",
    "census.gov": "primary",
    "electoralcommission.ie": "primary",
    "oireachtas.ie": "primary",
    "irishstatutebook.ie": "primary",
    "courts.ie": "primary",
    "parliament.uk": "primary",
    "europarl.europa.eu": "primary",
    "consilium.europa.eu": "primary",
    "un.org": "primary",
    "justice.gov": "primary",
    "fbi.gov": "primary",
    # Science (primary)
    "nature.com": "primary",
    "science.org": "primary",
    "thelancet.com": "primary",
    "nejm.org": "primary",
    "bmj.com": "primary",
    "cell.com": "primary",
    "springer.com": "primary",
    # Companies / finance (primary — official filings)
    "sec.gov": "primary",
    "reports.fca.org.uk": "primary",
    # Fact-check organisations
    "reuters.com": "fact_check",
    "apnews.com": "fact_check",
    "politifact.com": "fact_check",
    "factcheck.org": "fact_check",
    "snopes.com": "fact_check",
    "fullfact.org": "fact_check",
    "africacheck.org": "fact_check",
    "chequeado.com": "fact_check",
    "poynter.org": "fact_check",
    # Secondary news
    "bbc.co.uk": "secondary_news",
    "bbc.com": "secondary_news",
    "theguardian.com": "secondary_news",
    "nytimes.com": "secondary_news",
    "washingtonpost.com": "secondary_news",
    "ft.com": "secondary_news",
    "bloomberg.com": "secondary_news",
    "wsj.com": "secondary_news",
    "economist.com": "secondary_news",
    "irishtimes.com": "secondary_news",
    "thejournal.ie": "secondary_news",
    "rte.ie": "secondary_news",
    "independent.ie": "secondary_news",
    # Additional government statistics agencies (primary)
    "statcan.gc.ca": "primary",
    "abs.gov.au": "primary",
    "stats.govt.nz": "primary",
    "ons.gov.uk": "primary",
    "ilo.org": "primary",
    "wto.org": "primary",
    # Additional fact-check organisations (IFCN-affiliated)
    "factcheck.afp.com": "fact_check",
    "leadstories.com": "fact_check",
    "correctiv.org": "fact_check",
    "maldita.es": "fact_check",
    "newtral.es": "fact_check",
    "boomlive.in": "fact_check",
    "rappler.com": "fact_check",
}

# ── Ownership groups ──
# Two curated domains under common ownership must never count as two
# *independent* sources, even though each is individually trustworthy and
# each keeps its own tier above. `deduplicate_and_rank` and citation display
# still treat them as distinct publishers; only the "misleading requires 2+
# independent sources" check collapses them.
OWNER_GROUPS: dict[str, str] = {
    # BBC operates bbc.co.uk (UK) and bbc.com (international) as one newsroom.
    "bbc.co.uk": "bbc",
    "bbc.com": "bbc",
    # PolitiFact has been owned and operated by the Poynter Institute since 2018.
    "politifact.com": "poynter_institute",
    "poynter.org": "poynter_institute",
    # Nature Portfolio and Springer are both imprints of Springer Nature.
    "nature.com": "springer_nature",
    "springer.com": "springer_nature",
}

# Domains that are NEVER acceptable as evidence
EXCLUDED_DOMAINS: set[str] = {
    "twitter.com", "x.com", "facebook.com", "reddit.com",
    "youtube.com", "tiktok.com", "instagram.com",
    "wikipedia.org",  # useful for reference but not primary evidence
    "medium.com", "substack.com",
    "blogspot.com", "wordpress.com",
}

# Prefix patterns for domains that contain the registry domain
DOMAIN_PREFIXES = (
    "www.", "news.", "edition.", "api.", "data.", "open.",
)


@dataclass
class SourceQuality:
    domain: str
    tier: str  # primary, fact_check, secondary, excluded, unknown
    is_independent: bool = True


def url_host(url: str) -> str:
    from urllib.parse import urlparse

    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _strip_domain_prefix(host: str) -> str:
    for prefix in DOMAIN_PREFIXES:
        if host.startswith(prefix):
            return host[len(prefix):]
    return host


def _matched_trusted_domain(host: str) -> str | None:
    """Return the curated registry key that owns a hostname, if any.

    Checks an exact match, then progressively shorter parent domains
    (e.g. data.bls.gov → bls.gov). The matched key is the canonical
    publisher identity used by independence checks.
    """
    raw = _strip_domain_prefix(host.lower())
    if raw in TRUSTED_SOURCES:
        return raw
    parts = raw.split(".")
    if len(parts) >= 2:
        for i in range(len(parts) - 1):
            candidate = ".".join(parts[i:])
            if candidate in TRUSTED_SOURCES:
                return candidate
    return None


def canonical_publisher(url: str) -> str:
    """Canonical publisher identity for a citation URL.

    Maps recognised hosts and subdomains to their curated registry domain
    (jp.reuters.com → reuters.com) so subdomains of one publisher are never
    counted as independent sources. Falls back to ``url_host`` for
    unrecognised hosts.
    """
    host = url_host(url)
    return _matched_trusted_domain(host) or host


def independence_group(url: str) -> str:
    """Ownership group used for *independence* checks (e.g. the "misleading
    requires 2+ independent sources" rule).

    This differs from `canonical_publisher` — which is what gets displayed
    as a citation's publisher — by additionally collapsing distinct curated
    domains that share an owner (see `OWNER_GROUPS`), such as bbc.co.uk and
    bbc.com, or politifact.com and its owner poynter.org. Two citations from
    the same group never count as independent of each other, even when
    they're on different curated domains.
    """
    publisher = canonical_publisher(url)
    return OWNER_GROUPS.get(publisher, publisher)


def classify_domain(url: str) -> SourceQuality:
    """Determine the source tier for a URL's domain.

    Checks:
      1. Prefix variations (www.bbc.co.uk → bbc.co.uk)
      2. Exact match in TRUSTED_SOURCES
      3. Subdomain match (sub.domain.gov.ie → matches gov.ie)
      4. Exclusion list
      5. Unknown → returns "unknown", which maps to excluded
    """
    from urllib.parse import urlparse

    parsed = urlparse(url)
    hostname = parsed.hostname or ""

    # Check exclusion list
    if _strip_domain_prefix(hostname.lower()) in EXCLUDED_DOMAINS:
        return SourceQuality(domain=hostname, tier="excluded", is_independent=False)

    matched = _matched_trusted_domain(hostname)
    if matched:
        return SourceQuality(domain=hostname, tier=TRUSTED_SOURCES[matched])

    # Unknown
    return SourceQuality(domain=hostname, tier="unknown")


def tier_weight(tier: str) -> float:
    """Numeric weight for sort ordering. Higher = better."""
    weights = {
        "primary": 10.0,
        "fact_check": 7.0,
        "research_paper": 5.0,
        "secondary_news": 4.0,
        "unknown": 0.0,
        "excluded": -1.0,
    }
    return weights.get(tier, 0.0)


def score_source(
    domain: str,
    tier: str,
    relevance: float,
    has_date: bool,
    is_independent: bool,
) -> float:
    """Composite quality score for ordering evidence.

    Factors:
      - Tier weight (primary > fact_check > news > unknown)
      - Relevance to the claim (from text similarity)
      - Date bonus (articles with dates)
      - Independence bonus
    """
    score = tier_weight(tier) * 2.0
    score += relevance * 5.0
    if has_date:
        score += 1.0
    if is_independent:
        score += 0.5
    return score


def deduplicate_and_rank(sources: list[dict]) -> list[dict]:
    """Deduplicate by URL and rank by composite quality score.

    Returns a sorted list (best first).
    """
    seen = set()
    unique = []

    for src in sources:
        url = src.get("url", "")
        if url in seen:
            continue
        seen.add(url)

        sq = classify_domain(url)
        # Unknown/un-curated domains may be useful discovery leads, but must
        # never become evidence cards or cross the public API boundary.
        if sq.tier in {"excluded", "unknown"}:
            continue

        src["tier"] = sq.tier
        src["relevance_score"] = score_source(
            domain=sq.domain,
            tier=sq.tier,
            relevance=src.get("relevance", 0.5),
            has_date=bool(src.get("published_date")),
            is_independent=sq.is_independent,
        )
        unique.append(src)

    unique.sort(key=lambda s: s.get("relevance_score", 0), reverse=True)
    return unique