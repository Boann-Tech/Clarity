/**
 * Side panel: finds the claims on a page, checks them and shows the evidence,
 * with tabs for Check, History and Settings.
 */

import { checkClaims, sessionCache } from "../shared/checker.js"
import { extractCandidates, selectCheckableClaims } from "../shared/claims.js"
import type { AppSettings, Citation, ClaimCheck, PagePayload, Relation } from "../shared/protocol.js"
import {
  DEFAULT_SETTINGS,
  assessPageUrl,
  checkReadiness,
  mergeHistory,
  normalizeBackendUrl,
  resolveSettings,
} from "../shared/protocol.js"

/* ───────── DOM refs ───────── */

const byId = <T extends HTMLElement>(id: string) => document.getElementById(id) as T

const checkBtn = byId<HTMLButtonElement>("checkBtn")
const resultsEl = byId<HTMLDivElement>("results")
const emptyState = byId<HTMLDivElement>("emptyState")
const statusBadge = byId<HTMLSpanElement>("statusBadge")
const progressBar = byId<HTMLDivElement>("progressBar")
const progressContainer = byId<HTMLDivElement>("progressContainer")
const readinessNotice = byId<HTMLDivElement>("readinessNotice")
const sourcePage = byId<HTMLParagraphElement>("sourcePage")

const settingsBackendUrl = byId<HTMLInputElement>("settingsBackendUrl")
const settingsBackendToken = byId<HTMLInputElement>("settingsBackendToken")
const settingsMaxClaims = byId<HTMLInputElement>("settingsMaxClaims")
const settingsStatus = byId<HTMLSpanElement>("settingsStatus")
const testConnectionStatus = byId<HTMLSpanElement>("testConnectionStatus")

const historyList = byId<HTMLDivElement>("historyList")

/* ───────── Constants ───────── */

const HISTORY_KEY = "clarity_claim_history"
const SETTINGS_KEY = "clarity_settings"
const PENDING_SELECTION_KEY = "clarity_pending_selection"
const MAX_HISTORY = 50
const PENDING_SELECTION_MAX_AGE_MS = 15_000
const MIN_CLAIM_LENGTH = 10
const MAX_CLAIM_LENGTH = 500

/** Entries saved by version 0.1 have no citations. */
type HistoryEntry = Omit<ClaimCheck, "citations"> & { citations?: Citation[]; url: string }

interface PendingSelection {
  text: string
  url: string
  tabId?: number
  ts: number
}

/* ───────── Helpers ───────── */

function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, className = "", text = "", ...children: Node[]
): HTMLElementTagNameMap[K] {
  const node = document.createElement(tag)
  if (className) node.className = className
  if (text) node.textContent = text
  node.append(...children)
  return node
}

function setStatus(text: string, kind: "" | "active" | "error" = "") {
  statusBadge.textContent = text
  statusBadge.className = `status-badge ${kind}`
}

function showMessage(...paragraphs: string[]) {
  emptyState.replaceChildren(...paragraphs.map((text) => el("p", "", text)))
  emptyState.hidden = false
}

/* ───────── Tabs ───────── */

const TABS = ["Check", "History", "Settings"] as const
type Tab = (typeof TABS)[number]

function showTab(active: Tab) {
  for (const tab of TABS) {
    const button = byId<HTMLButtonElement>(`tab${tab}`)
    button.setAttribute("aria-selected", String(tab === active))
    button.tabIndex = tab === active ? 0 : -1
    byId(`panel${tab}`).hidden = tab !== active
  }
  if (active === "Check") void refreshReadiness()
  if (active === "History") void renderHistory()
  if (active === "Settings") void loadSettings()
}

TABS.forEach((tab, index) => {
  const button = byId<HTMLButtonElement>(`tab${tab}`)
  button.addEventListener("click", () => showTab(tab))
  button.addEventListener("keydown", (event) => {
    const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0
    if (!step) return
    const target = TABS[(index + step + TABS.length) % TABS.length]
    showTab(target)
    byId(`tab${target}`).focus()
  })
})

