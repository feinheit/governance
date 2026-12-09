// Meetings: htmx (imported after this file in main.js) replaces only the
// meeting's region, see meetings/meeting_detail.html. Boosting applies to
// its forms and to links marked data-in-meeting (opening a form in the
// panel, cancelling it); other links navigate as usual.
document.addEventListener("htmx:before:init", (event) => {
  const element = event.target
  if (element.matches?.("a:not([data-in-meeting]):not([hx-get])")) {
    event.preventDefault()
  }
})

// Those running the meeting open links leading out of it (mentions,
// elections, invited roles) in a new tab: the meeting stays (decided
// 2026-12-02)
document.addEventListener("click", (event) => {
  const link = event.target.closest?.("#meeting[data-runs] a[href]")
  if (
    !link ||
    link.matches("[data-in-meeting], [data-modal], [hx-get], [target]") ||
    // The meeting itself (its steps, anchors)
    new URL(link.href).pathname === window.location.pathname
  ) {
    return
  }
  link.target = "_blank"
  link.rel = "noopener"
})

// The meeting's region is merged with the server's every few seconds,
// except while somebody types, has a form in the panel, a changed form
// marked data-keep (changes.js: the elections', a person chosen and the
// focus elsewhere) or a collapsible section open (merging would close it). Paused for more than one check,
// a notice says so (#meeting-paused, not while typing a moment).
let busyChecks = 0
window.meetingIsIdle = () => {
  if (document.hidden) return false
  const form = document.activeElement?.closest("#meeting form")
  const busy = Boolean(
    document.querySelector(
      "#meeting details[open], #amend > *, #meeting form[data-keep][data-changed], .sortable-chosen",
    ) || form,
  )
  busyChecks = busy ? busyChecks + 1 : 0
  // Not while writing what saves itself (the secretary's outcome, notes)
  // or amending the proposal in the panel: the secretary knows, saving
  // reloads the meeting
  const notice = document.getElementById("meeting-paused")
  if (notice) {
    notice.hidden =
      busyChecks < 2 ||
      Boolean(form?.matches("[data-autosave]")) ||
      Boolean(document.querySelector("#amend > *"))
  }
  return !busy
}

// Forms with data-autosave (the outcome, the notes) save themselves a
// moment after typing and when leaving a field; the server only saves
// (X-Autosave), the others see it with their next update
const autosaveTimers = new WeakMap()

async function autosave(form) {
  clearTimeout(autosaveTimers.get(form))
  autosaveTimers.delete(form)
  let saved = false
  try {
    const response = await fetch(form.action, {
      method: "POST",
      body: new FormData(form),
      headers: { "X-Autosave": "true" },
    })
    // Saved is 204: not the login page a redirect led to (signed out)
    saved = response.status === 204
  } catch {
    // Offline
  }
  form.classList.toggle("wb-autosave-failed", !saved)
}

// An action in the meeting failing (the meeting ended or the proposal
// changed meanwhile: 403, 404) reloads the meeting with a message above
// its region, which its updates keep (decided 2026-12-02); signed out
// meanwhile, the login page instead of an empty region
const CHANGED = "meeting-changed"

function reloadMeeting() {
  const meeting = document.getElementById("meeting")
  sessionStorage.setItem(CHANGED, "1")
  window.location.assign(meeting.dataset.url)
}

function showChanged() {
  const meeting = document.getElementById("meeting")
  if (!meeting || !sessionStorage.getItem(CHANGED)) return
  sessionStorage.removeItem(CHANGED)
  const alert = document.createElement("div")
  alert.className = "alert alert-warning"
  alert.setAttribute("role", "alert")
  alert.textContent = meeting.dataset.changed
  meeting.before(alert)
}

document.addEventListener("htmx:after:request", (event) => {
  const { ctx } = event.detail
  const meeting = document.getElementById("meeting")
  if (
    !meeting ||
    !(ctx.target === meeting || meeting.contains(ctx.sourceElement))
  ) {
    return
  }
  if (ctx.response.raw.url.includes("/accounts/login/")) {
    event.preventDefault()
    window.location.reload()
  } else if (
    ctx.response.status >= 500 &&
    ctx.sourceElement?.id === "meeting-updates"
  ) {
    // An update failing (a deploy, a deadlock between two dry runs): the
    // next one comes, the page stays as it is
    event.preventDefault()
  } else if (ctx.response.status >= 400) {
    event.preventDefault()
    reloadMeeting()
  }
})
// The modal's forms (modal.js)
document.addEventListener("meeting:changed", reloadMeeting)
showChanged()

