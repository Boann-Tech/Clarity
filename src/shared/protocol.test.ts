import {
  assessmentFromResponse,
  extractCandidates,
  selectCheckableClaims,
} from "./protocol"

describe("selectCheckableClaims", () => {
  it("keeps concrete factual claims and excludes opinions", () => {
    const claims = selectCheckableClaims([
      "Unemployment fell to 4.1% in April 2026.",
      "This policy is terrible.",
      "The government passed the Clean Air Act in 2025.",
    ])

    expect(claims).toEqual([
      "Unemployment fell to 4.1% in April 2026.",
      "The government passed the Clean Air Act in 2025.",
    ])
  })

  it("deduplicates and limits claims without changing their order", () => {
    expect(
      selectCheckableClaims([
        "Inflation was 3% in 2024.",
        "Inflation was 3% in 2024.",
        "Exports rose by 7% in 2025.",
      ], 1),
    ).toEqual(["Inflation was 3% in 2024."])
  })
})

describe("extractCandidates", () => {
  it("extracts sentence candidates from a page payload", () => {
    expect(
      extractCandidates({
        title: "Economic update",
        text: "Inflation fell to 2.3% in May 2026. This is a welcome change.",
        url: "https://news.example/article",
        kind: "article",
      }),
    ).toEqual(["Inflation fell to 2.3% in May 2026."])
  })
})

describe("assessmentFromResponse", () => {
  const validCitation = {
    title: "Consumer Price Index",
    publisher: "National Statistics Office",
    url: "https://statistics.example/cpi",
    publishedDate: "2026-06-18",
    snippet: "The annual consumer price inflation rate was 2.3% in May 2026.",
    sourceTier: "primary" as const,
  }

  it("downgrades a verdict without a fetched citation to Unverified", () => {
    const assessment = assessmentFromResponse({
      claim: "Inflation was 2.3% in May 2026.",
      verdict: "supported",
      confidence: 0.95,
      explanation: "The data confirms it.",
      citations: [],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
    expect(assessment.confidence).toBe(0)
    expect(assessment.explanation).toContain("No validated citations")
  })

  it("keeps an evidence-backed verdict and clamps confidence", () => {
    const assessment = assessmentFromResponse({
      claim: "Inflation was 2.3% in May 2026.",
      verdict: "supported",
      confidence: 1.5,
      explanation: "The data confirms it.",
      citations: [validCitation],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("supported")
    expect(assessment.confidence).toBe(1)
    expect(assessment.citations).toHaveLength(1)
  })

  it("requires two valid citations for a misleading verdict", () => {
    const assessment = assessmentFromResponse({
      claim: "Inflation was 2.3% in May 2026.",
      verdict: "misleading",
      confidence: 0.8,
      explanation: "The timeframe changes the result.",
      citations: [validCitation],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
  })

  it("keeps a backend unverified verdict even when citations exist", () => {
    const assessment = assessmentFromResponse({
      claim: "Inflation was 2.3% in May 2026.",
      verdict: "unverified",
      confidence: 0.9,
      explanation: "Evidence was inconclusive.",
      citations: [validCitation],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
    expect(assessment.confidence).toBe(0)
  })

  it("preserves the backend's own explanation for a legitimate unverified verdict with citations", () => {
    // Regression: a legitimate backend "unverified" (e.g. only secondary-news
    // sources, no primary/fact-check source) was previously mistaken for an
    // unrecognised/garbage verdict string once citations were present,
    // discarding the backend's real explanation for a generic placeholder.
    const assessment = assessmentFromResponse({
      claim: "The Pitt is up for 25 Emmys.",
      verdict: "unverified",
      confidence: 0.2,
      explanation: "Found 1 source(s) from secondary news, but no primary or fact-check sources. More authoritative evidence is needed.",
      citations: [validCitation],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
    expect(assessment.explanation).toBe(
      "Found 1 source(s) from secondary news, but no primary or fact-check sources. More authoritative evidence is needed.",
    )
    expect(assessment.explanation).not.toContain("not recognised")
  })

  it("preserves the backend's explanation for an unverified verdict with no citations", () => {
    // Regression: the empty-citation gate is a safety net for a supported or
    // contradicted verdict that arrives without evidence. A backend that has
    // already said "unverified" and explained why must not have that reason
    // replaced with the generic placeholder.
    const assessment = assessmentFromResponse({
      claim: "The Pitt is up for 25 Emmys.",
      verdict: "unverified",
      confidence: 0,
      explanation: "No sources could be retrieved; the search providers returned nothing for this claim.",
      citations: [],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
    expect(assessment.confidence).toBe(0)
    expect(assessment.explanation).toBe(
      "No sources could be retrieved; the search providers returned nothing for this claim.",
    )
  })

  it("falls back to a generic explanation only for a truly unrecognised verdict string", () => {
    const assessment = assessmentFromResponse({
      claim: "Inflation was 2.3% in May 2026.",
      verdict: "true" as unknown as "supported",
      confidence: 0.9,
      explanation: "Some model hallucinated this verdict string.",
      citations: [validCitation],
      checkedAt: "2026-06-20T10:00:00Z",
    })

    expect(assessment.verdict).toBe("unverified")
    expect(assessment.explanation).toBe("Verdict type is not recognised without evidence backing.")
  })
})
