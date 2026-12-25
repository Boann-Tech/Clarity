/**
 * Shared protocol types and contract functions for the evidence-first
 * claim-checking Chrome extension MVP.
 *
 * Domain-specific verdict system: a claim is never "false" or "true";
 * it is Supported / Contradicted / Misleading / Unverified / NotCheckable.
 *
 * Every verdict requires at least one valid, fetched-and-stored citation URL.
 * Without one, the verdict is downgraded to Unverified at the boundary.
 */

/* ───────── Types ───────── */

export type Verdict =
  | "supported"
  | "contradicted"
  | "misleading"
  | "unverified"
  | "not_checkable"

export type ClaimDomain =
  | "health_science"
  | "economics_finance"
  | "politics_government"
  | "historical"
  | "current_event"
  | "quote_attribution"
  | "other"

/** What a source's passage says about the claim. */
export type Relation = "supports" | "contradicts" | "context"

export interface Citation {
  title: string
  publisher: string
  url: string
  publishedDate: string       // ISO date
  snippet: string
  sourceTier: "primary" | "fact_check" | "research_paper" | "secondary_news"
  relation: Relation
}

export interface ClaimCheck {
  claim: string
  checkability: "checkable" | "not_checkable"
  domain?: ClaimDomain
  verdict: Verdict
  confidence: number          // 0 – 1
  explanation: string
  citations: Citation[]
  needsHumanReview: boolean
  checkedAt: string           // ISO datetime
  /** The claim as it was checked, if details from the page were added to it. */
  checkedAs?: string
  /** The check did not complete, so "unverified" says nothing about the claim. */
  failed?: boolean
}

/* ───────── Raw from LLM ───────── */

export interface RawClaimResponse {
  claim: string
  verdict: string
  confidence: number
  explanation: string
  citations: Citation[]
  checkedAt: string
}

/* ───────── Page snapshot ───────── */

/** The backend's limit. */
const MAX_TITLE_LENGTH = 300

/** What the page around a claim says, to complete a sentence such as "Prices fell in August". */
export interface PageContext {
  title: string
  /** Host name only. The page's full address is never sent. */
  site: string
  published_date?: string
}

export function pageContext({ title, url, publishedDate }: Pick<PagePayload, "title" | "url" | "publishedDate">): PageContext {
  return { title: title.slice(0, MAX_TITLE_LENGTH), site: new URL(url).hostname, published_date: publishedDate }
}

export interface PagePayload {
  title: string
  text: string                // visible body text
  url: string
  kind: "article" | "youtube" | "social" | "other"
  publishedDate?: string
  author?: string
}

/* ───────── Verdict contracts (evidence-before-verdict) ───────── */

function clampConfidence(n: number): number {
  return Math.max(0, Math.min(1, n))
}

/**
 * Validate and sanitise a raw LLM response into a domain-safe ClaimCheck.
 *
 * Safety rules:
 *   1. Supported/Contradicted/Misleading verdicts REQUIRE at least one
 *      valid Citation with a real URL. Without it → Unverified.
 *   2. Misleading requires at least 2 citations.
 *   3. Confidence is clamped to [0, 1].
 *   4. needsHumanReview is set for low-confidence or ambiguous domains.
 */
