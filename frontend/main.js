// Everything in one bundle (rspack.config.js, {% rspack_assets "main" %} in
// base.html): Bootstrap's parts, the styles and the scripts of all pages,
// except the circle browser (Preact and d3), loaded only on its page
import "./styles/bootstrap.scss"
import "./styles/main.css"
import "./styles/icons.css"

import "./theme.js"
import "./mentions.js"
import "./show_more.js"
import "./open_details.js"
import "./copy.js"
import "./filters.js"
import "./filter_rows.js"
import "./menus.js"
import "./autogrow.js"
import "./shown_for.js"
import "./select_all.js"
import "./more_fields.js"
import "./shortcuts.js"
// meeting.js first: it decides which links htmx boosts
import "./meeting.js"
import "htmx.org"
// Forms in a <dialog>, outside of the meeting's region its updates replace
import "./modal.js"
// Changed forms in a modal or the meeting's panel ask before being lost
import "./changes.js"

// The script is deferred, the page is parsed already

// Lists reordered by dragging (the agenda, accountabilities): SortableJS, a
// chunk of its own; the meeting's agenda may become sortable later
if (document.querySelector("[data-sortable], #meeting")) {
  import(/* webpackChunkName: "sortable" */ "./sortable.js")
}

const circleBrowser = document.querySelector("#circle-browser")
if (circleBrowser) {
  import(/* webpackChunkName: "circles" */ "./circles/index.js").then(
    ({ mount }) => mount(circleBrowser),
  )
}
