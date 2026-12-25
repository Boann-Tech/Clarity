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
    return searched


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
