"""Tests for optional production search-provider adapters."""

import asyncio


def test_brave_search_maps_web_results(monkeypatch):
    from app import evidence

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "web": {
                    "results": [{
                        "title": "Official statistic",
                        "url": "https://www.imf.org/example",
                        "description": "Authoritative economic evidence.",
                    }]
                }
            }

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())
    monkeypatch.setattr(evidence.settings, "brave_search_api_key", "test-key")

    results = asyncio.run(evidence.search_brave("IMF growth forecast", 5))

    assert results == [{
        "title": "Official statistic",
        "url": "https://www.imf.org/example",
        "snippet": "Authoritative economic evidence.",
        "source": "brave_search",
    }]


def test_serpapi_maps_organic_results(monkeypatch):
    from app import evidence

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "organic_results": [{
                    "title": "WHO guidance",
                    "link": "https://www.who.int/example",
                    "snippet": "Primary health guidance.",
                }]
            }

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, *_args, **_kwargs):
            return Response()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())
    monkeypatch.setattr(evidence.settings, "serpapi_key", "test-key")

    results = asyncio.run(evidence.search_serpapi("WHO guidance", 5))

    assert results == [{
        "title": "WHO guidance",
        "url": "https://www.who.int/example",
        "snippet": "Primary health guidance.",
        "source": "serpapi",
    }]


def test_searxng_maps_results_and_is_off_until_configured(monkeypatch):
    from app import evidence

    requested = []

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"results": [{"title": "CPI August 2024", "url": "https://www.cso.ie/x", "content": "Prices"}, {"title": "no url"}]}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, params):
            requested.append((url, params))
            return Response()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())
    monkeypatch.setattr(evidence.settings, "searxng_url", None)
    assert asyncio.run(evidence.search_searxng("cpi", 5)) == []
    assert requested == []

    monkeypatch.setattr(evidence.settings, "searxng_url", "http://searxng:8080/")
    assert asyncio.run(evidence.search_searxng("cpi", 5)) == [
        {"title": "CPI August 2024", "url": "https://www.cso.ie/x", "snippet": "Prices", "source": "searxng"}
    ]
    assert requested == [("http://searxng:8080/search", {"q": "cpi", "format": "json"})]


def test_ddg_is_left_alone_for_a_while_after_a_challenge(monkeypatch):
    from app import evidence

    posts = []

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **_kwargs):
            posts.append(url)
            return type("Response", (), {"status_code": 202, "url": url, "text": ""})()

    monkeypatch.setattr(evidence.httpx, "AsyncClient", lambda **_kwargs: Client())
    assert asyncio.run(evidence.search_ddg("a")) == []
    assert asyncio.run(evidence.search_ddg("b")) == []
    assert len(posts) == 1


def test_ddg_is_left_alone_for_a_while_after_a_timeout(monkeypatch):
    # Regression: every search waited for DuckDuckGo to time out again.
    from app import evidence

    attempts = []

    def client(**_kwargs):
        attempts.append(1)
        raise evidence.httpx.ConnectTimeout("no answer")

    monkeypatch.setattr(evidence.httpx, "AsyncClient", client)
    assert asyncio.run(evidence.search_ddg("a")) == []
    assert asyncio.run(evidence.search_ddg("b")) == []
    assert len(attempts) == 1


def test_authoritative_candidates_are_fetched_before_news():
    from app.evidence import _curate_search_results

    urls = ["https://www.rte.ie/1", "https://www.cso.ie/2", "https://blog.example/3", "https://www.snopes.com/4"]
    curated = _curate_search_results([{"url": url} for url in urls])
    assert [r["url"] for r in curated] == ["https://www.cso.ie/2", "https://www.snopes.com/4", "https://www.rte.ie/1"]


def _count_queries(monkeypatch, results):
    from app import evidence

    searched = []

    async def search(query, max_results=15):
        searched.append(query)
        return results

    async def unreachable(_url):
        return None

    monkeypatch.setattr(evidence, "search_evidence", search)
    monkeypatch.setattr(evidence, "fetch_page", unreachable)
    asyncio.run(evidence.retrieve_evidence_multi("Inflation was 1.7% in August 2024", ["one", "two", "three"]))
    # Nothing here settles the claim, so a fact-check search always follows.
    assert searched[-1].startswith("fact check ")
    return searched[:-1]


def test_further_queries_run_only_when_the_first_finds_too_little(monkeypatch):
    # Regression: three searches for each of ten claims at once got the free
    # engines to block Clarity, and would waste a paid quota.
    official = [{"url": f"https://www.cso.ie/{n}", "source": "searxng"} for n in range(4)]
    assert _count_queries(monkeypatch, official) == ["one"]
    assert _count_queries(monkeypatch, official[:2]) == ["one", "two", "three"]


def test_keyword_matches_and_news_do_not_end_the_search_early(monkeypatch):
    weak = [{"url": f"https://www.factcheck.org/{n}", "source": "factcheck_org"} for n in range(4)]
    weak += [{"url": f"https://www.rte.ie/{n}", "source": "bing_rss"} for n in range(4)]
    assert _count_queries(monkeypatch, weak) == ["one", "two", "three"]


def _cited(monkeypatch, source, page_text):
    from app import evidence

    async def search(_query, max_results=15):
        return [{"title": "T", "url": "https://www.factcheck.org/a", "source": source}]

    async def fetch(url):
        return evidence.FetchedPage(html=f"<article><p>{page_text}</p></article>", final_url=url)

    monkeypatch.setattr(evidence, "search_evidence", search)
    monkeypatch.setattr(evidence, "fetch_page", fetch)
    return asyncio.run(evidence.retrieve_evidence_multi("UK unemployment averaged 12% in 2023.", ["q"]))