export function assessmentFromResponse(raw: RawClaimResponse): ClaimCheck {
  const citations = (raw.citations ?? []).filter(
    (c) => c.url && c.url.startsWith("http"),
  )
  const confidence = clampConfidence(raw.confidence)

  let verdict: Verdict
  let explanation: string

  if (raw.verdict === "not_checkable") {
    verdict = "not_checkable"
    explanation = raw.explanation || "This is an opinion, prediction or value statement, not a factual claim."
  } else if (raw.verdict === "unverified") {
    // A legitimate backend verdict (e.g. only secondary-news sources, or no
    // sources at all) - not a garbage/unrecognised string. Keep the backend's
    // own explanation whether or not citations are present: the empty-citation
    // gate below exists to downgrade a verdict that claims evidence it does not
    // have, and an unverified verdict claims nothing.
    verdict = "unverified"
    explanation = raw.explanation || "The available evidence was insufficient for a verdict."
  } else if (citations.length === 0) {
    verdict = "unverified"
    explanation = "No validated citations could be retrieved for this claim."
  } else if (raw.verdict === "misleading" && citations.length < 2) {
    verdict = "unverified"
    explanation = "A misleading verdict requires at least two independent sources."
  } else if (["supported", "contradicted", "misleading"].includes(raw.verdict)) {
    verdict = raw.verdict as Verdict
    explanation = raw.explanation || `Assessment based on ${citations.length} source(s).`
  } else {
    verdict = "unverified"
    explanation = "Verdict type is not recognised without evidence backing."
  }

  // Unverified verdicts carry zero confidence — we don't know what we don't know
  const effectiveConfidence = verdict === "unverified" || verdict === "not_checkable" ? 0 : confidence

  return {
    claim: raw.claim,
    checkability: verdict === "not_checkable" ? "not_checkable" : "checkable",
    verdict,
    confidence: effectiveConfidence,
    explanation,
    citations,
    needsHumanReview: verdict !== "not_checkable" && effectiveConfidence < 0.5,
    checkedAt: raw.checkedAt || new Date().toISOString(),
  }
}

/* ───────── Settings, URL, and host contracts (shared) ───────── */

export interface AppSettings {
  backendUrl: string
  backendToken: string
  maxClaims: number
}

export const DEFAULT_SETTINGS: AppSettings = {
  backendUrl: "http://localhost:8080",
  backendToken: "",
  maxClaims: 10,
}

export function normalizeBackendUrl(url: string): string {
  const trimmed = url.trim().replace(/\/+$/, "")
  if (!trimmed) return DEFAULT_SETTINGS.backendUrl
  return /^https?:\/\//i.test(trimmed) ? trimmed : `http://${trimmed}`
}

export function resolveSettings(stored: unknown): AppSettings {
  const value = (stored ?? {}) as Partial<AppSettings>
  const maxClaims = Number(value.maxClaims)
  return {
    backendUrl: normalizeBackendUrl(String(value.backendUrl ?? DEFAULT_SETTINGS.backendUrl)),
    backendToken: typeof value.backendToken === "string" ? value.backendToken : "",
    maxClaims: Number.isFinite(maxClaims)
      ? Math.min(Math.max(Math.round(maxClaims), 1), 20)
      : DEFAULT_SETTINGS.maxClaims,
  }
}

export function mergeHistory<T>(existing: T[], additions: T[], max: number): T[] {
  return [...additions, ...existing].slice(0, max)
}

export function isHostMatch(host: string, domain: string): boolean {
  const h = host.toLowerCase()
  const d = domain.toLowerCase()
  return h === d || h.endsWith(`.${d}`)
}

export function assessPageUrl(url: string): string | null {
  try {
    const parsed = new URL(url)
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      return "Clarity can only check public http(s) webpages. Open an article, video, or public post first."
    }
    return null
  } catch {
    return "Clarity could not identify this page. Open a public webpage and try again."
  }
}

export function mapTier(tier: string): Citation["sourceTier"] {
  if (tier === "primary") return "primary"
  if (tier === "fact_check") return "fact_check"
  if (tier === "research_paper") return "research_paper"
  return "secondary_news"
}

/* ───────── Backend readiness ───────── */

export interface Readiness {
  /** ready: verdicts possible. limited: some checks will find little. blocked: no verdict is possible. */
  level: "ready" | "limited" | "blocked"
  message: string
}

/**
 * Say in plain words whether checks can succeed. A backend with no model or a
 * wrong token still answers, so "it responded" is not the same as "it works".
 * Fields an older backend does not send are not held against it.
 */
