import { describe, expect, it } from "vitest"
import {
  DEFAULT_SETTINGS,
  applyBatchOutcome,
  assessPageUrl,
  chunkClaims,
  describeReadiness,
  fetchBatchAssessments,
  isHostMatch,
  mapBackendCitations,
  mergeHistory,
  normalizeBackendUrl,
  resolveSettings,
} from "./protocol"

describe("resolveSettings", () => {
  it("reads the unified settings key and clamps maxClaims", () => {
    const settings = resolveSettings({ backendUrl: "https://api.example.com/", backendToken: "t", maxClaims: 999 })
    expect(settings.backendUrl).toBe("https://api.example.com")
    expect(settings.backendToken).toBe("t")
    expect(settings.maxClaims).toBe(20)
    expect(resolveSettings(undefined)).toEqual(DEFAULT_SETTINGS)
  })
})

describe("normalizeBackendUrl", () => {
  it("adds a scheme and strips trailing slashes", () => {
    expect(normalizeBackendUrl("localhost:9000/")).toBe("http://localhost:9000")
    expect(normalizeBackendUrl("")).toBe(DEFAULT_SETTINGS.backendUrl)
  })
})

describe("mergeHistory", () => {
  it("prepends additions and caps the list", () => {
    expect(mergeHistory([{ id: 1 }], [{ id: 2 }, { id: 3 }], 2)).toEqual([{ id: 2 }, { id: 3 }])
  })
})

describe("isHostMatch", () => {
  it("matches exact hosts and subdomains only", () => {
    expect(isHostMatch("x.com", "x.com")).toBe(true)
    expect(isHostMatch("mobile.x.com", "x.com")).toBe(true)
    expect(isHostMatch("netflix.com", "x.com")).toBe(false)
    expect(isHostMatch("x.com.evil.example", "x.com")).toBe(false)
  })
})

describe("assessPageUrl", () => {
  it("rejects browser and extension pages", () => {
    expect(assessPageUrl("chrome://extensions")).toContain("public http(s) webpages")
    expect(assessPageUrl("https://www.bbc.com/news/example")).toBeNull()
  })
})

describe("fetchBatchAssessments", () => {
  it("posts claims to the batch route with auth and returns results", async () => {
    const calls: Array<{ url: string; init: RequestInit }> = []
    const fakeFetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      calls.push({ url: String(input), init: init ?? {} })
      return new Response(JSON.stringify({ results: [{ claim: "A" }] }), { status: 200 })
    }) as typeof fetch

    const outcome = await fetchBatchAssessments(
      ["Inflation fell to 2 percent in 2024."],
      { ...DEFAULT_SETTINGS, backendUrl: "http://localhost:8080", backendToken: "tok" },
      fakeFetch,
    )

    expect(calls).toHaveLength(1)
    expect(calls[0].url).toBe("http://localhost:8080/api/check/batch")
    expect(JSON.parse(String(calls[0].init.body))).toEqual({ claims: ["Inflation fell to 2 percent in 2024."] })
    expect((calls[0].init.headers as Record<string, string>).Authorization).toBe("Bearer tok")
    expect(outcome).toEqual({ results: [{ claim: "A" }] })
  })

  it("maps non-ok responses to an error marker", async () => {
    const fakeFetch = (async () => new Response("nope", { status: 500 })) as typeof fetch
    expect(await fetchBatchAssessments(["A claim long enough."], DEFAULT_SETTINGS, fakeFetch)).toEqual({ error: "HTTP 500" })
  })

  it("maps network failures to null", async () => {
    const fakeFetch = (async () => { throw new Error("down") }) as typeof fetch
    expect(await fetchBatchAssessments(["A claim long enough."], DEFAULT_SETTINGS, fakeFetch)).toBeNull()
  })
})

describe("chunkClaims", () => {
  it("splits claims into batches of at most ten", () => {
    expect(chunkClaims(Array.from({ length: 25 }, (_, i) => `claim ${i}`))).toHaveLength(3)
    expect(chunkClaims(Array.from({ length: 25 }, (_, i) => `claim ${i}`)).map((c) => c.length)).toEqual([10, 10, 5])
    expect(chunkClaims([], 10)).toEqual([])
  })

  it("never loops forever on a non-positive or fractional size", () => {
    expect(chunkClaims(["a", "b", "c"], 0)).toEqual([["a"], ["b"], ["c"]])
    expect(chunkClaims(["a", "b", "c"], -5)).toEqual([["a"], ["b"], ["c"]])
    expect(chunkClaims(["a", "b", "c"], 2.9)).toEqual([["a", "b"], ["c"]])
  })
})

