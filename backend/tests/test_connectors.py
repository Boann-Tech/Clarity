"""Tests for domain-specific primary-source retrieval connectors."""

import asyncio


def test_bls_connector_returns_us_inflation_evidence(monkeypatch):
    """A US inflation claim should get a BLS CPI-U primary-source card."""
    from app import evidence

    payload = {
        "status": "REQUEST_SUCCEEDED",
        "Results": {
            "series": [{
                "data": [
                    {"year": "2024", "period": "M12", "periodName": "December", "value": "315.605"},
                    {"year": "2023", "period": "M12", "periodName": "December", "value": "306.746"},
                ]
            }]
        },
    }

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return payload

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())

    results = asyncio.run(evidence.search_bls_cpi("US inflation fell by 50% in 2024."))

    assert len(results) == 1
    result = results[0]
    assert result["url"] == "https://data.bls.gov/timeseries/CUUR0000SA0"
    assert result["source"] == "bls_cpi_api"
    assert "2.9%" in result["snippet"]
    assert "315.605" in result["snippet"]


def test_bls_connector_ignores_non_us_or_non_inflation_claims():
    from app.evidence import search_bls_cpi

    assert asyncio.run(search_bls_cpi("Ireland's CPI rose in 2024.")) == []
    assert asyncio.run(search_bls_cpi("The United States elected a president.")) == []


def test_bls_connector_ignores_us_substring_false_positive(monkeypatch):
    from app import evidence

    calls = []

    def fail_if_called(*args, **_kwargs):
        calls.append(args)
        raise AssertionError("BLS API must not be called for non-US claims")

    monkeypatch.setattr(evidence.httpx, "AsyncClient", fail_if_called)
    assert asyncio.run(evidence.search_bls_cpi("Consensus on inflation is growing.")) == []
    assert calls == []


def test_bls_connector_survives_malformed_payload(monkeypatch):
    from app import evidence

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return ["not", "a", "dict"]

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())
    assert asyncio.run(evidence.search_bls_cpi("US inflation in 2024.")) == []


def test_retrieve_evidence_preserves_direct_bls_api_evidence(monkeypatch):
    """A direct BLS API result is evidence itself; do not re-scrape its web page."""
    from app import evidence

    direct = [{
        "title": "Consumer Price Index for All Urban Consumers (CPI-U), 2024",
        "url": "https://www.bls.gov/cpi/",
        "snippet": "BLS CPI-U was 315.605 in December 2024 compared with 306.746 in December 2023: a 2.9% increase.",
        "source": "bls_cpi_api",
        "published_date": "2024-12-31",
        "retrieval_status": "ok",
        "relevance": 1.0,
    }]
    async def return_direct(*_args, **_kwargs):
        return direct

    monkeypatch.setattr(evidence, "search_evidence", return_direct)

    async def fail_if_called(_url):
        raise AssertionError("Direct API evidence must not be fetched as an HTML page")

    monkeypatch.setattr(evidence, "fetch_page", fail_if_called)

    citations = asyncio.run(
        evidence.retrieve_evidence("US inflation fell by 50% in 2024.", use_llm=False)
    )

    assert len(citations) == 1
    assert citations[0]["tier"] == "primary"
    assert citations[0]["retrieval_status"] == "ok"
    assert "2.9%" in citations[0]["snippet"]


# ── BLS: the figure must match the period the claim is about ──


def _http_returning(monkeypatch, module, payload, calls=None):
    """Point a module's httpx client at one canned JSON payload."""

    class Response:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return payload

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, **kwargs):
            if calls is not None:
                calls.append((url, kwargs.get("params", {})))
            return Response()

    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **_kwargs: Client())


def _cpi_2022():
    """Published CPI-U index values for 2021 and 2022."""
    index = {
        2021: [261.582, 263.014, 264.877, 267.054, 269.195, 271.696, 273.003, 273.567, 274.310, 276.589, 277.948, 278.802],
        2022: [281.148, 283.716, 287.504, 289.109, 292.296, 296.311, 296.276, 296.171, 296.808, 298.012, 297.711, 296.797],
    }
    data = [
        {"year": str(year), "period": f"M{month:02d}", "value": str(value)}
        for year, values in index.items()
        for month, value in enumerate(values, 1)
    ]
    return {"status": "REQUEST_SUCCEEDED", "Results": {"series": [{"data": data}]}}


def test_bls_connector_reports_the_month_and_peak_a_claim_is_about(monkeypatch):
    # Regression: only the December rate (6.5%) was returned, which set
    # contradicting evidence against a true claim about June.
    from app import evidence

    _http_returning(monkeypatch, evidence, _cpi_2022())
    snippet = asyncio.run(evidence.search_bls_cpi("US inflation peaked at 9.1% in June 2022"))[0]["snippet"]

    assert "June 2022: 9.1%" in snippet
    assert "highest in 2022: 9.1% (June)" in snippet
    assert "December 2022: 6.5%" in snippet


def test_bls_connector_stays_silent_about_a_month_it_has_no_figure_for(monkeypatch):
    from app import evidence

    payload = _cpi_2022()
    series = payload["Results"]["series"][0]
    series["data"] = [p for p in series["data"] if not (p["year"] == "2022" and p["period"] == "M12")]
    _http_returning(monkeypatch, evidence, payload)

    assert asyncio.run(evidence.search_bls_cpi("US inflation was 6.5% in December 2022")) == []