/* ───────── Settings ───────── */

async function getSettings(): Promise<AppSettings> {
  try {
    const result = await chrome.storage.local.get(SETTINGS_KEY)
    return resolveSettings(result[SETTINGS_KEY])
  } catch {
    return DEFAULT_SETTINGS
  }
}

async function loadSettings() {
  const settings = await getSettings()
  settingsBackendUrl.value = settings.backendUrl
  settingsBackendToken.value = settings.backendToken
  settingsMaxClaims.value = String(settings.maxClaims)
}

async function storeSettings(settings: AppSettings, message: string) {
  await chrome.storage.local.set({ [SETTINGS_KEY]: settings })
  await loadSettings()
  settingsStatus.textContent = message
  setTimeout(() => { settingsStatus.textContent = "" }, 2000)
}

/** Warn before a check, not after it, when the backend can't give verdicts. */
async function refreshReadiness() {
  const settings = await getSettings()
  const { level, message } = await checkReadiness(settings.backendUrl, settings.backendToken)
  readinessNotice.hidden = level === "ready"
  readinessNotice.className = `notice ${level}`
  readinessNotice.textContent = message
}

async function testConnection() {
  testConnectionStatus.className = "settings-status"
  testConnectionStatus.textContent = "Testing…"
  const { level, message } = await checkReadiness(settingsBackendUrl.value, settingsBackendToken.value.trim())
  testConnectionStatus.className = `settings-status ${level}`
  testConnectionStatus.textContent = message
}

byId("saveSettingsBtn").addEventListener("click", () => storeSettings(resolveSettings({
  backendUrl: normalizeBackendUrl(settingsBackendUrl.value),
  backendToken: settingsBackendToken.value.trim(),
  maxClaims: parseInt(settingsMaxClaims.value) || DEFAULT_SETTINGS.maxClaims,
}), "Saved"))
byId("resetSettingsBtn").addEventListener("click", () => storeSettings(DEFAULT_SETTINGS, "Defaults restored"))
byId("testConnectionBtn").addEventListener("click", testConnection)

/* ───────── Claim cards ───────── */

const VERDICT_LABELS: Record<string, string> = {
  supported: "Supported",
  contradicted: "Contradicted",
  misleading: "Misleading",
  unverified: "Unverified",
  not_checkable: "Not checkable",
}
const RELATION_LABELS: Record<Relation, string> = {
  supports: "Supports",
  contradicts: "Contradicts",
  context: "Related",
}
const TIER_LABELS: Record<Citation["sourceTier"], string> = {
  primary: "Primary source",
  fact_check: "Fact checker",
  research_paper: "Research paper",
  secondary_news: "News report",
}
const SOURCES_SHOWN = 3

function verdictBadge(check: Pick<ClaimCheck, "verdict" | "failed">): HTMLSpanElement {
  if (check.failed) return el("span", "verdict-label verdict-failed", "Not checked")
  const known = check.verdict in VERDICT_LABELS
  return el("span", `verdict-label verdict-${known ? check.verdict : "unverified"}`, VERDICT_LABELS[check.verdict] ?? check.verdict)
}

/** Link to the quoted words themselves, where the browser can find them. */
function citationUrl(citation: Citation): string {
  const line = citation.snippet.split("\n").find((text) => text.split(" ").length >= 5)
  if (!line || citation.url.includes("#")) return citation.url
  const words = line.replace(/…$/, "").split(" ").slice(0, 8).join(" ")
  return `${citation.url}#:~:text=${encodeURIComponent(words).replace(/-/g, "%2D")}`
}

function sourceItem(citation: Citation): HTMLElement {
  const link = el("a", "", citation.title)
  link.href = citationUrl(citation)
  link.target = "_blank"
  link.rel = "noreferrer"
  const meta = [citation.publisher, TIER_LABELS[citation.sourceTier], citation.publishedDate].filter(Boolean).join(" · ")
  const item = el("li", "citation", "",
    el("div", "citation-head", "", el("span", `relation relation-${citation.relation}`, RELATION_LABELS[citation.relation]), link),
    el("div", "citation-meta", meta),
  )
  if (citation.snippet) {
    // Clamped to a few lines until opened, so long passages stay readable.
    item.append(el("details", "passage", "", el("summary", "", citation.snippet)))
  }
  return item
}

