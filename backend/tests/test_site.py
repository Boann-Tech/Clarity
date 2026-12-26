"""The landing page is served by the API, and keeps the promises it makes."""

import re

import pytest
from fastapi.testclient import TestClient

from app.main import SITE_DIR, app
from app.sources import classify_domain

client = TestClient(app)
PAGE = (SITE_DIR / "index.html").read_text(encoding="utf-8")
CARDS = re.findall(r'<article class="card" data-view="(\w+)" data-verdict="(\w+)">(.*?)</article>', PAGE, re.S)


def test_landing_page_is_served_with_a_strict_policy():
    response = client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/html")
    assert "default-src 'none'" in response.headers["content-security-policy"]
    assert client.head("/").status_code == 200


def test_every_local_file_the_page_uses_is_served():
    css = (SITE_DIR / "assets" / "style.css").read_text(encoding="utf-8")
    files = set(re.findall(r'(?:href|src)="(assets/[^"]+)"', PAGE))
    files |= {f"assets/{path}" for path in re.findall(r'url\("([^"]+)"\)', css)}
    assert len(files) >= 5
    for file in files:
        assert client.get(f"/{file}").status_code == 200, file


def test_page_loads_nothing_from_other_sites():
    assert not re.search(r'<(?:script|link|img)[^>]+(?:src|href)="(?:https?:)?//', PAGE)
    assert not re.search(r"<style|<script(?![^>]+src=)| style=| on\w+=", PAGE)


def test_site_does_not_hide_missing_api_routes_or_leak_files():
    assert client.get("/api/nope").status_code == 404
    assert client.get("/assets/../main.py").status_code == 404
    assert client.get("/assets/%2e%2e/%2e%2e/main.py").status_code == 404


@pytest.mark.parametrize("name,verdict,card", CARDS, ids=[card[0] for card in CARDS])
def test_example_verdicts_follow_the_evidence_rule(name, verdict, card):
    tiers = {classify_domain(url).tier for url in re.findall(r'href="(https://[^"]+)"', card)}
    settled = bool(tiers & {"primary", "fact_check"})
    assert settled == (verdict in {"supported", "contradicted", "misleading"})


def test_every_example_has_a_button_and_a_matching_answer():
    buttons = re.findall(r'data-show="(\w+)" data-verdict="(\w+)"[^>]*><span>(.*?)</span>', PAGE)
    assert len(CARDS) == 5
    assert buttons == [(name, verdict, re.search(r"<blockquote>(.*?)</blockquote>", card)[1]) for name, verdict, card in CARDS]