def test_bls_connector_ignores_the_inflation_reduction_act(monkeypatch):
    from app import evidence

    calls = []
    _http_returning(monkeypatch, evidence, _cpi_2022(), calls)
    assert asyncio.run(evidence.search_bls_cpi("The US Inflation Reduction Act of 2022 allocated $369 billion")) == []
    assert asyncio.run(evidence.search_bls_cpi("High inflation makes us all poorer over time")) == []
    assert calls == []


def test_direct_figures_do_not_replace_web_search(monkeypatch):
    from app import config, evidence

    monkeypatch.setattr(config.settings, "official_sources_enabled", True)

    async def bls(_claim):
        return [{
            "title": "CPI-U", "url": "https://data.bls.gov/timeseries/CUUR0000SA0", "source": "bls_cpi_api",
            "snippet": "June 2022: 9.1%.", "relevance": 1.0, "retrieval_status": "ok",
        }]

    async def nothing(_claim):
        return []

    async def search(_query, max_results=15):
        return [{"title": "Fact check", "url": "https://www.factcheck.org/inflation", "source": "searxng"}]

    async def fetch(url):
        return evidence.FetchedPage(html="<p>US inflation peaked at 9.1% in June 2022, the highest for 40 years.</p>", final_url=url)

    monkeypatch.setattr(evidence, "search_bls_cpi", bls)
    monkeypatch.setattr(evidence, "search_world_bank", nothing)
    monkeypatch.setattr(evidence, "search_evidence", search)
    monkeypatch.setattr(evidence, "fetch_page", fetch)

    citations = asyncio.run(evidence.retrieve_evidence("US inflation peaked at 9.1% in June 2022"))
    assert {c["publisher"] for c in citations} == {"data.bls.gov", "factcheck.org"}


# ── World Bank ──


def _world_bank_payload():
    def row(year, value):
        return {
            "indicator": {"id": "SL.UEM.TOTL.ZS", "value": "Unemployment, total (% of total labor force)"},
            "country": {"id": "IE", "value": "Ireland"}, "date": year, "value": value,
        }

    return [{"page": 1}, [row("2024", 4.31), row("2023", 4.34), row("2022", None)]]


def test_world_bank_returns_labelled_annual_figures(monkeypatch):
    from app import connectors

    calls = []
    _http_returning(monkeypatch, connectors, _world_bank_payload(), calls)
    results = asyncio.run(connectors.search_world_bank("Irish unemployment averaged 4.3% in 2024"))

    assert len(results) == 1
    assert results[0]["url"] == "https://data.worldbank.org/indicator/SL.UEM.TOTL.ZS?locations=IE"
    assert "Annual figures. 2023: 4.3; 2024: 4.3." in results[0]["snippet"]
    assert "/country/IRL/indicator/SL.UEM.TOTL.ZS" in calls[0][0]
    assert calls[0][1]["date"] == "2023:2025"


def test_world_bank_does_not_set_annual_averages_against_a_monthly_claim(monkeypatch):
    from app import connectors

    calls = []
    _http_returning(monkeypatch, connectors, _world_bank_payload(), calls)
    assert asyncio.run(connectors.search_world_bank("Irish unemployment fell to 4.0% in October 2024")) == []
    assert calls == []


def test_world_bank_needs_both_a_country_and_a_measure(monkeypatch):
    from app import connectors

    calls = []
    _http_returning(monkeypatch, connectors, _world_bank_payload(), calls)
    for claim in (
        "Unemployment fell to 4% last year",
        "Ireland won the match in 2024",
        "The population of Northern Ireland is 1.9 million",
        "Unemployment worries many of us in 2024",
    ):
        assert asyncio.run(connectors.search_world_bank(claim)) == [], claim
    assert calls == []


def test_month_detection_does_not_mistake_the_verb_may():
    from app.connectors import month_in

    assert month_in("Unemployment may rise above 5% in 2024") is None
    assert month_in("Unemployment rose in May") == 5
    assert month_in("May 2024 saw a rise") == 5
    assert month_in("Prices fell in August 2024") == 8


# ── FactCheck.org ──


def test_factcheck_org_searches_by_keyword_and_skips_translations(monkeypatch):
    from app import connectors

    calls = []
    _http_returning(monkeypatch, connectors, [
        {"link": "https://www.factcheck.org/2025/01/x/", "title": {"rendered": "Vaccines &#8216;and&#8217; Autism"}},
        {"link": "https://www.factcheck.org/es/2025/01/x/", "title": {"rendered": "Vacunas"}},
    ], calls)
    results = asyncio.run(connectors.search_factcheck_org("Do the vaccines cause autism in 2024?"))

    assert [r["url"] for r in results] == ["https://www.factcheck.org/2025/01/x/"]
    assert results[0]["title"] == "Vaccines \u2018and\u2019 Autism"
    assert calls[0][1]["search"] == "vaccine cause autism"


def test_connectors_survive_malformed_payloads(monkeypatch):
    from app import connectors

    for payload in ({"error": "x"}, [{"message": "bad"}], None, ["x"]):
        _http_returning(monkeypatch, connectors, payload)
        assert asyncio.run(connectors.search_world_bank("Irish unemployment was 4.3% in 2024")) == []
        assert asyncio.run(connectors.search_factcheck_org("vaccines autism study")) == []