export function describeReadiness(health: Record<string, unknown> | null): Readiness {
  if (!health || health.status !== "ok") {
    return { level: "blocked", message: "Can't reach the Clarity backend. Check that it is running and that the address in Settings is right." }
  }
  if (health.token_accepted === false) {
    return { level: "blocked", message: "The backend rejected the token. Paste its CLARITY_API_TOKEN value into Settings." }
  }
  if (health.llm_enabled === false) {
    const reason = typeof health.llm_reason === "string" ? ` (${health.llm_reason})` : ""
    return { level: "blocked", message: `The backend has no AI model set up${reason}. Clarity can find sources but can't give a verdict.` }
  }
  if (health.broad_search === false) {
    return { level: "limited", message: "Connected, but the backend has no web search set up. Only a few official sources and news feeds are searched, so many claims will be Unverified." }
  }
  return { level: "ready", message: "Connected and ready." }
}

export async function checkReadiness(url: string, token: string, fetchFn: typeof fetch = fetch): Promise<Readiness> {
  try {
    const headers: Record<string, string> = {}
    if (token) headers.Authorization = `Bearer ${token}`
    const response = await fetchFn(`${normalizeBackendUrl(url)}/api/health`, {
      headers,
      signal: AbortSignal.timeout(5000),
    })
    return describeReadiness(response.ok ? await response.json() : null)
  } catch {
    return describeReadiness(null)
  }
}

/* ───────── Batch claim-check contract (extension → backend) ───────── */

/**
 * Split claims into consecutive chunks of at most `size`. The caller owns
 * the backend's 10-claim cap; this helper only slices. A non-positive or
 * fractional size is coerced to at least 1 so the loop always terminates.
 */
export function chunkClaims(claims: string[], size = 10): string[][] {
  const step = Math.max(1, Math.floor(size))
  const chunks: string[][] = []
  for (let index = 0; index < claims.length; index += step) {
    chunks.push(claims.slice(index, index + step))
  }
  return chunks
}

const TIMED_OUT = "timed out"

export interface BatchCheckResponse {
  results: Array<{
    claim?: string
    normalized_claim?: string
    assessment?: { verdict?: string; confidence?: number; explanation?: string }
    citations?: Array<Record<string, unknown>>
    checked_at?: string
  }>
}

/**
 * Post one chunk of claims to the backend's batch route.
 *
 * Does not enforce the backend's 10-claim cap; callers must chunk with
 * `chunkClaims` first. Returns the batch results in input order, an
 * `{ error }` marker for a non-ok HTTP response or a timeout, or null when the
 * backend could not be reached. A single 120 s budget covers the whole chunk.
 * Aborting `signal` rejects, because a cancelled check has no outcome.
 */
export async function fetchBatchAssessments(
  claims: string[],
  settings: AppSettings,
  fetchFn: typeof fetch = fetch,
  signal?: AbortSignal,
  context?: PageContext,
): Promise<BatchCheckResponse | { error: string } | null> {
  const headers: Record<string, string> = { "Content-Type": "application/json" }
  if (settings.backendToken) headers.Authorization = `Bearer ${settings.backendToken}`
  try {
    const response = await fetchFn(`${normalizeBackendUrl(settings.backendUrl)}/api/check/batch`, {
      method: "POST",
      headers,
      body: JSON.stringify({ claims, context }),
      signal: AbortSignal.any([AbortSignal.timeout(120000), ...(signal ? [signal] : [])]),
    })
    if (!response.ok) return { error: `HTTP ${response.status}` }
    return await response.json() as BatchCheckResponse
  } catch (err) {
    if (signal?.aborted) throw err
    if (err instanceof DOMException && err.name === "TimeoutError") return { error: TIMED_OUT }
    return null
  }
}

