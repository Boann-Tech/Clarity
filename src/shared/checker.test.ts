import { describe, expect, it } from "vitest"
import { checkClaims, type ResultCache } from "./checker"
import { DEFAULT_SETTINGS, type ClaimCheck } from "./protocol"

function memoryCache(): ResultCache & { saved: Map<string, ClaimCheck> } {
  const saved = new Map<string, ClaimCheck>()
  return { saved, get: async (claim) => saved.get(claim), set: async (claim, result) => void saved.set(claim, result) }
}

const supported = (claim: string) => Response.json({
  results: [{
    claim,
    assessment: { verdict: "supported", confidence: 0.9, explanation: "ok" },
    citations: [{ title: "CSO", url: "https://www.cso.ie/x", tier: "primary", relation: "supports", snippet: "1.7%" }],
  }],
})

function backend(respond: (claim: string) => Response | Promise<Response>) {
  const asked: string[] = []
  const fetchFn = (async (_url: RequestInfo | URL, init?: RequestInit) => {
    const [claim] = JSON.parse(String(init?.body)).claims
    asked.push(claim)
    return respond(claim)
  }) as typeof fetch
  return { asked, fetchFn }
}

async function run(claims: string[], fetchFn: typeof fetch, cache = memoryCache(), signal?: AbortSignal) {
  const order: number[] = []
  const results: ClaimCheck[] = []
  await checkClaims(claims, {
    settings: DEFAULT_SETTINGS, cache, fetchFn, signal,
    onResult: (index, result) => { order.push(index); results[index] = result },
  })
  return { order, results, cache }
}

describe("checkClaims", () => {
  it("reports each claim as soon as it is ready", async () => {
    const { fetchFn } = backend(async (claim) => {
      if (claim === "slow") await new Promise((r) => setTimeout(r, 40))
      return supported(claim)
    })
    const { order, results } = await run(["slow", "b", "c", "d"], fetchFn)
    expect(order.at(-1)).toBe(0)
    expect(results.map((r) => r.claim)).toEqual(["slow", "b", "c", "d"])
  })

  it("loses only the claim that failed", async () => {
    const { fetchFn } = backend((claim) => claim === "bad" ? new Response("", { status: 500 }) : supported(claim))
    const { results } = await run(["a", "bad", "c"], fetchFn)
    expect(results.map((r) => r.failed ?? false)).toEqual([false, true, false])
    expect(results[2].verdict).toBe("supported")
  })

  it("stops asking once the backend is unreachable", async () => {
    const { asked, fetchFn } = backend(() => { throw new TypeError("Failed to fetch") })
    const { results } = await run(Array.from({ length: 12 }, (_, i) => `claim ${i}`), fetchFn)
    expect(asked.length).toBeLessThanOrEqual(3)
    expect(results).toHaveLength(12)
    expect(results.every((r) => r.failed)).toBe(true)
  })

  it("remembers findings, but not failures or empty searches", async () => {
    const { asked, fetchFn } = backend((claim) =>
      claim === "found" ? supported(claim)
        : claim === "empty" ? Response.json({ results: [{ claim, assessment: { verdict: "unverified" }, citations: [] }] })
          : new Response("", { status: 503 }))
    const { cache } = await run(["found", "empty", "down"], fetchFn)
    expect([...cache.saved.keys()]).toEqual(["found"])
    await run(["found", "empty", "down"], fetchFn, cache)
    expect(asked.filter((claim) => claim === "found")).toHaveLength(1)
    expect(asked.filter((claim) => claim === "empty")).toHaveLength(2)
  })

  it("starts nothing new after being stopped", async () => {
    const controller = new AbortController()
    const { asked, fetchFn } = backend((claim) => { controller.abort(); return supported(claim) })
    await expect(run(["a", "b", "c", "d", "e", "f"], fetchFn, memoryCache(), controller.signal)).rejects.toThrow()
    expect(asked.length).toBeLessThanOrEqual(3)
  })

  it("sends the page's title, site and date, and remembers results per page", async () => {
    const bodies: unknown[] = []
    const fetchFn = (async (_url: RequestInfo | URL, init?: RequestInit) => {
      bodies.push(JSON.parse(String(init?.body)))
      return supported("Prices fell in August.")
    }) as typeof fetch
    const cache = memoryCache()
    const check = (publishedDate?: string) => checkClaims(["Prices fell in August."], {
      settings: DEFAULT_SETTINGS, cache, fetchFn, onResult: () => undefined,
      page: { title: "CPI", url: "https://www.rte.ie/news/1?user=me", publishedDate },
    })
    await check("2024-09-12")
    await check("2024-09-12")
    await check()
    expect(bodies).toEqual([
      { claims: ["Prices fell in August."], context: { title: "CPI", site: "www.rte.ie", published_date: "2024-09-12" } },
      { claims: ["Prices fell in August."], context: { title: "CPI", site: "www.rte.ie" } },
    ])
  })
})
