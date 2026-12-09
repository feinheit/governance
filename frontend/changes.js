// Changes in a modal's form or in the meeting's panel aren't lost without
// asking (decided 2026-12-02): leaving the page (links, the shortcuts,
// reloading) asks the browser's question, other actions in the meeting
// (a step, "Done", "Adopt") ask first. Saving the form doesn't ask.
// Forms in the meeting marked data-keep (the elections') too: the
// meeting's updates wait for them (meeting.js).
const CHANGED =
  "#modal form[data-changed], #amend form[data-changed], form[data-keep][data-changed]"

document.addEventListener("input", (event) => {
  const form = event.target.closest?.(
    "#modal form, #amend form, form[data-keep]",
  )
  if (form) form.dataset.changed = ""
})

// Submitted (also when the server answers with another page): not a change
// to keep anymore; the browser's validation stops invalid ones before
document.addEventListener(
  "submit",
  (event) => {
    delete event.target.dataset.changed
  },
  true,
)

// Refused by the server, the form comes back with its errors and what was
// typed: still changes to keep
document.addEventListener("htmx:after:settle", () => {
  for (const form of document.querySelectorAll(
    "#modal form, #amend form, form[data-keep]",
  )) {
    if (form.querySelector(".is-invalid, .invalid-feedback, .alert-danger")) {
      form.dataset.changed = ""
    }
  }
})

window.addEventListener("beforeunload", (event) => {
  if (document.querySelector(CHANGED)) event.preventDefault()
})

// Other actions in the meeting replace it, also a modal's form confirmed
// there (its answer reloads the meeting): changes in the panel or in a
// form marked data-keep ask first
document.addEventListener("htmx:before:request", (event) => {
  const { ctx } = event.detail
  const source = ctx.sourceElement
  const meeting = document.getElementById("meeting")
  const changed = document.querySelector(
    "#amend form[data-changed], form[data-keep][data-changed]",
  )
  if (!meeting || !changed || changed.contains(source)) return
  const fromModal = source?.closest?.("#modal") && ctx.request?.method !== "GET"
  if (!meeting.contains(source) && !fromModal) return
  // The panel's own actions (its links, saving) don't drop its changes
  if (source.closest?.("#amend") && changed.closest("#amend")) return
  if (!window.confirm(meeting.dataset.discard)) event.preventDefault()
})

// Closed (Escape twice, "Cancel"): the changes are given up
document.addEventListener(
  "close",
  (event) => {
    for (const form of event.target.querySelectorAll?.("form") ?? []) {
      delete form.dataset.changed
    }
  },
  true,
)
