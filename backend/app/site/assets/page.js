// Shows Clarity's saved answers in the docked panel, and says so when this page is served by a running backend.
const $ = id => document.getElementById(id)
const panel = $("panel")
const views = [...panel.querySelectorAll("[data-view]")]
const buttons = [...document.querySelectorAll("#claims button")]
const narrow = matchMedia("(max-width: 60rem)")
const BADGES = { start: "Ready", checking: "Checking…" }
let picked = "moon"

function show(name) {
  for (const view of views) {
    const on = view.dataset.view === name
    if (on && view.hidden && view.matches(".card")) {
      view.classList.remove("arrive")
      void view.offsetWidth
      view.classList.add("arrive")
    }
    view.hidden = !on
  }
  $("badge").textContent = BADGES[name] ?? "5 claims checked"
  $("panelInner").scrollTop = 0
}

function pick(button) {
  picked = button.dataset.show
  for (const other of buttons) other.setAttribute("aria-pressed", String(other === button))
  dock()
  show(picked)
}

// On a narrow screen there is no room for a side panel, so the answer sits under its sentence.
function dock() {
  const button = buttons.find(b => b.dataset.show === picked)
  const home = narrow.matches ? button.parentElement : document.querySelector(".reader")
  if (panel.parentElement !== home) home.append(panel)
}

for (const button of buttons) button.addEventListener("click", () => pick(button))
narrow.addEventListener("change", () => { dock(); show(picked) })
dock()
show(picked)

// Beside the "how it works" steps, the panel shows the stage being described.
const stages = new IntersectionObserver(entries => {
  if (narrow.matches) return
  for (const { isIntersecting, target } of entries) if (isIntersecting) show(target.dataset.panel ?? picked)
}, { rootMargin: "-45% 0px -45% 0px" })
for (const stage of [$("claims"), ...document.querySelectorAll(".step")]) stages.observe(stage)

// The clipboard needs HTTPS or localhost.
if (navigator.clipboard) for (const pre of document.querySelectorAll(".setup pre")) {
  const box = document.createElement("div"), copy = document.createElement("button")
  box.className = "copyable"
  copy.className = "copy"
  copy.type = "button"
  copy.textContent = "Copy"
  copy.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(pre.textContent); copy.textContent = "Copied" }
    catch { copy.textContent = "Not copied" }
    setTimeout(() => { copy.textContent = "Copy" }, 1800)
  })
  pre.replaceWith(box)
  box.append(pre, copy)
}

// Served by a backend, the page can say how to connect to it. Published anywhere else, this finds nothing.
fetch("api/health").then(r => r.ok ? r.json() : null).then(health => {
  if (health?.status !== "ok" || !("llm_enabled" in health)) return
  const missing = !health.llm_enabled ? "an AI model" : !health.broad_search ? "a web search" : null
  $("runningText").textContent = missing
    ? `This Clarity backend is running, but needs ${missing} to check most claims.`
    : "This Clarity backend is up and running."
  $("running").classList.toggle("incomplete", Boolean(missing))
  $("running").hidden = false
  $("address").textContent = location.origin
}).catch(() => {})
