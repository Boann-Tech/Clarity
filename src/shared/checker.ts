/**
 * Runs claim checks and reports each result as it arrives.
 *
 * Each claim is its own request, a few at a time. The backend charges one
 * rate-limit unit per uncached claim either way, and a slow or failing claim
 * then costs only itself: the rest still appear, as soon as they are ready.
 */

import type { AppSettings, ClaimCheck, PagePayload } from "./protocol.js"
import { applyBatchOutcome, fetchBatchAssessments, pageContext } from "./protocol.js"

const CONCURRENCY = 3
const CACHE_TTL_MS = 30 * 60 * 1000
const CACHE_PREFIX = "clarity_result:"

/** Remembers results until the browser closes. */
export interface ResultCache {
  get(key: string): Promise<ClaimCheck | undefined>
  set(key: string, result: ClaimCheck): Promise<void>
}

export const sessionCache: ResultCache = {
  async get(key) {
    const stored = CACHE_PREFIX + key
    const entry = (await chrome.storage.session.get(stored))[stored] as { result: ClaimCheck; at: number } | undefined
    return entry && Date.now() - entry.at < CACHE_TTL_MS ? entry.result : undefined
  },
  async set(key, result) {
    await chrome.storage.session.set({ [CACHE_PREFIX + key]: { result, at: Date.now() } })
  },
}

/** Whether a result is a finding, rather than a failure or an empty search that may do better next time. */
function isWorthRemembering(result: ClaimCheck): boolean {
  return !result.failed && (result.citations.length > 0 || result.verdict === "not_checkable")
}

export interface CheckOptions {
  settings: AppSettings
  cache: ResultCache
  onResult: (index: number, result: ClaimCheck) => void
  /** The page the claims come from. */
  page?: Pick<PagePayload, "title" | "url" | "publishedDate">
  signal?: AbortSignal
  fetchFn?: typeof fetch
}

/** Check every claim. Resolves when all are reported; rejects only if aborted. */
export async function checkClaims(claims: string[], options: CheckOptions): Promise<void> {
  const { settings, cache, onResult, signal, fetchFn, page } = options
  const context = page && pageContext(page)
  let next = 0
  // Once the backend is unreachable or refuses the token, every other claim
  // would fail the same way, so report that without asking again.
  let blocked: { outcome: { error: string } | null } | undefined

  async function worker(): Promise<void> {
    while (next < claims.length) {
      signal?.throwIfAborted()
      const index = next++
      const claim = claims[index]
      // The same sentence can mean different things on different pages.
      const key = context ? `${claim}\n${JSON.stringify(context)}` : claim
      const cached = await cache.get(key).catch(() => undefined)
      if (cached) {
        onResult(index, cached)
        continue
      }
      const outcome = blocked ? blocked.outcome : await fetchBatchAssessments([claim], settings, fetchFn, signal, context)
      if (outcome === null || ("error" in outcome && outcome.error === "HTTP 401")) blocked = { outcome }
      const [result] = applyBatchOutcome([claim], outcome)
      onResult(index, result)
      if (isWorthRemembering(result)) await cache.set(key, result).catch(() => undefined)
    }
  }

  await Promise.all(Array.from({ length: Math.min(CONCURRENCY, claims.length) }, worker))
}
