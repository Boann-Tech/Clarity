/**
 * Content Script — page text extractor for the Clarity extension.
 *
 * Supports: articles, YouTube captions, Twitter/X, Reddit, Facebook web.
 * Injected only when the reader asks for a check. Collects the visible text
 * and sends it to the side panel as a PagePayload.
 */

// Claims are picked out in the browser and only those are sent, so this only
// guards against pathological pages. Long articles must not lose their end.
const MAX_PAGE_TEXT = 200_000

// Kept local (not imported) because this file is injected as a classic content
// script; any import/export makes tsc emit an ES module, which executeScript
// cannot inject. Keep in sync with protocol.isHostMatch.
function isHostMatch(host: string, domain: string): boolean {
  const h = host.toLowerCase()
  const d = domain.toLowerCase()
  return h === d || h.endsWith(`.${d}`)
}

type PageKind = "article" | "youtube" | "social" | "other"

type PagePayload = {
  title: string
  text: string
  url: string
  kind: PageKind
  publishedDate?: string
  author?: string
}

/* ───────── Page type detection ───────── */

function detectPageKind(): PagePayload["kind"] {
  const host = window.location.hostname
  if (isHostMatch(host, "youtube.com") || host === "youtu.be") return "youtube"
  if (isHostMatch(host, "twitter.com") || isHostMatch(host, "x.com")) return "social"
  if (isHostMatch(host, "reddit.com")) return "social"
  if (isHostMatch(host, "facebook.com")) return "social"
  return "article"
}

/**
 * Rendered text of an element, respecting layout-inserted whitespace at
 * block boundaries (paragraphs, list items, etc). Prefer this over
 * `.textContent`, which concatenates every descendant text node with no
 * separator at all — silently gluing adjacent paragraphs together
 * ("...credit cards.The spike...") and defeating the sentence-boundary
 * splitter downstream (extractCandidates in protocol.ts), which requires
 * whitespace after sentence punctuation to find a split point.
 */
function elementText(el: Element | null | undefined): string {
  if (!el) return ""
  return ((el as HTMLElement).innerText ?? el.textContent ?? "").trim()
}

/* ─── Platform-specific extractors ─── */

function extractTwitterText(): string {
  // X/Twitter: extract visible tweets
  const tweets: string[] = []
  // New X layout
  const tweetArticles = document.querySelectorAll('article[data-testid="tweet"]')
  if (tweetArticles.length > 0) {
    tweetArticles.forEach((article) => {
      const text = elementText(article.querySelector('[data-testid="tweetText"]'))
      if (text) tweets.push(text)
    })
    return tweets.join("\n")
  }
  // Fallback: general tweet divs
  const tweetDivs = document.querySelectorAll('div[data-testid="tweetText"]')
  tweetDivs.forEach((el) => {
    const text = elementText(el)
    if (text) tweets.push(text)
  })
  return tweets.join("\n")
}

function extractRedditText(): string {
  const parts: string[] = []

  // Post title
  const titleEl = document.querySelector(
    'shreddit-post[title], h1[slot="title"], div[data-testid="post-title"] a, h1',
  )
  const titleText = elementText(titleEl)
  if (titleText) parts.push(titleText)

  // Post body
  const bodyEl = document.querySelector(
    'shreddit-post [slot="text-body"], div[data-testid="post-container"] div[slot="text-body"], div.entry div.usertext-body div.md, div[data-testid="comment"]',
  )
  const bodyText = elementText(bodyEl)
  if (bodyText) parts.push(bodyText)

  // Comment text if visible
  const comments = document.querySelectorAll(
    'div[data-testid="comment"] div.md, shreddit-comment [slot="comment"]',
  )
  comments.forEach((el) => {
    const text = elementText(el)
    if (text.length > 40) parts.push(text)
  })

  return parts.join("\n")
}

function extractFacebookText(): string {
  const parts: string[] = []

  // Post messages
  const postMessages = document.querySelectorAll(
    'div[data-ad-preview="message"], div[data-ad-rendering-role="story_message"], div.userContent, div[role="article"] div[dir="auto"]',
  )
  postMessages.forEach((el) => {
    const text = elementText(el)
    if (text.length > 30) parts.push(text)
  })

  return parts.slice(0, 10).join("\n") // limit to 10 posts
}

/* ───────── Generic article text extraction ───────── */

const TEXT_BLOCKS = "p, li, blockquote, h1, h2, h3, h4, td, dd"
const NOT_ARTICLE_TEXT =
  'nav, aside, footer, figure, button, [role="navigation"], [role="complementary"], [aria-hidden="true"]'