document.addEventListener("input", (event) => {
  const form = event.target.closest?.("form[data-autosave]")
  if (!form) return
  clearTimeout(autosaveTimers.get(form))
  autosaveTimers.set(
    form,
    setTimeout(() => autosave(form), 1000),
  )
})

document.addEventListener("focusout", (event) => {
  const form = event.target.closest?.("form[data-autosave]")
  if (form && autosaveTimers.has(form)) autosave(form)
})

// The running meeting's column (.wb-flow: results, the item being
// processed, notes) scrolls to the item when another one is processed, for
// the secretary and those following, and when its agenda row is clicked
let shownItem

function scrollToCurrent(force = false) {
  const flow = document.querySelector(".wb-flow")
  const current = flow?.querySelector("#current")
  if (!current) {
    shownItem = undefined
    return
  }
  if (!force && current.dataset.item === shownItem) return
  shownItem = current.dataset.item
  if (flow.scrollHeight > flow.clientHeight) {
    flow.scrollTo({
      top: current.offsetTop,
      behavior: force ? "smooth" : "instant",
    })
  } else if (force) {
    current.scrollIntoView({ behavior: "smooth", block: "start" })
  }
}

// On wide screens the running meeting's columns (.wb-fit) fill the window
// below their top down to its lower edge and scroll on their own (they
// have padding of their own): the page doesn't scroll. Their tops are CSS
// variables on <html>, which the meeting's updates don't replace. The
// circle browser (data-fit="circles") and the members of a circle
// (data-fit="matrix") fit their height the same way.
function fitFlow() {
  for (const column of document.querySelectorAll("[data-fit]")) {
    const top = column.getBoundingClientRect().top + window.scrollY
    document.documentElement.style.setProperty(
      `--wb-fit-${column.dataset.fit}`,
      `${Math.min(top, window.innerHeight - 240)}px`,
    )
  }
}

// The updates keep the columns' scroll positions (scrolling to the item
// when another one is processed)
let scrollTops = {}
document.addEventListener("htmx:before:swap", () => {
  scrollTops = Object.fromEntries(
    [...document.querySelectorAll(".wb-fit")].map((column) => [
      column.dataset.fit,
      column.scrollTop,
    ]),
  )
})

fitFlow()
scrollToCurrent()
window.addEventListener("resize", fitFlow)
document.addEventListener("htmx:after:settle", () => {
  fitFlow()
  for (const column of document.querySelectorAll(".wb-fit")) {
    const top = scrollTops[column.dataset.fit]
    if (top !== undefined && column.scrollTop !== top) {
      column.scrollTo({ top, behavior: "instant" })
    }
  }
  scrollToCurrent()
})
document.addEventListener("click", (event) => {
  if (
    event.target.closest("#agenda li.wb-current") &&
    !event.target.closest("a, button, input, [data-sortable-handle]")
  ) {
    scrollToCurrent(true)
  }
})

// The end of a meeting celebrated (meetings/_celebration.html): confetti
// unless people prefer less motion, gone after a moment (from Workbench)
function celebrate() {
  const el = document.querySelector(".wb-celebration:not([data-done])")
  if (!el) return
  el.dataset.done = ""
  if (!window.matchMedia("(prefers-reduced-motion: reduce)").matches) {
    const colors = ["#4257c8", "#1a58a6", "#0f6e4b", "#e0a526", "#4a3ab5"]
    for (let i = 0; i < 40; ++i) {
      const piece = document.createElement("span")
      const angle = Math.random() * 2 * Math.PI
      const distance = 6 + Math.random() * 14
      piece.className = "wb-confetti"
      piece.style.setProperty("--x", `${Math.cos(angle) * distance}rem`)
      piece.style.setProperty("--y", `${Math.sin(angle) * distance}rem`)
      piece.style.setProperty("--r", `${Math.random() * 720 - 360}deg`)
      piece.style.background = colors[i % colors.length]
      el.appendChild(piece)
    }
  }
  setTimeout(() => el.remove(), 3000)
}

celebrate()
document.addEventListener("htmx:after:settle", celebrate)

// Ended (by somebody else, the hourly task): no more updates
document.addEventListener("htmx:after:settle", () => {
  if (document.querySelector("#meeting:not([data-running])")) {
    document.getElementById("meeting-updates")?.remove()
    document.getElementById("meeting-paused")?.remove()
  }
})
