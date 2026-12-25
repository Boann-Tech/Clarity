/**
 * Background service worker: opens the side panel and hands it work.
 *
 * Checks themselves run in the panel (panel/panel.ts), which lives as long as
 * the reader is looking at it. Chrome may stop a service worker at any time.
 */

const CONTEXT_MENU_ID = "clarity-check-selection"
const PENDING_SELECTION_KEY = "clarity_pending_selection"

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({
    id: CONTEXT_MENU_ID,
    title: 'Check this claim with Clarity: "%s"',
    contexts: ["selection"],
  })
})

/** Tell an open panel something. Rejects when none is open, which is fine. */
function notifyPanel(message: { type: string; tabId?: number }): void {
  chrome.runtime.sendMessage(message).catch(() => undefined)
}

// Clicking the toolbar icon opens the panel. It is also how Chrome grants
// access to a page (activeTab), so tell a panel that is already open and may
// be waiting for that access.
chrome.action.onClicked.addListener(async (tab) => {
  if (!tab.id) return
  await chrome.sidePanel.open({ tabId: tab.id })
  notifyPanel({ type: "TAB_ACCESS_GRANTED", tabId: tab.id })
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
  await chrome.storage.local.set({
    [PENDING_SELECTION_KEY]: { text: claimText, url: tab.url ?? "", tabId: tab.id, ts: Date.now() },
  })
  notifyPanel({ type: "CHECK_SELECTION" })
})