/** Text of the paragraphs in `root`, one per line, without menus, captions or related links. */
function blockText(root: Element): string {
  return Array.from(root.querySelectorAll(TEXT_BLOCKS))
    // Take the outermost block only, so "li > p" is not read twice.
    .filter((el) => !el.closest(NOT_ARTICLE_TEXT) && !el.parentElement?.closest(TEXT_BLOCKS))
    .map(elementText)
    .filter(Boolean)
    .join("\n")
}

const MIN_ARTICLE_CHARS = 200

function extractArticleText(): string {
  const selectors = [
    '[itemprop="articleBody"]',
    ".article-body",
    ".entry-content",
    ".post-content",
    "article",
    '[role="article"]',
    "main",
  ]

  for (const sel of selectors) {
    // A page can hold several <article>s, such as teasers. Read the longest.
    const longest = Array.from(document.querySelectorAll(sel), blockText)
      .reduce((best, text) => (text.length > best.length ? text : best), "")
    if (longest.length >= MIN_ARTICLE_CHARS) return longest
  }

  const blocks = blockText(document.body)
  return blocks.length >= MIN_ARTICLE_CHARS ? blocks : elementText(document.body)
}

/* ───────── YouTube caption extraction ───────── */

function extractYouTubeCaptions(): string {
  // Visible transcript segments if user opened the transcript panel
  const segments = document.querySelectorAll(
    'ytd-transcript-segment-renderer .segment-text, [id^="segments-container"] .segment, div.segment',
  )
  if (segments.length > 0) {
    return Array.from(segments)
      .map((s) => s.textContent?.trim())
      .filter(Boolean)
      .join(" ")
  }

  // Fallback: title + description
  const title = document.querySelector("h1 yt-formatted-string")?.textContent ?? ""
  const description = document.querySelector("#description yt-formatted-string")?.textContent ?? ""
  return `${title}. ${description}`.trim()
}

/* ───────── Publication date ───────── */

const YEAR_MS = 365 * 24 * 60 * 60 * 1000

/** The page's publication date as YYYY-MM-DD, or undefined if unknown or unhelpful. */
function publicationDate(): string | undefined {
  const structured = Array.from(document.querySelectorAll('script[type="application/ld+json"]'), (el) => el.textContent ?? "").join("\n")
  const published =
    document.querySelector('meta[property="article:published_time"], meta[itemprop="datePublished"], meta[name="date"]')?.getAttribute("content") ??
    /"datePublished"\s*:\s*"([^"]+)"/.exec(structured)?.[1] ??
    document.querySelector("article time[datetime], main time[datetime]")?.getAttribute("datetime")
  const modified =
    document.querySelector('meta[property="article:modified_time"]')?.getAttribute("content") ??
    /"dateModified"\s*:\s*"([^"]+)"/.exec(structured)?.[1]
  const date = /^\d{4}-\d{2}-\d{2}/.exec(published ?? "")?.[0]
  // A page kept up to date for years, such as an encyclopedia entry, says
  // nothing about when its sentences were written.
  if (date && modified && Date.parse(modified) - Date.parse(date) > YEAR_MS) return undefined
  return date
}

/* ───────── Public API ───────── */

function collectPagePayload(): PagePayload {
  const kind = detectPageKind()
  let text = ""
  const host = window.location.hostname

  if (kind === "youtube") {
    text = extractYouTubeCaptions()
  } else if (isHostMatch(host, "twitter.com") || isHostMatch(host, "x.com")) {
    text = extractTwitterText()
  } else if (isHostMatch(host, "reddit.com")) {
    text = extractRedditText()
  } else if (isHostMatch(host, "facebook.com")) {
    text = extractFacebookText()
  } else {
    text = extractArticleText()
  }

  const title = document.title || window.location.pathname

  return {
    title,
    text: text.slice(0, MAX_PAGE_TEXT),
    url: window.location.href,
    kind,
    publishedDate: publicationDate(),
  }
}

/* ───────── Highlight checked claims on the page ───────── */

const HIGHLIGHT_STYLE_ID = "clarity-hl-style"
const HIGHLIGHT_COLOURS: Record<string, string> = {
  supported: "rgba(34,197,94,0.30)",
  contradicted: "rgba(239,68,68,0.30)",
  misleading: "rgba(245,158,11,0.32)",
  unverified: "rgba(148,163,184,0.32)",
}
const highlightName = (verdict: string) => `clarity-${verdict}`