def test_keyword_only_matches_must_discuss_more_of_the_claim(monkeypatch):
    # Regression: a page on US oil output was listed as evidence about UK
    # unemployment, because both say "averaged" and "2023".
    oil = "Crude oil production in the U.S. averaged nearly 13 million barrels per day in 2023, a record."
    assert _cited(monkeypatch, "factcheck_org", oil) == []
    assert len(_cited(monkeypatch, "searxng", oil)) == 1
    jobs = "Official figures show that UK unemployment averaged 4% in 2023, well below that figure."
    assert len(_cited(monkeypatch, "factcheck_org", jobs)) == 1


def test_web_search_hits_are_fetched_before_keyword_only_matches():
    from app.evidence import _curate_search_results

    results = [
        {"url": "https://www.rte.ie/1", "source": "searxng"},
        {"url": "https://www.factcheck.org/1", "source": "factcheck_org"},
        {"url": "https://www.cso.ie/1", "source": "searxng"},
    ]
    assert [r["url"] for r in _curate_search_results(results)] == [
        "https://www.cso.ie/1", "https://www.factcheck.org/1", "https://www.rte.ie/1",
    ]


def _check_myth(monkeypatch, relations, use_llm=True):
    """Check a claim where the named queries and the fact-check query find different pages."""
    from app import evidence

    searched, read = [], []

    async def search(query, max_results=15):
        searched.append(query)
        page = "https://www.snopes.com/ten-percent" if query.startswith("fact check") else "https://www.nih.gov/brain"
        return [{"title": "T", "url": page, "source": "searxng"}]

    async def fetch(url):
        read.append(url)
        return evidence.FetchedPage(
            html="<article><p>Whether humans only use 10% of their brains is discussed here at length.</p></article>",
            final_url=url,
        )

    def classify(_claim, passages):
        return [
            {"index": p["index"], "relation": relations[p["url"]], "llm_confidence": 0.9, "classified": True}
            for p in passages
        ]

    monkeypatch.setattr(evidence, "search_evidence", search)
    monkeypatch.setattr(evidence, "fetch_page", fetch)
    monkeypatch.setattr("app.llm.classify_passages", classify)
    citations = asyncio.run(
        evidence.retrieve_evidence_multi("Humans only use 10% of their brains.", ["NIH brain activity"], use_llm=use_llm)
    )
    return searched, read, citations


def test_an_unsettled_claim_is_looked_up_with_fact_checkers(monkeypatch):
    # Regression: common myths stayed Unverified, because every query named an
    # official body and none looked for the fact checks that settle them.
    searched, read, citations = _check_myth(
        monkeypatch, {"https://www.nih.gov/brain": "context", "https://www.snopes.com/ten-percent": "contradicts"}
    )
    assert searched == ["NIH brain activity", "fact check Humans only use 10% of their brains"]
    assert read == ["https://www.nih.gov/brain", "https://www.snopes.com/ten-percent"]
    assert [(c["publisher"], c["relation"]) for c in citations] == [
        ("snopes.com", "contradicts"), ("nih.gov", "context"),
    ]


def test_a_settled_claim_is_not_searched_again(monkeypatch):
    searched, _, citations = _check_myth(monkeypatch, {"https://www.nih.gov/brain": "contradicts"})
    assert searched == ["NIH brain activity"]
    assert len(citations) == 1


def test_without_a_model_any_trusted_source_ends_the_search(monkeypatch):
    searched, _, _ = _check_myth(monkeypatch, {}, use_llm=False)
    assert searched == ["NIH brain activity"]


def test_archived_papers_are_evidence_but_cannot_settle_a_claim():
    # Regression: a fringe paper in PubMed Central was weighed equally against
    # gov.uk on "5G spreads COVID-19". The archive hosts any published paper.
    from app.evidence import _curate_search_results
    from app.sources import classify_domain
    from app.verdict import calculate_verdict, verdict_is_backed

    for host in ("pmc.ncbi.nlm.nih.gov", "pubmed.ncbi.nlm.nih.gov", "www.ncbi.nlm.nih.gov"):
        assert classify_domain(f"https://{host}/articles/1").tier == "research_paper"
    assert classify_domain("https://www.nih.gov/news").tier == "primary"

    paper = {"url": "https://pmc.ncbi.nlm.nih.gov/a", "tier": "research_paper", "relation": "supports", "snippet": "x"}
    official = {"url": "https://www.gov.uk/5g", "tier": "primary", "relation": "contradicts", "snippet": "x"}
    assert not verdict_is_backed("supported", [paper])
    assert not verdict_is_backed("misleading", [paper, official])
    assert verdict_is_backed("contradicted", [paper, official])
    alone = calculate_verdict([paper])
    assert alone.verdict == "unverified" and "research paper" in alone.explanation

    order = _curate_search_results([
        {"url": "https://www.rte.ie/1", "source": "searxng"},
        {"url": "https://www.factcheck.org/1", "source": "factcheck_org"},
        {"url": "https://pmc.ncbi.nlm.nih.gov/1", "source": "searxng"},
        {"url": "https://www.gov.uk/1", "source": "searxng"},
    ])
    assert [r["url"].split("/")[2] for r in order] == ["www.gov.uk", "pmc.ncbi.nlm.nih.gov", "www.factcheck.org", "www.rte.ie"]