function sourceList(citations: Citation[]): Node[] {
  if (citations.length === 0) return []
  const nodes: Node[] = [el("ul", "citations", "", ...citations.slice(0, SOURCES_SHOWN).map(sourceItem))]
  const rest = citations.slice(SOURCES_SHOWN)
  if (rest.length > 0) {
    nodes.push(el("details", "more-sources", "",
      el("summary", "", `${rest.length} more source${rest.length === 1 ? "" : "s"}`),
      el("ul", "citations", "", ...rest.map(sourceItem)),
    ))
  }
  return nodes
}

function reportLink(check: ClaimCheck): HTMLElement {
  const body = `Claim: ${check.claim}\nVerdict: ${check.verdict}\nExplanation: ${check.explanation}\n\nWhat is wrong:\n`
  const link = el("a", "report-link", "Report a wrong verdict")
  link.href = `mailto:clarity@boanntech.com?subject=${encodeURIComponent("Incorrect verdict report")}&body=${encodeURIComponent(body)}`
  return link
}

/** Everything under the claim itself; shared by results and history. */
function assessmentNodes(check: ClaimCheck): Node[] {
  const row = el("div", "verdict-row", "", verdictBadge(check))
  const decided = check.verdict === "supported" || check.verdict === "contradicted" || check.verdict === "misleading"
  if (decided) row.append(el("span", "confidence", `${Math.round(check.confidence * 100)}% confidence`))
  const nodes: Node[] = [row]
  if (check.checkedAs) nodes.push(el("p", "checked-as", `Checked as: ${check.checkedAs}`))
  nodes.push(el("p", "explanation", check.explanation), ...sourceList(check.citations))
  if (decided && check.needsHumanReview) {
    nodes.push(el("p", "review-flag", "⚑ Low confidence. Read the sources before relying on this."))
  }
  if (!check.failed) nodes.push(reportLink(check))
  return nodes
}

function pendingCard(claim: string): HTMLElement {
  return el("article", "claim-card pending", "",
    el("blockquote", "claim-quote", claim),
    el("p", "explanation", "Looking for evidence…"),
  )
}

function fillCard(card: HTMLElement, check: ClaimCheck) {
  card.className = "claim-card"
  card.replaceChildren(el("blockquote", "claim-quote", check.claim), ...assessmentNodes(check))
}

/* ───────── History ───────── */

async function getHistory(): Promise<HistoryEntry[]> {
  try {
    const result = await chrome.storage.local.get(HISTORY_KEY)
    return (result[HISTORY_KEY] as HistoryEntry[]) ?? []
  } catch {
    return []
  }
}

async function saveToHistory(checks: ClaimCheck[], url: string) {
  const entries = checks.filter((check) => !check.failed).map((check) => ({ ...check, url }))
  if (entries.length === 0) return
  await chrome.storage.local.set({ [HISTORY_KEY]: mergeHistory(await getHistory(), entries, MAX_HISTORY) })
}

async function renderHistory() {
  const history = await getHistory()
  if (history.length === 0) {
    historyList.replaceChildren(el("p", "empty-state", "No checks yet."))
    return
  }
  historyList.replaceChildren(...history.map((entry) => {
    const summary = el("summary", "", "",
      el("span", "history-claim", entry.claim),
      el("span", "history-meta", "", verdictBadge(entry), el("span", "history-date", new Date(entry.checkedAt).toLocaleDateString())),
    )
    const card = el("details", "history-card", "", summary, ...assessmentNodes({ ...entry, citations: entry.citations ?? [] }).slice(1))
    if (assessPageUrl(entry.url) === null) {
      const page = el("a", "report-link", "Open the page")
      page.href = entry.url
      page.target = "_blank"
      card.append(" · ", page)
    }
    return card
  }))
}

