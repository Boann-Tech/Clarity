/**
 * Finding the claims worth checking on a page.
 *
 * Runs entirely in the browser, so only the sentences chosen here are ever
 * sent to the backend. Each sentence is scored on how specific and checkable
 * it is, and the best are kept: a page usually opens with a headline, a byline
 * and some scene-setting, so taking its first sentences checks the wrong ones.
 */

import type { PagePayload } from "./protocol.js"

const MIN_LENGTH = 25
const MAX_LENGTH = 400

/* ───────── Sentences ───────── */

const BOUNDARY = /[.!?]["'”’)\]]*\s+(?=["'“‘(\[]?[A-Z0-9£$€])/g
/** Footnote markers such as "[12]". Keep in sync with REFERENCE_MARKER in extractor.ts. */
const REFERENCE_MARKER = /\s?\[\d{1,3}\]/g
const ABBREVIATIONS = new Set(
  ("mr mrs ms dr prof st jr sr vs inc ltd co corp gov sen rep gen jan feb mar apr jun jul aug sep sept oct nov dec " +
    "fig approx al est").split(" "),
)

/** Whether the full stop ending `before` belongs to an abbreviation. */
function isAbbreviation(before: string, after: string): boolean {
  if (/(?:^|[\s("'“‘])(?:[A-Za-z]\.)+$/.test(before)) return true
  const word = /([A-Za-z]+)\.$/.exec(before)?.[1]
  if (!word) return false
  if (word === "No") return /^\d/.test(after)
  return ABBREVIATIONS.has(word.toLowerCase())
}

/**
 * Split on line breaks and sentence ends, but not inside figures ("1.7%"),
 * initials ("U.S.") or common abbreviations ("Feb. 2021"). Reference markers
 * are left out.
 */
export function splitSentences(text: string): string[] {
  const sentences: string[] = []
  for (const line of text.replace(REFERENCE_MARKER, "").split(/\n+/)) {
    let start = 0
    for (const match of line.matchAll(BOUNDARY)) {
      const end = match.index + match[0].length
      if (isAbbreviation(line.slice(start, match.index + 1), line.slice(end))) continue
      sentences.push(line.slice(start, end))
      start = end
    }
    sentences.push(line.slice(start))
  }
  return sentences.map((s) => s.replace(/\s+/g, " ").trim()).filter(Boolean)
}

/* ───────── Checkability ───────── */

const PAGE_FURNITURE =
  /\bcookies?\b|\bsubscri(?:be|ption)|\bsign (?:up|in)\b|\blog ?in\b|\bnewsletter|\ball rights reserved\b|©|\bclick here\b|\bread more\b|\badvertisement\b|\bgetty images\b|^(?:photograph|photo|image|picture|credit)\b.*:|\bprivacy policy\b|\bterms of (?:use|service)\b|\bfollow us\b|\bjavascript\b|^by [A-Z][a-z]+ [A-Z]|^(?:published|updated|last updated)\b/i

const OPINION =
  /\b(?:terrible|awful|wonderful|brilliant|disgraceful|beautiful|ridiculous|stupid|amazing|delicious|welcome (?:change|move|step)|in my (?:view|opinion))\b|\b(?:i|we) (?:think|believe|feel|hope|wish)\b/i

/** [pattern, points]. Specifics add, vagueness and speculation subtract. */
const SIGNALS: Array<[RegExp, number]> = [
  // A figure with a unit is the most checkable thing a sentence can hold.
  [/\d\s?(?:%|per ?cent\b|percent\b|°)|[£$€]\s?\d|\b\d[\d,.]*\s(?:thousand|million|billion|trillion|tonnes|people|deaths|cases|jobs)\b/i, 3],
  [/\b(?:19|20)\d{2}\b/, 1],
  [/\d/, 1],
  [/\b(?:rose|rises?|fell|falls?|fallen|increased?s?|decreased?s?|grew|dropped|declined|doubled|halved|peaked|reached|caused?s?|causing|linked to|leads? to|prevents?|cures?|kills?|killed|reduces?|raises?|contains?|banned|passed|signed|voted|won|lost|founded|invented|discovered|approved|spent|earned|born|died)\b/i, 2],
  [/\b(?:the (?:first|only|world's)|largest|biggest|highest|lowest|smallest|oldest|longest|fewest)\b/i, 2],
  [/\b(?:most|least|record|more than|less than|fewer than|twice|half of|majority of|one in \w+)\b/i, 1],
  [/\b(?:according to|study|studies|researchers|scientists|survey|census|report(?:ed)?|figures|data|statistics|evidence)\b/i, 1],
  // A name inside the sentence, not just its capitalised first word.
  [/[a-z,;]\s+(?:the\s+)?[A-Z][A-Za-z]{2,}|\b[A-Z]{2,}\b/, 1],
  [/\b(?:will|would|could|might|should|expects? to|is likely to|hopes? to|plans? to)\b/i, -2],
  [/\b(?:i|i'm|i've|we|we're|we've|you|you're|my|our|your)\b/i, -2],
  // Meaningless without the sentence before it.
  [/^(?:it|he|she|they|this|that|these|those|his|her|their|its|there)\b/i, -2],
  [/\b(?:the same (?:month|year|day|period|time)|that (?:month|year|day)|at the time|the (?:former|latter))\b/i, -1],
]

const GOOD_SCORE = 3
const MIN_SCORE = 2

function score(sentence: string): number {
  return SIGNALS.reduce((total, [pattern, points]) => total + (pattern.test(sentence) ? points : 0), 0)
}

/** Sentences on the page that could be claims at all, in page order. */
export function extractCandidates(payload: PagePayload): string[] {
  // An unpunctuated line in an article is a heading, caption or menu item.
  // Posts and captions are often written without full stops.
  const needsFullStop = payload.kind === "article" || payload.kind === "other"
  return splitSentences(payload.text)
    .filter((s) => s.length >= MIN_LENGTH && s.length <= MAX_LENGTH)
    .filter((s) => !needsFullStop || /[.!]["'”’)\]]*$/.test(s))
    .filter((s) => !/\?["'”’)\]]*$/.test(s))
    .filter((s) => !PAGE_FURNITURE.test(s) && !OPINION.test(s))
}

/**
 * The `limit` most checkable candidates, in their original order. Weaker
 * candidates are used only when nothing on the page scores well.
 */
export function selectCheckableClaims(candidates: string[], limit = 10): string[] {
  const seen = new Set<string>()
  const scored = candidates
    .map((text, position) => ({ text: text.trim(), position, score: score(text) }))
    .filter(({ text }) => {
      const key = text.toLowerCase()
      if (!text || seen.has(key) || OPINION.test(text)) return false
      seen.add(key)
      return true
    })
  const good = scored.filter((c) => c.score >= GOOD_SCORE)
  return (good.length > 0 ? good : scored.filter((c) => c.score >= MIN_SCORE))
    .sort((a, b) => b.score - a.score || a.position - b.position)
    .slice(0, limit)
    .sort((a, b) => a.position - b.position)
    .map((c) => c.text)
}
