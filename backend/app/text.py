"""Turn a fetched page into the passage that bears on a claim.

Evidence must reach the reader and the model exactly as the source wrote it,
so nothing here rewrites text: figures keep their decimal points, sentences
are only ever split at real boundaries, and a passage is a contiguous run of
the source's own sentences.
"""

from __future__ import annotations

import math
import re
from html.parser import HTMLParser

# Never readable content.
_ALWAYS_SKIP = {"script", "style", "noscript", "template", "svg", "iframe", "select", "button", "title"}
# Site furniture. <form> is deliberately absent: many government sites wrap
# the whole page in one.
_FURNITURE = {"nav", "header", "footer", "aside"}
_MAIN = {"main", "article"}
_BLOCK = {
    "address", "article", "blockquote", "br", "caption", "dd", "div", "dl", "dt", "figcaption",
    "figure", "h1", "h2", "h3", "h4", "h5", "h6", "hr", "li", "main", "ol", "p", "pre",
    "section", "table", "tbody", "tfoot", "thead", "tr", "ul",
}

# A page whose <main>/<article> holds at least this much text is read from
# there alone; anything shorter is probably a teaser, so read the whole body.
_MIN_MAIN_CHARS = 400
_MIN_BODY_CHARS = 200


class _TextExtractor(HTMLParser):
    def __init__(self, skip: set[str]) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_tags = skip
        self._skipping: list[str] = []
        self._main_depth = 0
        self.body: list[str] = []
        self.main: list[str] = []

    def _emit(self, text: str) -> None:
        self.body.append(text)
        if self._main_depth:
            self.main.append(text)

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in self._skip_tags:
            self._skipping.append(tag)
        if tag in _MAIN:
            self._main_depth += 1
        if self._skipping:
            return
        if tag in _BLOCK:
            self._emit("\n")
        elif tag in {"td", "th"}:
            self._emit(" ")

    def handle_startendtag(self, tag: str, attrs) -> None:
        # <svg/> and friends open nothing, so they must not start a skip.
        if not self._skipping and tag in _BLOCK:
            self._emit("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skipping:
            while self._skipping.pop() != tag:
                pass
        if not self._skipping and tag in _BLOCK:
            self._emit("\n")
        if tag in _MAIN and self._main_depth:
            self._main_depth -= 1

    def handle_data(self, data: str) -> None:
        if not self._skipping:
            self._emit(data)


def _tidy(parts: list[str]) -> str:
    lines = (" ".join(line.split()) for line in "".join(parts).split("\n"))
    return "\n".join(line for line in lines if line)


def _parse(html: str, skip: set[str]) -> tuple[str, str]:
    parser = _TextExtractor(skip)
    parser.feed(html)
    parser.close()
    return _tidy(parser.main), _tidy(parser.body)


def extract_text_from_html(html: str, max_chars: int = 200_000) -> str:
    """Readable text of a page, one line per block element.

    Prefers the page's main content. If dropping site furniture leaves almost
    nothing (typically an unclosed <nav>), reads the page again keeping it.
    """
    main, body = _parse(html, _ALWAYS_SKIP | _FURNITURE)
    if len(main) >= _MIN_MAIN_CHARS:
        return main[:max_chars]
    if len(body) < _MIN_BODY_CHARS:
        _, body = _parse(html, _ALWAYS_SKIP)
    return body[:max_chars]


# ── Sentences ──

# A reference marker may follow the full stop: "fell by 5%.[12] The study".
_BOUNDARY = re.compile(r"[.!?][\"'”’)\]]*(?:\[\d{1,3}\])*\s+(?=[\"'“‘(\[]?[A-Z0-9£$€])")
_ABBREVIATIONS = {
    "mr", "mrs", "ms", "dr", "prof", "st", "jr", "sr", "vs", "inc", "ltd", "co", "corp", "gov", "sen",
    "rep", "gen", "jan", "feb", "mar", "apr", "jun", "jul", "aug", "sep", "sept", "oct", "nov", "dec",
    "fig", "approx", "al", "est",
}
_INITIALS = re.compile(r"(?:^|[\s(\"'“‘])(?:[A-Za-z]\.)+$")


def _is_abbreviation(before: str, after: str) -> bool:
    """Whether the full stop ending `before` belongs to an abbreviation."""
    if not before.endswith("."):
        return False
    if _INITIALS.search(before):
        return True
    word = re.search(r"([A-Za-z]+)\.$", before)
    if not word:
        return False
    if word.group(1) == "No":  # "No. 4", but not the sentence "No."
        return after[:1].isdigit()
    return word.group(1).lower() in _ABBREVIATIONS


def split_sentences(text: str) -> list[str]:
    """Split on line breaks and sentence ends, but not inside figures
    ("1.7%"), initials ("U.S.") or common abbreviations ("Feb. 2021").
    """
    sentences: list[str] = []
    for line in text.split("\n"):
        start = 0
        for match in _BOUNDARY.finditer(line):
            if _is_abbreviation(line[start:match.start() + 1], line[match.end():]):
                continue
            sentences.append(line[start:match.end()].strip())
            start = match.end()
        sentences.append(line[start:].strip())
    return [sentence for sentence in sentences if sentence]


# ── Matching a page to a claim ──

_STOPWORDS = frozenset(
    "a about after all also an and any are as at be been but by can could did do does for from had has have he "
    "her his how if in into is it its may might more most no not of on or our over said she should so some such "
    "than that the their them then there these they this those to under up was we were what when which who will "
    "with would you your".split()
)
_WORD = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+(?:['’-][^\W\d_]+)*")


def content_terms(text: str) -> list[str]:
    """Distinct meaningful terms, in order. Case, possessives, plurals and
    thousands separators are ignored so "Prices" matches "price's".
    """
    terms: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if word[0].isdigit():
            terms[word.replace(",", "")] = None
            continue
        word = re.sub(r"['’]s$", "", word)
        if word in _STOPWORDS or len(word) < 2:
            continue
        if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
            word = word[:-1]
        terms[word] = None
    return list(terms)


def _join(sentences: list[str]) -> str:
    """Rejoin neighbouring sentences, keeping a line break after a heading or
    table row so it does not read as part of the next sentence.
    """
    out = ""
    for sentence in sentences:
        if out:
            out += " " if re.search(r"[.!?][\"'”’)\]]*$", out) else "\n"
        out += sentence
    return out


def _clip(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rsplit(" ", 1)[0].rstrip() + "…"


_WINDOW = 3
# How much holding all of the claim's figures multiplies a passage's score.
# Any value from 2 to 5 found the right passage for all seven claims tried.
_FIGURES_BONUS = 3


def _is_figure(term: str) -> bool:
    """A number that is not a year. Years appear throughout most pages."""
    return term[0].isdigit() and not re.fullmatch(r"(?:19|20)\d\d", term)


def find_passage(page_text: str, claim: str, max_chars: int = 600) -> tuple[str, float]:
    """The run of up to three sentences that best covers the claim's terms,
    favouring those that also hold the figures it turns on.

    Returns the passage and the share of the claim's terms it contains
    (0 to 1). A term that is rare on the page counts for more than one
    repeated throughout it. Returns ("", 0.0) when the page does not discuss
    the claim: unrelated text is not evidence.
    """
    wanted = content_terms(claim)
    if not page_text or not wanted:
        return "", 0.0
    sentences = split_sentences(page_text)
    wanted_set = set(wanted)
    matched = [wanted_set.intersection(content_terms(sentence)) for sentence in sentences]
    frequency = {term: sum(term in terms for terms in matched) for term in wanted}
    weight = {term: math.log(1 + len(sentences) / count) for term, count in frequency.items() if count}
    if len(weight) < min(2, len(wanted)):
        return "", 0.0

    figures = {term for term in wanted if _is_figure(term)}

    def score(start: int, end: int) -> float:
        found = set().union(*matched[start:end])
        figures_found = len(found & figures) / len(figures) if figures else 0
        # Multiplied, not added: a matching figure about another subject is worthless.
        return sum(weight[term] for term in found) * (1 + _FIGURES_BONUS * figures_found)

    # Shortest window wins a tie, so padding is never preferred to substance.
    best = max(
        ((start, end) for start in range(len(sentences)) if matched[start]
         for end in range(start + 1, min(start + _WINDOW, len(sentences)) + 1)),
        key=lambda span: (score(*span), span[0] - span[1]),
    )
    start, end = best
    while end - start > 1 and len(_join(sentences[start:end])) > max_chars:
        # Drop whichever end sentence carries less of the claim.
        if score(start + 1, end) >= score(start, end - 1):
            start += 1
        else:
            end -= 1
    covered = set().union(*matched[start:end])

    # Use any room left for what follows: the best match may be a heading or a
    # question whose answer comes next. Never add what came before, because
    # readers see the opening lines first and those must be about the claim.
    while end < len(sentences) and len(_join(sentences[start:end + 1])) <= max_chars:
        end += 1
    return _clip(_join(sentences[start:end]), max_chars), round(len(covered) / len(wanted), 2)
