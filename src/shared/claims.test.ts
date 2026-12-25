import { describe, expect, it } from "vitest"
import { extractCandidates, selectCheckableClaims, splitSentences } from "./claims"
import type { PagePayload } from "./protocol"

const page = (text: string, kind: PagePayload["kind"] = "article"): PagePayload =>
  ({ title: "t", url: "https://news.example/article", kind, text })
const claimsOn = (text: string, limit = 10, kind?: PagePayload["kind"]) =>
  selectCheckableClaims(extractCandidates(page(text, kind)), limit)

describe("splitSentences", () => {
  it("keeps figures, initials and abbreviations whole", () => {
    expect(splitSentences("The U.S. rate was 2.5%. It was the lowest since Feb. 2021, Dr. Lee said. Prices rose.")).toEqual([
      "The U.S. rate was 2.5%.",
      "It was the lowest since Feb. 2021, Dr. Lee said.",
      "Prices rose.",
    ])
  })

  it("never joins a heading to the paragraph below it", () => {
    expect(splitSentences("Prices ease\nInflation fell to 2%.")).toEqual(["Prices ease", "Inflation fell to 2%."])
  })
})

describe("finding claims on a page", () => {
  it("skips headlines, bylines, furniture, scene-setting, opinion and questions", () => {
    // Regression: the first sentences were sent whatever they were, so the
    // headline, byline and cookie notice were fact-checked as one claim.
    expect(claimsOn(`Shoppers get relief as inflation eases
By Jane Murphy, Economics Correspondent in Dublin
Published 14 December 2026 at 09:00.
Please enable cookies to see this video content.
It was a grey morning on O'Connell Street when shoppers began to arrive.
Annual inflation in Ireland fell to 1.7% in August 2024, the CSO said.
This is a welcome change for families everywhere.
We think the government should act by 2027.
Why did prices rise by 9% in 2022?
The U.S. rate was 2.5% in August.`)).toEqual([
      "Annual inflation in Ireland fell to 1.7% in August 2024, the CSO said.",
      "The U.S. rate was 2.5% in August.",
    ])
  })

  it("keeps the most checkable claims when there are more than the limit", () => {
    const vague = Array.from({ length: 12 }, (_, i) => `Officials visited the town of Dundalk on day ${i} of the tour.`).join("\n")
    const text = `${vague}\nUnemployment fell to 4.1% in April 2026.\nThe government passed the Clean Air Act in 2025.`
    expect(claimsOn(text, 2)).toEqual([
      "Unemployment fell to 4.1% in April 2026.",
      "The government passed the Clean Air Act in 2025.",
    ])
  })

  it("finds claims that contain no figures", () => {
    const claims = ["The MMR vaccine causes autism in young children.", "The Great Wall of China is the only structure visible from the Moon."]
    expect(claimsOn(claims.join(" "))).toEqual(claims)
  })

  it("removes repeats and keeps page order", () => {
    const [a, b] = ["Exports rose by 7% in 2025.", "Inflation was 3% in 2024."]
    expect(selectCheckableClaims([b, a, b])).toEqual([b, a])
  })

  it("splits at reference markers and leaves them out", () => {
    // Regression: Wikipedia's "period.[145][146] By 2007" hid the sentence end.
    const text = "Growth became known as the Celtic Tiger.[145][146] By 2007 household debt [12] had reached 190% of income.[147]"
    expect(splitSentences(text)).toEqual([
      "Growth became known as the Celtic Tiger.",
      "By 2007 household debt had reached 190% of income.",
    ])
  })

  it("accepts posts written without full stops", () => {
    const post = "Unemployment in Ireland has doubled to 12% since 2023"
    expect(claimsOn(post, 10, "social")).toEqual([post])
    expect(claimsOn(post, 10, "article")).toEqual([])
  })

  it("returns nothing for a page with nothing to check", () => {
    expect(claimsOn("Welcome to my garden. The roses look lovely today. I hope you enjoy your visit here.")).toEqual([])
  })
})