byId("clearHistoryBtn").addEventListener("click", async () => {
  await chrome.storage.local.set({ [HISTORY_KEY]: [] })
  await renderHistory()
})

/* ───────── Running a check ───────── */

/** The check in progress. Starting another, or pressing Stop, aborts it. */
let running: AbortController | undefined
/** Tab the reader asked to check before Chrome had granted access to it. */
let awaitingAccessTo: number | undefined

const IDLE_LABEL = "Check claims on this page"

function setRunning(controller: AbortController | undefined) {
  running = controller
  checkBtn.textContent = controller ? "Stop" : IDLE_LABEL
  progressContainer.hidden = !controller
  resultsEl.setAttribute("aria-busy", String(Boolean(controller)))
}

async function runCheck(claims: string[], cards: HTMLElement[], url: string, page?: PagePayload, tabId?: number) {
  const controller = new AbortController()
  setRunning(controller)
  progressBar.style.width = "0%"
  const total = claims.length
  const done: ClaimCheck[] = []
  const report = () => {
    progressBar.style.width = `${(done.length / total) * 100}%`
    setStatus(`${done.length} of ${total} checked`, "active")
  }
  report()
  try {
    await checkClaims(claims, {
      settings: await getSettings(),
      cache: sessionCache,
      signal: controller.signal,
      page,
      onResult: (index, result) => {
        if (controller.signal.aborted) return
        done.push(result)
        fillCard(cards[index], result)
        report()
        if (tabId !== undefined) highlightOnPage(tabId, done)
      },
    })
    const failed = done.filter((check) => check.failed).length
    if (failed > 0) setStatus(failed === total ? "not checked" : `${failed} not checked`, "error")
    else setStatus(`${total} claim${total === 1 ? "" : "s"} checked`)
  } catch (err) {
    if (!controller.signal.aborted) {
      console.error("[Clarity] check failed:", err)
      setStatus("error", "error")
    } else if (running === controller) {
      setStatus("stopped")
    }
    cards.filter((card) => card.classList.contains("pending")).forEach((card) => card.remove())
  } finally {
    if (running === controller) setRunning(undefined)
    await saveToHistory(done, url)
  }
}

function highlightOnPage(tabId: number, checks: ClaimCheck[]) {
  const claims = checks.filter((check) => !check.failed).map((check) => ({ text: check.claim, verdict: check.verdict }))
  // The page may have been closed or left. Highlights are only a visual aid.
  chrome.tabs.sendMessage(tabId, { type: "HIGHLIGHT_CLAIMS", claims }).catch(() => undefined)
}

/* ───────── Check the page ───────── */

async function readPage(tabId: number): Promise<PagePayload> {
  try {
    return await chrome.tabs.sendMessage(tabId, { type: "GET_PAGE_TEXT" })
  } catch {
    // Not injected yet. This happens only after the reader asks for a check,
    // and only on a page they have given access to (activeTab).
    // injectImmediately: otherwise Chrome waits for the page to finish loading,
    // and one slow advert can hold that up indefinitely.
    await chrome.scripting.executeScript({ target: { tabId }, files: ["content/extractor.js"], injectImmediately: true })
    return await chrome.tabs.sendMessage(tabId, { type: "GET_PAGE_TEXT" })
  }
}

function clearResults() {
  resultsEl.querySelectorAll(".claim-card").forEach((card) => card.remove())
  emptyState.hidden = true
  sourcePage.hidden = true
}

