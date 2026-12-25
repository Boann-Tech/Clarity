"""Evidence must reach the reader exactly as the source wrote it."""

from app.text import content_terms, extract_text_from_html, find_passage, split_sentences

CSO = "Annual inflation in Ireland fell to 1.7% in August 2024, the CSO said."


def test_decimal_figures_survive_extraction():
    # Regression: text was split on every full stop, so "1.7%" became "1" and
    # the rest of the sentence was thrown away.
    text = extract_text_from_html(f"<article><p>{CSO}</p></article>")
    assert text == CSO
    assert find_passage(text, "Irish inflation fell to 1.7%")[0] == CSO


def test_entities_are_decoded_and_blocks_stay_apart():
    text = extract_text_from_html("<h1>Prices</h1><p>Food &amp; fuel cost &euro;5&nbsp;more.</p><script>x()</script>")
    assert text == "Prices\nFood & fuel cost €5 more."


def test_long_navigation_does_not_hide_the_article():
    # Regression: only the first 8,000 characters were read, which on many
    # official sites is all menu.
    html = f"<nav>{'Menu item link ' * 2000}</nav><div>{'<p>Filler sentence about nothing much.</p>' * 400}<p>{CSO}</p></div>"
    text = extract_text_from_html(html)
    assert "Menu item" not in text
    assert find_passage(text, CSO)[0].endswith(CSO)


def test_main_content_is_preferred_when_substantial():
    html = f"<div>Related: inflation in Ireland rose to 9%.</div><main><p>{CSO}</p>{'<p>More detail here.</p>' * 40}</main>"
    assert "9%" not in extract_text_from_html(html)


def test_unclosed_navigation_does_not_swallow_the_page():
    assert CSO in extract_text_from_html(f"<nav><a>Home</a><div><p>{CSO}</p></div>")


def test_sentences_split_only_at_real_boundaries():
    text = "The U.S. rate was 2.5%. It was the lowest since Feb. 2021, Dr. Lee said. See No. 4 for more! Prices rose."
    assert split_sentences(text) == [
        "The U.S. rate was 2.5%.",
        "It was the lowest since Feb. 2021, Dr. Lee said.",
        "See No. 4 for more!",
        "Prices rose.",
    ]


def test_terms_ignore_case_plurals_possessives_and_separators():
    assert content_terms("Ireland's prices, and the 5,395,980 people") == ["ireland", "price", "5395980", "people"]


def test_passage_matching_ignores_punctuation():
    page = "Prices rose in June.\nThe weather was fine.\nInflation, however, fell."
    passage, relevance = find_passage(page, "inflation fell", max_chars=30)
    assert passage == "Inflation, however, fell."
    assert relevance == 1.0


def test_page_about_something_else_yields_no_passage():
    # Regression: the first 600 characters of any page were used as evidence.
    assert find_passage("Our cookie policy explains how this site works. " * 20, CSO) == ("", 0.0)
    assert find_passage("", CSO) == ("", 0.0)


def test_passage_respects_the_length_limit():
    page = " ".join(f"Inflation in Ireland sentence number {n} with several more words in it." for n in range(50))
    passage, _ = find_passage(page, CSO, max_chars=200)
    assert 0 < len(passage) <= 200
    passage, _ = find_passage("Inflation in Ireland " + "word " * 500, CSO, max_chars=200)
    assert len(passage) <= 200 and passage.endswith("…")


def test_passage_continues_past_a_heading_to_its_answer():
    page = "Fact Check\nIs the Great Wall of China visible from the Moon?\nNo. Astronauts have said it cannot be seen."
    assert "cannot be seen" in find_passage(page, "The Great Wall of China is visible from the Moon")[0]


def test_passage_opens_with_the_matching_sentence():
    page = f"Online ISSN: 2009-5767\nStatistical release, 11am\n{CSO}\nTransport costs also fell."
    assert find_passage(page, CSO)[0] == f"{CSO} Transport costs also fell."


def test_reference_markers_do_not_hide_sentence_ends():
    assert split_sentences("Rates fell by 5%.[12] The study found more. It rose [3] again.[4][5] Then it stopped.") == [
        "Rates fell by 5%.[12]", "The study found more.", "It rose [3] again.[4][5]", "Then it stopped.",
    ]


def test_passage_holds_the_figures_the_claim_turns_on():
    # Regression: the passage started just after the sentence with the figures,
    # because rarer words such as "airfares" counted for as much.
    page = (
        "Consumer Price Index August 2024\n"
        "Recreation & Culture (-1.4%) and Transport (-0.8%) were the only divisions that fell compared with July.\n"
        + "Notes on how the index is compiled and published each month.\n" * 5
        + "Recreation & Culture decreased due to a fall in package holiday prices. "
        "Transport fell on the back of lower prices for airfares.\n"
        + "Table 3 shows contributions by division.\n" * 20
    )
    claim = "Recreation and culture prices fell by 1.4% in August, while transport dipped 0.8% on the back of lower airfares."
    assert "(-1.4%) and Transport (-0.8%)" in find_passage(page, claim, max_chars=200)[0]


def test_a_matching_figure_about_something_else_is_not_enough():
    page = "Rainfall was 1.4% above average in Cork.\nInflation in Ireland eased in August as prices fell, the CSO said."
    assert find_passage(page, "Inflation in Ireland fell to 1.4% in August, the CSO said", 100)[0].startswith("Inflation")