function ensureHighlightStyles(): void {
  if (document.getElementById(HIGHLIGHT_STYLE_ID)) return
  const style = document.createElement("style")
  style.id = HIGHLIGHT_STYLE_ID
  style.textContent = Object.entries(HIGHLIGHT_COLOURS)
    .map(([verdict, colour]) => `::highlight(${highlightName(verdict)}) { background-color: ${colour}; }`)
    .join("\n")
  document.documentElement.appendChild(style)
}

function clearHighlights(): void {
  for (const verdict of Object.keys(HIGHLIGHT_COLOURS)) CSS.highlights.delete(highlightName(verdict))
}

// Kept local for the same reason as isHostMatch. Keep in sync with claims.ts,
// which leaves these markers out of the claims looked for here.
const REFERENCE_MARKER = /\s?\[\d{1,3}\]/g

/**
 * The page's text with whitespace collapsed and reference markers left out, and
 * where each character came from.
 */
function indexPageText(): { text: string; at: Array<{ node: Text; offset: number }> } {
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, {
    acceptNode: (node) =>
      node.parentElement?.closest("script, style, noscript, textarea")
        ? NodeFilter.FILTER_REJECT
        : NodeFilter.FILTER_ACCEPT,
  })
  let text = ""
  const at: Array<{ node: Text; offset: number }> = []
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    const raw = node.data
    for (let offset = 0; offset < raw.length; offset++) {
      const isSpace = /\s/.test(raw[offset])
      if (isSpace && (text === "" || text.endsWith(" "))) continue
      text += isSpace ? " " : raw[offset]
      at.push({ node, offset })
    }
  }
  // Working backwards keeps the earlier positions valid.
  for (const marker of [...text.matchAll(REFERENCE_MARKER)].reverse()) {
    at.splice(marker.index, marker[0].length)
  }
  return { text: text.replace(REFERENCE_MARKER, ""), at }
}

/**
 * Mark each checked claim where it appears on the page, and return how many
 * were found. Uses the CSS Custom Highlight API: it paints ranges without
 * touching the page's DOM, so it can cross links and bold text and cannot
 * break the page's own scripts.
 */
function highlightClaimsOnPage(claims: Array<{ text: string; verdict: string }>): number {
  clearHighlights()
  if (claims.length === 0) return 0
  ensureHighlightStyles()

  const { text, at } = indexPageText()
  let highlighted = 0
  for (const claim of claims) {
    if (!(claim.verdict in HIGHLIGHT_COLOURS)) continue
    const wanted = claim.text.replace(/\s+/g, " ").trim()
    const start = wanted ? text.indexOf(wanted) : -1
    if (start === -1) continue
    const first = at[start]
    const last = at[start + wanted.length - 1]
    const range = document.createRange()
    range.setStart(first.node, first.offset)
    range.setEnd(last.node, last.offset + 1)
    const name = highlightName(claim.verdict)
    const highlight = CSS.highlights.get(name) ?? new Highlight()
    highlight.add(range)
    CSS.highlights.set(name, highlight)
    highlighted++
  }
  return highlighted
}

/* ───────── Listen for requests from background ───────── */

// readPage (panel.ts) re-injects this script via
// chrome.scripting.executeScript whenever a plain sendMessage to an
// already-injected instance fails — e.g. a stale instance left over from
// before the extension itself was reloaded. Re-running this file would
// otherwise register a second onMessage listener alongside the first,
// racing to answer every future message. Guard with a flag on `window`
// (survives across separate injections into the same document, unlike a
// module-scope variable, since each injection gets a fresh script scope)
// so a re-injection only ever adds the listener once.
const INJECTED_FLAG = "__clarityExtractorListening"
if (!(window as unknown as Record<string, boolean>)[INJECTED_FLAG]) {
  ;(window as unknown as Record<string, boolean>)[INJECTED_FLAG] = true

  chrome.runtime.onMessage.addListener(
    (
      message: { type: string; claims?: Array<{ text: string; verdict: string }> },
      _sender,
      sendResponse,
    ) => {
      if (message.type === "GET_PAGE_TEXT") {
        const payload = collectPagePayload()
        sendResponse(payload)
        return
      }
      if (message.type === "HIGHLIGHT_CLAIMS") {
        const highlighted = highlightClaimsOnPage(message.claims ?? [])
        sendResponse({ highlighted })
        return
      }
      if (message.type === "CLEAR_HIGHLIGHTS") {
        clearHighlights()
        sendResponse({ ok: true })
        return
      }
    },
  )
}