async function checkPage(tab?: chrome.tabs.Tab) {
  tab ??= (await chrome.tabs.query({ active: true, currentWindow: true }))[0]
  if (!tab?.id) return
  awaitingAccessTo = undefined
  clearResults()

  // Chrome hides a tab's address until the reader grants access by clicking
  // the toolbar icon, and withdraws it when they move to another site.
  if (!tab.url) {
    awaitingAccessTo = tab.id
    setStatus("needs access")
    showMessage(
      "Click the Clarity icon in the Chrome toolbar to let it read this page. The check will then start.",
      "Chrome asks for this each time you move to a new site, so Clarity never reads a page you haven't chosen.",
    )
    return
  }
  const ineligible = assessPageUrl(tab.url)
  if (ineligible) {
    setStatus("can't check")
    showMessage(ineligible)
    return
  }

  let payload: PagePayload
  try {
    setStatus("reading page…", "active")
    payload = await readPage(tab.id)
  } catch (err) {
    console.error("[Clarity] could not read the page:", err)
    setStatus("error", "error")
    showMessage("Clarity could not read this page. Reload it, click the Clarity icon in the toolbar and try again.")
    return
  }

  const { maxClaims } = await getSettings()
  const claims = selectCheckableClaims(extractCandidates(payload), maxClaims)
  if (claims.length === 0) {
    setStatus("no claims")
    showMessage(
      payload.kind === "youtube"
        ? "No checkable claims were found. Open the video's transcript (“…more”, then “Show transcript”) and check again."
        : "No checkable factual claims were found on this page.",
      "To check a particular sentence, select it, right-click and choose “Check this claim with Clarity”.",
    )
    return
  }

  sourcePage.textContent = `From: ${payload.title}`
  sourcePage.hidden = false
  const cards = claims.map(pendingCard)
  resultsEl.append(...cards)
  await runCheck(claims, cards, payload.url, payload, tab.id)
}

checkBtn.addEventListener("click", () => {
  if (running) running.abort()
  else void checkPage()
})

/* ───────── Check one selected claim (right-click menu) ───────── */

async function checkSelection({ text, url, tabId }: PendingSelection) {
  const claim = text.replace(/\s+/g, " ").trim().slice(0, MAX_CLAIM_LENGTH)
  running?.abort()
  showTab("Check")
  if (claim.length < MIN_CLAIM_LENGTH) {
    setStatus("can't check")
    showMessage("That selection is too short to check. Select a full sentence.")
    return
  }
  emptyState.hidden = true
  const card = pendingCard(claim)
  resultsEl.prepend(card)
  // Choosing the menu item also gives access to the page. The check can go
  // ahead without the page's details if it can't be read, such as a PDF.
  const page = tabId === undefined ? undefined : await readPage(tabId).catch(() => undefined)
  await runCheck([claim], [card], url, page)
}

/** A right-click "Check this claim" hands off the selection two ways: a
 * live runtime message (for an already-open panel) and a short-lived
 * storage entry (for a panel that was just opened and is only now loading).
 * Both paths funnel through here: storage is the single source of truth, so
 * whichever call reads-then-removes the pending entry first wins, and the
 * other finds it already gone. The synchronous in-flight guard closes the
 * remaining race within this one document, where two concurrent calls could
 * otherwise both read the entry before either removes it.
 */
let takingSelection = false

async function takePendingSelection(): Promise<PendingSelection | undefined> {
  if (takingSelection) return
  takingSelection = true
  try {
    const result = await chrome.storage.local.get(PENDING_SELECTION_KEY)
    const pending = result[PENDING_SELECTION_KEY] as PendingSelection | undefined
    if (!pending) return
    await chrome.storage.local.remove(PENDING_SELECTION_KEY)
    return Date.now() - pending.ts <= PENDING_SELECTION_MAX_AGE_MS ? pending : undefined
  } catch {
    return undefined
  } finally {
    takingSelection = false
  }
}

async function checkPendingSelection() {
  const pending = await takePendingSelection()
  if (pending) await checkSelection(pending)
}

/* ───────── Messages from the worker ───────── */

chrome.runtime.onMessage.addListener((message: { type: string; tabId?: number }) => {
  if (message.type === "CHECK_SELECTION") void checkPendingSelection()
  // The reader pressed Check, was asked to click the icon, and now has.
  if (message.type === "TAB_ACCESS_GRANTED" && message.tabId === awaitingAccessTo && message.tabId !== undefined) {
    void chrome.tabs.get(message.tabId).then(checkPage)
  }
})

void refreshReadiness()
void checkPendingSelection()