export function mapBackendCitations(backendCitations: Array<Record<string, unknown>>): Citation[] {
  return backendCitations
    .filter((c) => c.url && typeof c.url === "string" && c.url.startsWith("http"))
    .map((c) => ({
      title: String(c.title ?? "Untitled"),
      publisher: String(c.publisher ?? c.tier ?? "unknown"),
      url: String(c.url),
      publishedDate: String(c.published_date ?? c.publishedDate ?? ""),
      snippet: String(c.snippet ?? "").slice(0, 800),
      sourceTier: mapTier(String(c.tier ?? "secondary_news")),
      relation: c.relation === "supports" || c.relation === "contradicts" ? c.relation : "context",
    }))
}

export const OFFLINE_EXPLANATION =
  "Offline — the Clarity backend could not be reached. Check your connection or backend URL in Settings."

/** What went wrong and what to do about it, for each way a request can fail. */
export function BACKEND_REJECTED_EXPLANATION(error: string): string {
  if (error === TIMED_OUT) return "This check took too long and was stopped. Try again, or check fewer claims at once."
  if (error === "HTTP 401") return "The backend rejected the token. Paste its CLARITY_API_TOKEN value into Settings."
  if (error === "HTTP 429") return "Too many checks in a short time. Wait a minute, then try again."
  if (error === "HTTP 422") return "This text can't be checked. Select one full sentence of 10 to 500 characters."
  return `The Clarity backend rejected the request (${error}). Check the backend URL/token in Settings.`
}

/**
 * Turn one chunk's batch outcome into a ClaimCheck per claim, in chunk order.
 *
 * A successful outcome is mapped by position; a missing entry degrades to an
 * unverified result for that claim. A rejected or unreachable chunk marks
 * every claim in it unverified with the matching explanation, and never
 * affects any other chunk.
 */
export function applyBatchOutcome(
  chunk: string[],
  outcome: BatchCheckResponse | { error: string } | null,
  now: () => string = () => new Date().toISOString(),
): ClaimCheck[] {
  if (outcome && "results" in outcome) {
    // Match by claim text first so a reordered or dropped result cannot
    // attach a verdict to the wrong claim. Fall back to position only when
    // the positional result is not claimed by text by any claim in the chunk
    // (a backend that echoes normalised rather than original text).
    const byClaim = new Map<string, BatchCheckResponse["results"][number]>()
    for (const raw of outcome.results) {
      if (raw?.claim) byClaim.set(String(raw.claim), raw)
    }
    const chunkClaims = new Set(chunk)
    return chunk.map((claim, index) => {
      const positional = outcome.results[index]
      const raw = byClaim.get(claim)
        ?? (positional && !chunkClaims.has(String(positional.claim)) ? positional : undefined)
      const checkedAs = raw?.normalized_claim?.replace(/\s+/g, " ").trim()
      const completed = checkedAs && checkedAs !== claim.replace(/\s+/g, " ").trim()
      const check = assessmentFromResponse({
        claim: String(raw?.claim ?? claim),
        verdict: String(raw?.assessment?.verdict ?? "unverified"),
        confidence: Number(raw?.assessment?.confidence ?? 0),
        explanation: String(raw?.assessment?.explanation ?? "No validated citations could be retrieved for this claim."),
        citations: mapBackendCitations(raw?.citations ?? []),
        checkedAt: String(raw?.checked_at ?? now()),
      })
      return completed ? { ...check, checkedAs } : check
    })
  }
  const explanation = outcome && "error" in outcome
    ? BACKEND_REJECTED_EXPLANATION(outcome.error)
    : OFFLINE_EXPLANATION
  // Built directly rather than via assessmentFromResponse: that function's
  // citation gate unconditionally overwrites the explanation with a generic
  // "no validated citations" message whenever citations is empty, which
  // would silently discard the offline/rejected explanation below. This
  // result has no citations by construction and its explanation is a known
  // trusted string, not raw content that needs the gate's sanitisation.
  return chunk.map((claim) => ({
    claim,
    checkability: "checkable",
    verdict: "unverified",
    confidence: 0,
    explanation,
    citations: [],
    needsHumanReview: true,
    checkedAt: now(),
    failed: true,
  }))
}
