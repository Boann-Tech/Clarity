/**
 * Background Service Worker — the core verification engine.
 *
 * Responsibilities:
 *   - Receives page text from content scripts
 *   - Routes claims to the verification pipeline
 *   - Calls the Clarity backend API for evidence retrieval
 *   - Caches results in memory
 *   - Opens the side panel on click
 *
 * Evidence-before-verdict rule: every supported/contradicted/misleading
 * verdict requires at least one fetched and validated citation URL.
 */

import type { PagePayload, ClaimCheck, AppSettings } from "../shared/protocol.js"
import {
  DEFAULT_SETTINGS,
  applyBatchOutcome,
  chunkClaims,
  extractCandidates,
  fetchBatchAssessments,
  resolveSettings,
  selectCheckableClaims,
} from "../shared/protocol.js"

/* ───────── Configuration ───────── */

const SETTINGS_KEY = "clarity_settings"

async function getSettings(): Promise<AppSettings> {
  try {
    const result = await chrome.storage.local.get(SETTINGS_KEY)
    return resolveSettings(result[SETTINGS_KEY])
  } catch {
    return DEFAULT_SETTINGS
  }
}

/* ───────── State ───────── */

const claimCache = new Map<string, { result: ClaimCheck; timestamp: number }>()
const CACHE_TTL_MS = 30 * 60 * 1000 // 30 minutes

const CONTEXT_MENU_ID = "clarity-check-selection"
const PENDING_SELECTION_KEY = "clarity_pending_selection"

/* ───────── Entry point ───────── */

chrome.runtime.onInstalled.addListener(() => {
  console.log("[Clarity] Extension installed. Side panel available.")
  chrome.contextMenus.create({
    id: CONTEXT_MENU_ID,
    title: 'Check this claim with Clarity: "%s"',
    contexts: ["selection"],
  })
})

// Open side panel when the toolbar icon is clicked
chrome.action.onClicked.addListener(async (tab) => {
  if (tab.id) {
    await chrome.sidePanel.open({ tabId: tab.id })
    await chrome.sidePanel.setOptions({
      tabId: tab.id,
      path: "panel/panel.html",
    })
  }
})

// Right-click a text selection -> check it as a standalone claim. The side
// panel may not be open (or even loaded) yet, so the selection is handed
// off via a short-lived storage entry — the reliable path for a cold panel
// open — plus a live runtime message that just pokes an already-open panel
// to go re-read that same storage entry now, rather than waiting for its
// own next load. The panel treats storage as the single source of truth
// (read-then-remove) precisely so this can't double-process one selection:
// even if the panel's own load happens to race with this message, only one
// of them finds the entry still there.
chrome.contextMenus.onClicked.addListener(async (info, tab) => {
  if (info.menuItemId !== CONTEXT_MENU_ID || !tab?.id) return
  const claimText = info.selectionText?.trim()
  if (!claimText) return

  await chrome.sidePanel.open({ tabId: tab.id })
  await chrome.sidePanel.setOptions({ tabId: tab.id, path: "panel/panel.html" })

  await chrome.storage.local.set({
    [PENDING_SELECTION_KEY]: { text: claimText, url: tab.url ?? "", ts: Date.now() },
  })
  chrome.runtime.sendMessage({ type: "CHECK_SELECTION" }).catch(() => {
    // No listener yet — the panel was just opened and hasn't loaded. It
    // will pick the same claim up from storage on load instead.
  })
})

/* ───────── Message handling ───────── */

chrome.runtime.onMessage.addListener((
  message: { type: string; payload?: PagePayload; claim?: string; data?: Record<string, unknown>; settings?: { maxClaims?: number } },
  _sender,
  sendResponse,
) => {
  if (message.type === "CHECK_PAGE" && message.payload) {
    handlePageCheck(message.payload, message.settings?.maxClaims)
      .then(sendResponse)
      .catch((err) => sendResponse({ error: err.message }))
    return true
  }
  if (message.type === "CHECK_CLAIM_TEXT" && typeof message.claim === "string") {
    handleSingleClaimCheck(message.claim)
      .then(sendResponse)
      .catch((err) => sendResponse({ error: err.message }))
    return true
  }
  if (message.type === "GET_PAGE_TEXT_FOR_TAB" && typeof message.data?.tabId === "number") {
    getPagePayloadForTab(message.data.tabId)
      .then(sendResponse)
      .catch((err) => sendResponse({ error: err instanceof Error ? err.message : String(err) }))
    return true
  }
})

/* ───────── Page extraction bridge ───────── */

async function getPagePayloadForTab(tabId: number): Promise<PagePayload> {
  try {
    return await chrome.tabs.sendMessage(tabId, { type: "GET_PAGE_TEXT" }) as PagePayload
  } catch {
    // Content scripts are not retroactively injected into a page opened before
    // install/reload. Inject only after the user's explicit Check action;
    // activeTab grants temporary access without broad host permissions.
    await chrome.scripting.executeScript({
      target: { tabId },
      files: ["content/extractor.js"],
    })
    return await chrome.tabs.sendMessage(tabId, { type: "GET_PAGE_TEXT" }) as PagePayload
  }
}

/* ───────── Verification pipeline ───────── */

async function handlePageCheck(payload: PagePayload, maxClaims = 10): Promise<{ claims: ClaimCheck[] }> {
  const candidates = extractCandidates(payload)
  const limit = Math.min(Math.max(maxClaims, 1), 20)
  const checkableClaims = selectCheckableClaims(candidates, limit)
  return { claims: await checkClaims(checkableClaims) }
}

// A user-selected claim (via the right-click context menu) is checked
// verbatim: it skips extractCandidates/selectCheckableClaims entirely,
// since the user explicitly chose this exact text rather than Clarity
// guessing it's checkable from page-scan heuristics.
async function handleSingleClaimCheck(claimText: string): Promise<{ claims: ClaimCheck[] }> {
  const trimmed = claimText.trim().slice(0, 500)
  if (!trimmed) return { claims: [] }
  return { claims: await checkClaims([trimmed]) }
}

async function checkClaims(checkableClaims: string[]): Promise<ClaimCheck[]> {
  if (checkableClaims.length === 0) {
    return []
  }

  const resolved = new Map<string, ClaimCheck>()
  const pending: string[] = []
  for (const claim of checkableClaims) {
    const cached = claimCache.get(claim)
    if (cached && Date.now() - cached.timestamp < CACHE_TTL_MS) {
      resolved.set(claim, cached.result)
    } else {
      pending.push(claim)
    }
  }

  if (pending.length > 0) {
    const settings = await getSettings()
    await Promise.all(
      chunkClaims(pending, 10).map(async (chunk) => {
        const outcome = await fetchBatchAssessments(chunk, settings)
        const results = applyBatchOutcome(chunk, outcome)
        // Only cache real backend answers. Offline / rejected outcomes are
        // transient and must be retried on the next check, not pinned for
        // CACHE_TTL_MS.
        const cacheable = outcome !== null && "results" in outcome
        chunk.forEach((claim, index) => {
          if (cacheable) {
            claimCache.set(claim, { result: results[index], timestamp: Date.now() })
          }
          resolved.set(claim, results[index])
        })
      }),
    )
  }

  return checkableClaims.map((claim) => resolved.get(claim)!)
}