describe("applyBatchOutcome", () => {
  const now = () => "2026-09-16T00:00:00.000Z"
  const chunk = ["Inflation fell to 2 percent in 2024.", "Unemployment rose to 9 percent in 2024."]
  const citation = { title: "CPI", publisher: "BLS", url: "https://www.bls.gov/cpi/", tier: "primary", published_date: "2024-12-31", snippet: "CPI-U rose 2.9%." }

  it("maps successful results by position and keeps backend verdicts", () => {
    const results = applyBatchOutcome(chunk, {
      results: [
        { claim: chunk[0], assessment: { verdict: "contradicted", confidence: 0.9, explanation: "CPI rose." }, citations: [citation], checked_at: "2026-01-01T00:00:00Z" },
        // A citation is present so the verdict gate keeps the backend's own
        // explanation instead of the generic "no validated citations" text.
        { claim: chunk[1], assessment: { verdict: "unverified", confidence: 0, explanation: "Only secondary sources." }, citations: [citation] },
      ],
    }, now)
    expect(results).toHaveLength(2)
    expect(results[0].verdict).toBe("contradicted")
    expect(results[0].citations[0].sourceTier).toBe("primary")
    expect(results[0].checkedAt).toBe("2026-01-01T00:00:00Z")
    expect(results[1].verdict).toBe("unverified")
    expect(results[1].explanation).toBe("Only secondary sources.")
    expect(results[1].checkedAt).toBe("2026-09-16T00:00:00.000Z")
  })

  it("matches results to claims by claim text when the backend returns them out of order", () => {
    // Positional trust: if the backend ever reorders or drops a result, the
    // verdicts must not attach to the wrong claims.
    const results = applyBatchOutcome(chunk, {
      results: [
        { claim: chunk[1], assessment: { verdict: "supported", confidence: 0.8, explanation: "Unemployment did rise." }, citations: [citation] },
        { claim: chunk[0], assessment: { verdict: "contradicted", confidence: 0.9, explanation: "CPI rose." }, citations: [citation] },
      ],
    }, now)
    expect(results.map((r) => r.claim)).toEqual(chunk)
    expect(results[0].verdict).toBe("contradicted")
    expect(results[0].explanation).toBe("CPI rose.")
    expect(results[1].verdict).toBe("supported")
    expect(results[1].explanation).toBe("Unemployment did rise.")
  })

  it("marks a claim unverified when the backend dropped its result rather than borrowing a neighbour's", () => {
    const results = applyBatchOutcome(chunk, {
      results: [
        { claim: chunk[1], assessment: { verdict: "supported", confidence: 0.8, explanation: "Unemployment did rise." }, citations: [citation] },
      ],
    }, now)
    expect(results[0].claim).toBe(chunk[0])
    expect(results[0].verdict).toBe("unverified")
    expect(results[1].claim).toBe(chunk[1])
    expect(results[1].verdict).toBe("supported")
  })

  it("falls back to the claim text and unverified when a result is missing", () => {
    const results = applyBatchOutcome(chunk, { results: [] }, now)
    expect(results.map((r) => r.claim)).toEqual(chunk)
    expect(results.every((r) => r.verdict === "unverified")).toBe(true)
  })

  it("marks every claim in a rejected chunk with the backend error", () => {
    const results = applyBatchOutcome(chunk, { error: "HTTP 429" }, now)
    expect(results).toHaveLength(2)
    for (const result of results) {
      expect(result.verdict).toBe("unverified")
      expect(result.explanation).toBe("Too many checks in a short time. Wait a minute, then try again.")
      expect(result.failed).toBe(true)
      expect(result.needsHumanReview).toBe(true)
    }
  })

  it("marks every claim in an unreachable chunk as offline", () => {
    const results = applyBatchOutcome(chunk, null, now)
    expect(results[0].explanation).toBe("Offline — the Clarity backend could not be reached. Check your connection or backend URL in Settings.")
    expect(results[1].explanation).toBe(results[0].explanation)
  })

  it("isolates a failed chunk from a successful sibling chunk", () => {
    const good = applyBatchOutcome([chunk[0]], {
      results: [{ claim: chunk[0], assessment: { verdict: "supported", confidence: 0.8, explanation: "ok" }, citations: [citation] }],
    }, now)
    const bad = applyBatchOutcome([chunk[1]], { error: "HTTP 500" }, now)
    expect(good[0].verdict).toBe("supported")
    expect(bad[0].verdict).toBe("unverified")
    expect(bad[0].explanation).toContain("HTTP 500")
  })
})

describe("mapBackendCitations", () => {
  it("drops citations without an http url and maps tiers", () => {
    const mapped = mapBackendCitations([
      { title: "A", url: "https://a.example", tier: "fact_check" },
      { title: "B", url: "javascript:alert(1)", tier: "primary" },
      { title: "C", tier: "primary" },
      { title: "D", url: "https://d.example", tier: "blog" },
    ])
    expect(mapped.map((c) => c.title)).toEqual(["A", "D"])
    expect(mapped[0].sourceTier).toBe("fact_check")
    expect(mapped[1].sourceTier).toBe("secondary_news")
  })
})

describe("mapBackendCitations relation", () => {
  it("carries which way a source points and distrusts unknown values", () => {
    const [a, b, c] = mapBackendCitations([
      { url: "https://a.example", relation: "contradicts" },
      { url: "https://b.example", relation: "proves" },
      { url: "https://c.example" },
    ])
    expect([a.relation, b.relation, c.relation]).toEqual(["contradicts", "context", "context"])
  })
})

describe("describeReadiness", () => {
  const healthy = { status: "ok", llm_enabled: true, broad_search: true, token_accepted: true }

  it("is ready only when verdicts are possible", () => {
    expect(describeReadiness(healthy).level).toBe("ready")
    expect(describeReadiness({ ...healthy, broad_search: false }).level).toBe("limited")
    expect(describeReadiness({ ...healthy, llm_enabled: false }).level).toBe("blocked")
    expect(describeReadiness({ ...healthy, token_accepted: false }).level).toBe("blocked")
    expect(describeReadiness(null).level).toBe("blocked")
  })

  it("passes on why the model is off", () => {
    const { message } = describeReadiness({ ...healthy, llm_enabled: false, llm_reason: "CLARITY_LLM_MODEL is required" })
    expect(message).toContain("CLARITY_LLM_MODEL is required")
  })

  it("does not warn about fields an older backend never sent", () => {
    expect(describeReadiness({ status: "ok", llm_enabled: true }).level).toBe("ready")
  })
})
