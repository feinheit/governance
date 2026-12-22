# Spec: Governance (replaced GlassFrog)

A Django app which replaced GlassFrog: circles, roles, accountabilities,
domains, policies, elections, async proposals, governance and tactical
meetings, following the Holacracy Constitution 5.0
(`docs/constitution/`, the English original and the official German
translation, CC BY-SA). It keeps the
history since the first day of GlassFrog (2018), including why things
changed.

This file describes what the app does and why. The git history has the
earlier versions of the spec, also the phases of the build.

Out of scope on purpose:

- **Actions and projects**: a task management tool handles operational
  work. Roles and circles link to it (`Link`), tactical meetings link the
  tasks created.
- **Multiple constitutions**: only Holacracy 5.0. Core roles and their
  constitutional accountabilities come from code
  (`roles/constitution.py`), not data.
- **GlassFrog's workflow features** beyond the constitution (custom fields,
  tags, HubSpot, persisted filters).
- **Workbench integration**: Workbench had roles on services and hours by
  circle until 2022, which didn't prove useful. Policies referring to
  Workbench stay rules people follow.

## Stack

A separate project built from Workbench's code and conventions by copying,
not depending on it: Django, PostgreSQL, a reduced `User` (email, name,
short name, active, `notify_all`), Google sign-in (django-authlib) for
existing, active users, the audit log trigger, Workbench's page layout
(light and dark mode), django-ninja, the daily `fairy_tasks` and `hourly_tasks`, German
first. htmx 4 on the meeting page and for the modals, a Preact island for
the circle browser,
all styles and scripts in one bundle (rspack, only the parts of Bootstrap
in use).
Hosted at `governance.feinheit.ch` (see `AGENTS.md`).

Our governance data never goes into this repository: tests and examples
use made-up circles, roles and people.

## 1. GlassFrog data

`feinheit/glassfrog` (`~/projects/glassfrog`) was fetched daily until the
switchover (`scripts/fetch_glassfrog.py`, in the git history); the app
imported it, section 9. It explains the imported history. Urs and Dan set
up these daily dumps in November 2018 for a visualization of the circles
(Workbench project 2018-0700 "Hola Circle Viz"), Dan wrote the export
script, the cron job and its error mail: the structure's history since
then comes from their git history (section 6).

**`glassfrog.json`** (`GET /api/v3/circles?include=members`) has a git
history since 2018-11-16: circles with their roles, policies, domains and
people. A snapshot is valid until the next commit. Quirks:

- **Stale circles**: GlassFrog keeps the circle record when a circle turns
  back into a role. A circle is live if it is the anchor or its
  `supported_role`'s `supporting_circle` points back to it.
- **Circles are roles**: a circle's purpose, accountabilities and domains
  are those of its supported role. Circles and roles have separate ID
  ranges; proposals use both (`/circles/N/roles/M`).
- Every `linked` list contains one `{}`; `tag_names` are always empty,
  `settings` is UI state.
- 12 empty commits (failed fetches); commit dates of the last 180 commits
  are local time labelled `+0000`, use the date of the commit message.
- Until 2022-12-13 Holacracy 4.1 (Lead Link, Rep Link), then 5.0 with new
  accountability IDs for the core roles.
- Until 2019-05-18 roles came in `linked.supported_roles` and policies
  linked their owner with `circle_id`/`role_id`.
- Only the circles' policies, no accountability texts (IDs only), some
  sub-circles' Role Leads missing in the super-circle.
- Roles without people are held by the Circle Leads.
- The API shows people who left as "Removed" with a redacted email; the
  snapshots still have their names.

**The other files** (since 2026-11-04): `roles` (accountability texts),
`assignments` (focus, election term), `policies` (also those of roles for
their domains), `proposals` (1281, with tensions and instructions),
`tensions`, `governance_meetings`, `tactical_meetings` (agenda labels only,
no outcomes), `metrics`, `checklist_items`, `projects`. 257 governance
meetings (2018–2022) and 617 tactical meetings (2018–2023) have no circle
(`links.circle` is null, without proposals to infer it from): imported
without one, they belong to no list. GlassFrog's tactical meetings have
no invited roles, so tactical meetings without a circle in the app are
the ad hoc ones called here, not GlassFrog's (`glassfrog_id`,
`Meeting.is_ad_hoc`, the API's `ad_hoc`).

**Proposal instructions** are JSON-patch-like with old values:

```json
{"op": "replace", "path": "/roles/123/accountabilities/456/description",
 "original_value": "Planning workshops", "value": "Planning and running workshops"}
```

Ops `add`, `replace`, `remove`, `move` and `test` (the target must still
exist; only roles and policies, not their fields). Paths cover roles (`name`, `aim` = purpose, `supporting_circle` =
convert to circle), accountabilities, domains, policies (`title`, `body`,
`links/domain`), moving roles and policies between circles, and elections
(`/roles/N/assignment/links/person`, `/roles/N/assignment/until`).

**Proposals are not the complete history.** Replaying them reproduces the
accountabilities of only 86 of 160 roles: the initial setup, direct edits
and spelling corrections bypassed them. Structure, names, purposes,
policies, domains and assignments are complete in the snapshots; older
accountability texts are known where proposals or `roles.json` have them.

## 2. Data model

- **`Role`**: one table for roles and circles (a circle is a role broken
  down into roles; converting is a flag, not a copy). `circle` (null only
  for the anchor), `name`, `purpose`, `position`, `is_circle`; circles
  have `short_name` and `strategy` (set by the Circle Leads, not
  governance). `core_role` (lead, facilitator, secretary, rep): created
  and removed with their circle, governance adds no accountabilities or
  domains to them (see the constitution choices). `archived_on` instead of deleting, `other_names` (earlier
  names from GlassFrog, texts may mention them; the API's `other_names`
  adds the renames in the history, like the role's page), `is_elected_by_policy`,
  `async_acceptance_days` (inherited by sub-circles; the anchor's policy
  says 4 days, one circle uses 1; GlassFrog has no setting for it, the
  import set our anchor's 4 days on the anchor circle unless set here;
  without any, the constitution's default: no time limit, async proposals
  without a deadline are adopted once everybody consented, 5.3), `glassfrog_id`/`glassfrog_circle_id`.
  The policies stay the explanation of these settings, the Secretary sets
  them on the "Settings" pages (unfilled: the Facilitator, else the
  Circle Leads, 5.3.6).
- **`Accountability`**, **`Domain`**: `role`, `text`, `position`. Their
  order isn't governance: anybody drags them into an order on the role's
  page (arrows without JavaScript, `roles/editing.py`), without a proposal
  or a mail; the audit log keeps it, the history doesn't count it as a
  change (decided 2026-11-09).
- **`Policy`**: `role` (the circle, or a role for its domains), `title`,
  `body`, optional `domain`, `archived_on`.
- **`Assignment`**: `role`, `user`, `focus`, `elected_until`, `starts_on`,
  `ends_on`; ending keeps the row. A person holds a role once (a
  constraint), the focus lists everything; the import merged GlassFrog's
  assignments per focus. Circle membership isn't stored: the
  Role Leads of a circle's roles plus the Circle Leads and Circle Reps of its
  sub-circles (`permissions.members()`).
- **`Metric`**, **`ChecklistItem`**: `role`, `whole_circle` (a role
  reports its items in its circle's tactical meetings, a sub-circle like
  any role, GlassFrog's items of a sub-circle's role; a circle's own items,
  reported by the whole circle in its own meetings, are `whole_circle`,
  so nothing changes when a role becomes a circle, a circle turning back
  into a role reports them itself; `RoleItem.reported_in`, decided
  2026-11-14, issues #2 and #3),
  `description`, `frequency` (weekly, monthly, quarterly, yearly or none;
  only groups them), `link`. Operational: the Circle Leads of the circle
  reviewing them edit metrics, anybody edits checklist items (Holacracy
  defines no process), the audit log keeps their history. A circle's page
  lists its roles' items too and those its sub-circles report in it; the
  form's "Reported by" (`editing.circle_reporters()`) chooses among the circle
  itself, its roles (a sub-circle reporting in it, grouped) and the circle
  in its super-circle; a role's page only the role in its circle (and the
  whole circle's, if a role's item has it already, `role_reporters()`).
  Adding on a circle's page chooses explicitly (empty at first, no
  default; the constitution's reviews are of what participants report
  "for their Roles", 3.2, the whole circle's is GlassFrog's convention). The import mapped GlassFrog's items of a sub-circle's role
  to the sub-circle's own, fixed by hand after the switchover.
  GlassFrog's "global" items, shown everywhere, aren't supported; items
  without circle and role belong to the anchor.
- **`Link`**: `role`, `title`, `url`, `description`; anybody edits them.
- **`Note`**: `role`, `title`, `body` (Markdown); GlassFrog's notes
  (its API v5, the v3 export had none) were added after the switchover
  with `gov notes`. Like links, anybody edits them,
  the audit log keeps them, the history shows them on request, no mails
  (decided 2026-11-12). A core role's notes stay with it (a Circle
  Lead's), they aren't moved to the circle. Links and notes are one
  card on the role's page, one list anybody orders (they share their
  `position`, new ones last: `editing.references()`).
  A circle turning back into a role archives its core roles with their
  metrics and checklist items: they were reported inside the circle
  (decided 2026-11-28), and clears its strategy: roles have none, it
  doesn't come back with a circle again (decided 2026-12-07, roles
  migration 0009 clears the roles' strategies left before).
- **Users**: everybody named in GlassFrog's data, matched by email,
  people who left as inactive users. Afterwards admins add people, and
  deactivate those who leave in the Django admin, which ends their
  assignments (`roles.assignments.end_assignments_of()`, a Circle Lead's
  role in the super-circle too); their proposals stay. Deleting
  them only works without any traces (`accounts.admin.has_traces()`: no
  data referring to them, no changes or assignments in the audit log),
  for people added by mistake (decided 2026-11-28).

**Mentions**: texts store `@[Name](role:ID)` and render the current name
as a link, those of archived roles followed by a gray badge "archived"
(mails too, "(archived)" in plain texts, subjects and the API's
`mentions`, which `gov` shows; not in proposals' problems, which say
it): a new role may have the name by now (decided 2026-12-17); textareas autocomplete "@" (`mentions.js`, `GET /api/roles/`).
"@Name" typed without picking it (or through the API) becomes a mention
when saved (`link_mentions()`: the tension and the texts of pending
proposals' changes, tensions, outcomes, minutes, responses, the policies
of domains, strategies, notes, metrics and checklist items) if exactly one active role has the name, else exactly one
of the text's circle (the proposal's, tension's, meeting's, the domain's
role's, the role's, a circle's own for its texts and items: "@Facilitator"
is its circle's), ignoring case and the longest
name first (also when ambiguous: "@Marketing Lead" of two circles stays
plain, not "@Marketing" followed by "Lead"); others stay plain, as do
"@" in code, links and URLs (decided 2026-11-26). Roles the proposal
adds or renames are linked when it's adopted, in the texts and the
adopted proposal (`Applier.link_mentions()`); earlier names stay plain,
they may be another role's by now, and the history shows mentions with
today's names, the role's page has its earlier ones (decided
2026-11-28). Roles and policies moved into another circle mention its
core roles where they mentioned the old circle's
(`instructions.follow_mentions()`), their notes, metrics and checklist
items too (decided 2026-12-05). Names of roles
can't contain "]" (a problem of the proposal), their mentions wouldn't
render, and names and titles of policies are one line (line breaks
from the API would break mails' subjects). Nor can two active roles of a circle share a name (ignoring
case, the core roles' too), checked for roles a proposal adds, renames
or moves (`Applier.check_names()`): mentions of them would stay plain;
duplicates from before stay until one is renamed, the circle's page
tells its (acting) Secretary and Circle Leads (decided 2026-11-29).
Likewise a circle's policies' titles and a role's accountabilities and
domains, added or changed (`Applier.check_duplicates()`, decided
2026-12-09 and 2026-12-14).

**Text** is light Markdown in plain textareas, no rich text editor.

## 3. Proposals

**`Proposal`**: `circle`, `proposer`, `role` (the proposer's role with
the tension; GlassFrog's have none), `tension`, `instructions`
(GlassFrog's format), `names` (for rendering: as of drafting, updated
when adopting, decided 2026-11-29), `status`, `published_at`,
`deadline`, `decided_at`, `meeting`, `glassfrog_id`,
`adopted_in_glassfrog` (its instructions keep GlassFrog's IDs, set when
imported; the API and `gov proposals show` say so). No kind: the
policies of domains are recorded as adopted proposals (titled by what
they change), spelling goes through governance (decided 2026-11-08).

**Transitions** (`proposals/transitions.py`, decided 2026-11-29): the
status changes in one place. `transition(proposal, to, *, from_,
**fields)` locks the proposal's row, reads its status again and changes
it only if it's one of `from_` (else returns `False`: adopted, withdrawn
or moved by another request meanwhile, the caller tells why); an edge
not in `TRANSITIONS` raises, it's a bug. The table:

| From | To | When |
|---|---|---|
| draft | published | published (async) |
| draft | waiting | brought into a meeting |
| published | draft | taken back, a conflict, followed its roles into another circle |
| published | waiting | a meeting requested, a failed async adoption, brought into a meeting by its proposer |
| published | adopted | everybody consented, the deadline |
| published | withdrawn | withdrawn, with its circle or role, a conflict without a proposer signing in (`nobody_sees_draft()`) |
| waiting | draft | three months without a meeting, removed from the agenda (a draft, published and processed, or given back to its proposer without a role) |
| waiting | published | the requests taken back, removed from the agenda unprocessed |
| waiting | adopted | adopted in the meeting |
| waiting | withdrawn | discarded in the meeting, withdrawn, with its circle or role, three months without a meeting or removed from the agenda without a proposer signing in |
| draft | withdrawn | with its circle or role (not drawn) |
| draft | adopted | `adopt()` directly, scripts and tests (not drawn; the app publishes or brings into a meeting first) |

The invariants hold after each transition, set there instead of by each
caller: entering "waiting" starts `waiting_since`; leaving it clears
`waiting_since` and `async_paused_at`; draft and published have no
`meeting`; back to the draft from published (or waiting after it was
published) starts a new round (`published_at`, `deadline` cleared,
`responses_since` now), a draft brought into a meeting and removed keeps
its comments; adopted and withdrawn get
`decided_at`, withdrawn `withdrawn_as_draft`; back to published from
anywhere but a draft follows its roles into another circle or has its
conflicts checked again (a published proposal doesn't conflict: else
it's its proposer's draft, `follow()`, `recheck_conflicts()`). The
callers keep what differs: the mails, the reasons, the fields of their
own (the deadline moved after requests taken back, the meeting of the
agenda, the circle followed into), never a field the transition sets
itself (refused). After following or the conflict check the caller's
instance is read again: `True` means changed, its status where it ended.
`recheck_conflicts()` still locks the open
proposals after the structure, like before (a deadlock aborts one of two
transactions, rare, left). Creating a proposal isn't a
transition (a copy or a tension's proposal start waiting). The diagram
(`scripts/proposal_states.py`, `transitions()`) draws the drawn edges, a test
compares them with the table, another one that no code outside
`transitions.py` sets a proposal's status.

GlassFrog's format made the import 1:1, every proposal a readable diff,
and `test`/`original_value` detect conflicts instead of silently
overwriting (the API refuses changing or removing existing texts without
`original_value`, decided 2026-11-29). The interface never shows instructions: forms per operation
build them (`proposals/drafting.py`), pages render a diff. New objects use
keys like `n1` until adoption. `adopt()` (`proposals/instructions.py`)
applies all or nothing, validated against the constitution; the draft
page lists the `problems()` and `consequences()` adopting now would have
(also the roles archived inside the roles and circles it removes, those
added since drafting too: no conflict, the circle doesn't govern its
sub-circles' inside, decided 2026-11-29);
published proposals show everybody their `consequences()` (decided
2026-11-07).
The meeting shows the `problems()` of the item being processed to
everybody, e.g. a role the proposal changes which a proposal adopted
earlier in the meeting changed too. Adopting stays blocked; the secretary
saves the role's (or policy's) form in the proposal once, which starts
from the proposal's values and rebuilds the instructions against the
current ones. Fields changed in the meantime which the proposal changes
differently are merged (`drafting.MergeMixin`): text areas start with
both versions between Git's conflict markers, single-line fields (name,
title) show the current value and need a confirmation. The proposal's
changes of accountabilities and domains removed in the meantime are
offered as new ones between markers (kept or dropped, not lost
unnoticed). A form opened before a change was adopted (another tab, the
meeting's modal) doesn't undo it: the forms send back the current values
they showed (`MergeMixin.track_originals()`), fields left as shown take
the current value, texts added since stay, fields changed differently
are merged before saving (decided 2026-11-29). Texts with
conflict markers are rejected, by the forms and when applying
instructions (also from the API) (an accountability removed in the meantime drops the
proposal's change of it).

States: `draft` → `published` (async) → `adopted`, or → `in_meeting` →
`adopted`/`withdrawn`. `in_meeting` ("waiting for a meeting") waits for
the next governance meeting: someone asked for one in their response, the
proposal is on an agenda or came up in a meeting (GlassFrog's `escalated`),
also when no meeting is running. Three months after it started waiting
(`waiting_since`, restarted when a meeting it was on ends, when it's
removed from a running agenda or follows its roles into another circle,
decided 2026-12-09) it goes back to
its proposer's draft with a mail, unless a meeting not ended has it on its
agenda (`process.expire_waiting()` in `fairy_tasks`, decided 2026-11-13:
the list of waiting ones shouldn't only grow; those whose proposer left are
withdrawn). Escalated GlassFrog proposals older than
two months (published, else created) and not on an agenda were
imported as drafts: their proposers bring them again or delete them, admins
can't withdraw other people's proposals. Open proposals imported from
GlassFrog are processed like the app's own since the switchover, adopted
async at their GlassFrog deadline: nobody resubmits a proposal nobody
objected to (decided 2026-11-08; GlassFrog's responses weren't imported). Drafts are private to the proposer until published
or brought into a meeting. A draft without changes is a proposal being
written, published or adopted only with changes (`Proposal.has_changes`: a `test` alone only checks that a role or policy exists; the API drops tests of subjects it doesn't change, like the forms, `drafting.normalize()`).
Tensions without a proposal are only in the circles' inboxes (below,
private ones too): drafts without changes were tensions too until
2026-11-25, two places for one thing; migration `meetings.0009` made them
private tensions in their circle's inbox, with the draft's date (back to
the inbox tension they came from; not drafts on an agenda or in roles'
inner circles, which have no inbox), GlassFrog's open tensions
too (decided 2026-11-25). New
proposals ask for the tension, an example and how the proposal helps
(5.3.1).

**Who proposes**: a proposal addresses a tension of one of the proposer's
roles in the circle (5.3.1), chosen from `proposer_roles()`: the roles
held in the circle (also a sub-circle's role, held by its Circle Leads and
Rep), for the Circle Leads also the unfilled ones (1.4.2), not for the
Secretary standing in for them: they propose from the Secretary role and
say in the tension which role they speak for (decided 2026-11-07). Agenda items
turned into proposals get the owner's first role, the secretary changes
it if needed.

**What drafts change**: add, change, remove and move roles and policies of
the circle, convert roles and circles. Moves go into a sub-circle or any
sub-circle thereof and out of them into the circle, in one step (5.2;
moving roles into a role makes it a circle only for the circle's own
roles), not into a role's own inside; policies regulating a domain stay
with it (decided 2026-11-07). A proposal's page and the meeting list
its changes grouped by role and policy, with icon buttons editing the
role or policy in the proposal and discarding all its changes, confirmed
in a modal (decided 2026-11-09; the buttons under the first change only
were unclear). Removing a circle moves the
selected roles and policies to the super-circle and archives the rest
(like GlassFrog). Circles and roles removed (also inside a removed
circle) and circles turned back into roles close: their open proposals
(drafts too, and those for inside a role) are withdrawn (drafts stay
private to their proposer, `withdrawn_as_draft`, decided 2026-11-29), their running
meetings end (`instructions.close_circles()`), their proposers get a
mail; a proposal of an archived
circle or role isn't adopted. The anchor circle changes its own purpose,
accountabilities and domains through its own governance (1.3.3).

**Roles and circles convert automatically** (like GlassFrog 5):

- Adding roles inside a role is the role's own governance (1.3.1): its
  Role Leads propose in the role, adopting makes it a circle with them as
  Circle Leads; proposals from the role itself then come from its Circle
  Lead role (e.g. the next ones of the same meeting, decided
  2026-11-07). With a single Role Lead publishing adopts right away. Only
  the Role Leads get the mails, not the circle containing the role: its
  structure inside is the role's own business (decided 2026-11-07). Moving
  roles into a role is the circle's governance and converts it too.
- A circle losing its last own roles turns back into a role (held by
  its Circle Leads, no longer by its Circle Rep) when
  adopting, or when its own meeting running meanwhile ends
  (`revert_after_meeting()`): the meeting goes on to its closing round,
  the proposal which left the circle without roles (also one of the
  super-circle, `Proposal.reverting_circles`) records the step; its core roles are archived and their assignments end, its
  policies without a domain are archived (a role only has policies for
  its domains, 1.3.2; the same proposal may move them up), those for its
  domains stay the role's, its Role Leads change them again. Drafts say so beforehand, the
  adopted proposal records the steps. Proposals adding or moving
  policies into a circle waiting for its meeting's end to turn back say
  that they're archived then (`Applier.turning_back`, decided
  2026-12-08: a warning, the meeting may still add a role). A role made a circle on purpose
  (without roles yet) stays one, also when its first meetings end
  without adding any: only a proposal emptying it turns it back.

**Async proposals**: circle members get a mail with the tension and the
diff. Publishing checks again that the proposer may propose from the
proposal's role (5.3.1), e.g. their assignment ended since drafting;
drafts without a role (a guest's item drafted again, drafts imported
from GlassFrog) get one first (decided 2026-11-07). Adopting async
(the last consent, the deadline) checks it once more: without the role
the proposal waits for a meeting, its mail says why (decided
2026-11-29, before they were adopted anyway). There the secretary
chooses another role of the proposer in the tension's form, or, without
any, somebody of the circle takes it on from one of their roles and
becomes its proposer (`drafting.SponsorForm`, decided 2026-11-29);
removed from the agenda, it goes back to its earlier proposer without a
role (`Proposal.taken_on_from`, decided 2026-11-29), an async one as
their draft, not published without a role, which wouldn't pass (decided
2026-12-10), unless they can't sign in anymore: then it stays with whoever took it on; a draft nobody
signing in would see is withdrawn instead, without a mail (decided
2026-12-07). Until the deadline (`async_acceptance_days`) members ask questions
(comments), consent ("no objection", without a text: it's only counted,
a text is refused rather than dropped; the form chooses nothing
beforehand and shows the text field only for questions and requests,
`shown_for.js`, decided 2026-11-07) or request a meeting, optionally with
the concern, which moves it to the next governance meeting. No async
objections, like GlassFrog: objections are tested in meetings, so async is
for uncontroversial changes. The proposer only answers questions. Adopted
when everybody else consented, or by the hourly task (`hourly_tasks`)
after the deadline; pages and mails show the day, not a time
(`adopted_on`: the deadline's day, unless it's after the day's last run;
hourly since 2026-11-10, before nightly); one failing unexpectedly
doesn't hold up those after it, the job fails at its end (decided
2026-12-22). Requests for a meeting count
until it's adopted, also after the deadline; one put on a meeting's
agenda and removed unprocessed after its deadline is adopted by the next
run: nobody requested a meeting through the app. Deadlines are the
circle's days of 24 hours, an hour off across a change to or from
daylight saving time, which doesn't change their day (decided
2026-11-29). Due proposals are
adopted in order of publication. Adopting a proposal (async or in a
meeting) rechecks the open ones (`process.recheck_conflicts()`, also
nightly for changes outside proposals such as domain policies, decided
2026-11-13): those it conflicts with are marked (`Proposal.conflicting`,
a red "conflict" badge in the lists, the problems on the page and in the
API, cleared when saving them merged; not those which had problems
when their changes were last saved, `Proposal.had_problems`, e.g.
unfinished drafts: their problems are their own, decided 2026-11-19;
proposals open before that keep their mark until saved), published ones go back to their
proposer's draft at once with a mail to the circle (the consents were to
a proposal which can't pass; no new state). Before that, open
proposals of the circles a move left which change only what moved (no
moves or conversions of their own) follow it into its circle when their
proposer may propose there, from the same role if it's there, else
drafts without a role, chosen when publishing (the API's PATCH takes
`role_id`), those waiting for a
meeting from one of the proposer's roles (`process.follow()`, decided
2026-11-29): drafts as they are, published
ones as their proposer's draft (the new circle starts over), those
waiting for a meeting wait for the new circle's (without the old
circle's ended meeting, decided 2026-12-08), with a mail to their
proposer (decided 2026-12-17, before to the circle they left); not those on a running meeting's agenda, until
removed from it or the meeting ends without processing them. The others are conflicts which still open the moved
role or policy's form, to discard their changes (any role or policy the
proposal changes opens, also of other circles, e.g. from the API: the
history can't tell what moved away on the same day, and adopting fails
anyway). One still failing at its
deadline or last consent (e.g. its role left) goes to the meeting.
Adoptions run one after the other (`locking.lock_structure()`, an
advisory lock until the transaction ends), so that two at once check
against each other's changes; so do saving and publishing proposals
(`Proposal.lock()`: its row first, then the structure, like adopting,
decided 2026-11-29); so do the views changing assignments,
domain policies and elections around the process (`locking_structure`,
POSTs take it before loading anything, the request's transaction holds
it, `ATOMIC_REQUESTS`).
Only circle members respond (also no admins outside the circle).
Responses are anonymous: consents are only counted ("3 of 7
without objection", requests not even that, see below; current members only, not people who left since,
decided 2026-11-07); questions and concerns show their author because they
are answered and discussed with them. A published proposal can't be
edited: the proposer takes it back to its draft (responses since
republishing count, `Proposal.responses_since`, also when the draft is
brought into a meeting or went back to its draft otherwise) or withdraws it, not while its meeting runs (the
secretary discards it there, decided 2026-11-07). While a proposal
waits for a meeting and isn't on an agenda, others request one too (once
each), and who requested one takes it back with "no objection"
(`process.response_kinds()`, also through the API and `gov proposals
consent`): once no request remains it's published again, adopted at
once when everybody consented, else by the hourly task after the
deadline, which moves by the time it waited (the period continues where
the first request stopped it, `Proposal.async_paused_at`, set only by a
request, not by a failed adoption, cleared once the proposal is on any
agenda: a meeting may have amended it, and never shown, it mustn't tell
who requested it); everybody who got it learns it's async
again, they may have relied on the request; taken back concerns aren't
shown anymore; one a change adopted while it waited conflicts with goes
back to its proposer's draft instead, like a published one. How many requested a meeting isn't shown (page, API,
`gov` 0.34, `MINIMUM`): nobody relies on others' requests (decided
2026-11-29: people change their minds; a proposal waiting because it
couldn't be adopted async stays). The API's `my_response` includes
waiting proposals, `gov` says what taking back did. Somebody leaving the circle doesn't adopt a proposal early, even when
everybody remaining has consented: it waits for its deadline like
announced (decided 2026-11-06); without deadline the hourly task adopts
it once everybody remaining consented (decided 2026-11-29). Back in the
async process from a meeting's agenda (removed unprocessed) it's adopted
at once when everybody else consented, like when the requests for a
meeting are taken back (decided 2026-12-10). Role and policy pages show pending
proposals (published or in a meeting): `Proposal.save()` keeps their
`roles` and `policies` (also drafts', for the proposals' filter by
role) those the instructions change now, also when
brought into or amended in a meeting; `adopt()` adds those it creates or
defers. The weekday restriction of one circle's policy stays a soft
rule.

**Outside the process**, recorded for the history:

- **Policies of a domain's role** (1.3.2, `roles/domain_policies.py`):
  the role's Role Leads (the Circle Leads while unfilled) add, change and
  remove its policies on the role page, each with one of its domains.
  Every change is recorded as an adopted proposal (the history says
  "Changed directly", `Proposal.is_direct`, the API's `is_direct` and
  `gov proposals show` too), mailed to the
  members of the role's circle and all its sub-circles, `notify_all`
  users and the person making the change. They move with their role,
  and are archived with it, with its circle or with their domain (the
  proposal removing them lists them, `consequences()`, like a removed
  circle's policies, and once adopted records them as removed, so that
  its page, its mail, the API and `gov` list them,
  `record_archived_policies()`; its mail goes to the circle's
  recipients only, decided 2026-12-17); removing the domain keeps its text on its
  policies (`Policy.domain_text`, also read by the history). Only the role changes them:
  the circle's proposals don't, they may remove the domain. A role
  becoming a circle keeps them as the circle's own policies, which its
  governance changes from then on (a decision); turning back into a role
  they're the role's again.
- **Assignments** are operational: the Circle Leads assign and remove
  people and their focus (the super-circle's Circle Leads for a
  sub-circle's Circle Leads, admins for the anchor's). Elected roles aren't
  assigned this way. Role Leads resign through their Circle Leads, who end
  assignments of elected roles too ("Role Leads" on the role's page;
  `can_end_assignment()`, a Rep's hold of the circle's role ends with it). Without anybody assigned, the
  role's "Role Leads" are its Circle Leads (the super-circle's for a
  Circle Lead), marked "As Circle Lead" like on their pages. A
  sub-circle with a Circle Rep but no Circle Lead of its own lists the
  Circle Leads leading it from above next to the Rep (its role's rows,
  page, the members, the API and the export, `filled_by()`, decided
  2026-12-04).
- **Circle Leads**: a circle may have several, each with all the rights
  (texts speak of Circle Leads). While nobody holds a circle's Circle
  Lead role (its role in the super-circle), the super-circle's Circle
  Leads lead it, recursively (1.4.2, `permissions.circle_leads()`):
  they assign, propose from its unfilled roles and are its members. The
  same for a role nobody holds: its circle's Circle Leads are its
  Role Leads (`role_leads()`), also for its inner circle. The anchor circle
  has Circle Leads only when assigned. Archived circles and roles have
  nobody: archiving ends their assignments, and nobody from above fills
  them in. Facilitator and Secretary follow
  the constitution's stand-ins (5.3.6): an unfilled one is the other
  one's ("As Facilitator", `filled_by()`), only without both the Circle
  Leads', also for the circle's settings (decided 2026-11-19), for
  proposing from the role (`proposer_roles()`) and for the Secretary's
  rights standing in for the Circle Leads (`can_lead()`, decided
  2026-11-28); the app gives them no rights in
  meetings the other members don't have, except the secretary amending. An
  assignment removed on the day it started was a mistake and is deleted.
  Those whose assignments an adopted proposal ends or starts get the
  mail about their roles like from assigning (decided 2026-12-17, before
  `Proposal.ended_role_leads` brought them the outputs). A circle's role follows its Circle Leads and Reps. Nobody leading a
  circle, also from above, is its Circle Rep (5.1.1): not elected, and
  when assigning or removing would make a Circle Rep lead their circle,
  the page warns and then ends the Circle Rep's assignment
  (`assignments.change_assignments()`), the circle elects a new one;
  proposals moving a circle under one its Circle Rep leads show it in
  their consequences and end it when adopted (`Applier.finish()`),
  deactivating ends it without asking.

Spelling corrections go through governance on purpose, like striking
invalid governance (4.2.2): the Secretary starts a governance meeting,
makes the change and adopts it. An earlier Secretary edit form was
removed; its corrections stay in the history.

## 4. Meetings

**`Meeting`**: circle, kind, started and ended, secretary,
`called_by`, `invited_roles` (tactical), attendees, minutes (the notes,
GlassFrog's scratch pad), current item
and step. Starting is calling: there is no prepared state, scheduling and
announcing happen in the calendar. Any circle member (and admins) starts
one (`can_start_meeting()`, not in archived circles; the list of
meetings and the circle's page lead to the running one instead), the Role Leads of a role a governance meeting
inside it (1.3.1: its inner circle, adding roles makes it a circle; no
tactical meetings in a role). Starting asks first (`asks_before_starting()`,
a modal): in a role always, cancelling being the default (rarely what
people want, the role itself changes in its circle); in a circle those
who aren't its Secretary or standing in for them, starting being the
default. The meeting's secretary handles its buttons (`can_run()`):
steps, processing items, adopting, elections, attendees,
the notes, ending it; they also amend proposals. The others follow on
their own screens: the current step and agenda item are highlighted, the
item's proposal links to its page and summarizes what it proposes now,
updated while the secretary amends it (roles and policies added,
changed, removed, roles moved, `describe.summarize()`); in tactical meetings they look at
another step on their own screen (`?step=`; all steps are clickable,
only the reviews show something of their own). The app doesn't record who
facilitates. The secretary is whoever starts it (also an ad-hoc
tactical meeting): those who aren't acting as the circle's Secretary
(`acting_secretaries()`: the Secretary, else the stand-ins of 5.3.6, the
Facilitator, then the Circle Leads; also for "Take over" and the
requests for a meeting) confirm starting it, they don't take over
afterwards. The members (and admins,
marked) take over (`can_take_over()`, "Take over", e.g. for a late
Secretary; ad hoc tactical meetings have no circle: their attendees and
those filling the invited roles, decided 2026-11-29), the page asks those who aren't acting as the circle's
Secretary to confirm. Attendees are the members when it starts; the
secretary invites others (also guests of Circle Reps) and removes them.
One meeting at a time per circle (a constraint): starting another one
joins the running one, the circle page offers it instead. Ad-hoc tactical
meetings have no circle and may always run; calling one with the same
roles as one's own running one joins that one (e.g. submitted twice).
Nobody has to remember to end a meeting: changes to it, its agenda,
attendees, elections and the proposals processed in it set
`active_at` (`meetings/activity.py`, signals), and meetings inactive for
three hours end with their last activity (with the outputs mail as
usual): hourly (`hourly_tasks`) and when
somebody starts a meeting in the circle. Ending takes the structure's
lock (`end_meeting()`): a meeting ends once also when two end it at the
same moment, an adoption in it at that moment finishes first or, after
the end, mails on its own.
A line above every page shows the running meetings one attends (not in
the meeting itself, not the inactive ones; `{% running_meetings %}`).

All state lives on the server, people follow on a shared screen and add
agenda items from their own devices. **The meeting page** (htmx 4): actions
replace only `#meeting`, links navigate normally unless marked
`data-in-meeting`; every five seconds the region is morphed with the
server's, except while somebody types or has the panel or a section open
(paused longer than one check, a notice says so, `#meeting-paused`, but
not to the secretary amending the proposal in the panel).
Modals don't stop it: they're outside of `#meeting`.
While it runs the heading is in the left column, so that the right one
starts right below the navigation (an ended meeting has the usual
header with the date, who called it and the secretary, no scrolling
column). Left: the secretary ("Take over"), the agenda (compact rows
"description – short name"; the attendees in a modal and "End the
meeting" in its heading) (adding items as its last line, completed items
struck through, "End the meeting" at its bottom), for ad-hoc tactical
meetings the invited roles, elections, proposals. On wide screens both columns fit the window down to its lower edge and
scroll on their own, the page doesn't (`.wb-fit`, `fitFlow()`). On
phones and tablets one column, the page scrolls: the heading and the
secretary first, then the rounds and the flow, the agenda and the rest
below (the left column is `display: contents` there, `.wb-meeting-side`).
Right: the rounds, then one column (`.wb-flow`; in the closing round
only the notes and a large "End the meeting"): in tactical meetings the results of the
completed items while processing the tensions (a card each,
`_results.html`), the item being
processed, and the notes at the bottom (what doesn't belong to an agenda
item, e.g. a special meeting's intent; the secretary's textarea saves
itself, `data-autosave`). It scrolls to the item when another one is
processed and when its agenda row is clicked (`meeting.js`), sticky
beside the agenda's column; a completed item's row leads to its result,
"Reopen" makes it the current item again (`item_reopen`), it stays on
the agenda with its outcome or decided proposal (not removable, decided
2026-12-04). Ending it is
celebrated once (`?celebrate=1`, an emoji, confetti and a thank you from
Workbench's logbook, without the confetti for reduced motion; reloading
the page celebrates again, an easter egg, decided 2026-12-02). An ended
meeting shows its outputs like its mail (`meetings/outputs.py`) and
doesn't change anymore (`runnable_meeting()`).
`meetings/test_e2e.py` covers it in a browser.

**Tension inbox** (`Tension`, `meetings/tensions.py`, decided
2026-11-25): a circle's members note tensions for its next meeting,
tactical or governance (often only the meeting shows which one it
needs): a title of a few words like the agenda's, a description, the
owner, private or not (`is_private`: only its owner sees it, also in
the meeting, adding it themselves; decided 2026-11-25). Owners see
their open tensions of all circles on their own page too, with the circle
(decided 2026-11-25, where drafts without changes used to be). Only tensions,
no proposals and no role: a role makes it a proposal. The members see
the inbox on the circle's page (newest first
with their day, those older than three months collapsed; deleting or
expiring them waits until they really pile up) and add to it there, on
their own page ("Add a tension" in "Your tensions", choosing one of their
circles; it replaced a button per circle, decided 2026-11-25) and through
the API (`gov tensions`). The owner changes and
deletes theirs while in the inbox, also moving them into another of
their circles' inboxes (`circles_for()`: nothing hangs on a tension in the
inbox, instead of deleting and adding it again; decided 2026-11-25), the circle's members and acting Secretary change and
delete those of former members and those without owner (`left()`, not
private ones, only in the circle's inbox: nobody else would, decided
2026-12-10); admins
neither, like drafts (decided 2026-11-28). The agenda is built in the
meeting by its participants (5.4.4, "not beforehand"; tactical 3.x):
the inbox prepares nothing, "From the inbox" beside the agenda's field
(a modal with checkboxes) puts the user's own tensions on it, the
secretary's those of the attendees (not private ones), grouped by owner with "Select all"
per person: attendees are rather who was invited than who is there, the
secretary adds a person's when they name them, those of absent people
stay. The item belongs to the tension's owner, its description
shows while it's processed, capturing the proposal in a governance
meeting starts from title and description. Or its owner drafts a
proposal from it ("Draft a proposal": "New proposal" filled in,
`Tension.proposal`), private until published; deleting the draft puts
it back. Removing the item puts it back, ending the meeting too, and
turns the other unprocessed items without a proposal into tensions of
their owners (`return_to_inbox()`; not elections, `AgendaItem.is_election`,
added again while due; ad hoc tactical meetings have no inbox). Owners
who aren't active members (guests, deactivated meanwhile) couldn't use
them: those tensions have no owner, the secretary adds them to an agenda
(decided 2026-12-04), the members change or delete them (decided
2026-12-10; not making them private, nobody would see them anymore,
only owners do that); those of other former members (back from an
agenda with their owner, or left in the inbox) the secretary adds too
(`left()`, decided 2026-12-10); so does the tension of a proposal withdrawn because nobody
would see its draft (`process.release_tension()`, from
`transition(release=True)`: expiring, conflicting, removed from an agenda; not private anymore, the
proposal published it). Only those: discarded in a meeting, the meeting
dealt with it, it stays with the proposal;
withdrawn with its circle, it goes up with the circle's (a draft's
private one stays private; decided 2026-12-10). A
circle removed or turned back into a role passes its open tensions,
also those of its meeting ending and of the proposals it withdraws, to the inbox of the circle above
(`close_circles()`, decided 2026-11-28); a capture in the meeting links
the tension to its proposal like a draft, removing the item leaves it
with the proposal waiting for a meeting.

**Governance meetings**: check-in, agenda, closing (5.4.3). Members and
attendees add items while it runs (5.4.4): a tension in a few words (the
item's owner is who adds it; "Knives – Eve", like the agenda shows items,
makes Eve its owner when the name, full, first or short, is unique among
the circle's members, the attendees and the people filling the invited
roles, otherwise the text stays as typed; `owner_from_label()`), or a
proposal: their own, waiting for a meeting, published async (which ends
the acceptance period: re-proposed at the meeting, 5.3) or drafts (not
empty ones). Others' proposals wait for their proposers, whom members ask
by requesting a meeting; only those running the meeting also bring
others' waiting and async proposals, in an optgroup of their own (the
proposer asked them and isn't there). Others' async proposals come as a
copy of the one bringing it (like their own draft brought in): a new
proposal with the original's tension, changes and names, its tension
ending with "Copied from #123: title" linking the original, written in
the language of who copies it, without a database link (decided
2026-12-17, before: `Proposal.copied_from`); the published one goes on
with its deadline. The copy is a proposal of its own (decided
2026-12-17, before: the original was
adopted through a copy adopted unchanged, sent back to its draft by an
amended one, its copies withdrawn with it): whichever is adopted first
makes the other conflict like any change does (`recheck_conflicts()`, a
published one back to its proposer's draft with the conflict mail; also
what both add: an accountability or domain with the text of another one
of the role, a policy with another one's title is a problem,
`Applier.check_duplicates()`), unless the meeting changed it entirely;
the original stays on offer for agendas (copied again, the copies
conflict with each other once one is adopted), the meeting shows the
concerns raised on the copy only (those on the original are a click
away); pages, lists, the API and `gov` show a copy like any proposal
and its original with its own status (decided 2026-12-17, before: lists
marked copies, the original's page linked them, an original closed by
its copy was shown adopted); removed, the copy
is their draft (decided 2026-11-29). The select starts empty. Removing
the item puts them back (`AgendaItem.proposal_status`, waiting ones and
tensions turned into proposals wait for the next meeting, none of them
points to this one anymore); an async proposal
the meeting processed (`AgendaItem.step`, maybe amended) becomes its
proposer's draft instead, publishing it again starts a new round with a
new deadline: the old consents were to another version (5.3). The secretary processes items (clicking
the row, which also goes to the step processing them: only there an item
is active, `Meeting.active_item_id`), orders them with drag handles (`agenda_order`, without
JavaScript arrows)
in any order; buttons for the six steps of integrative decision-making
guide without enforcing them. Only the secretary amends, with the drafting
controls in a panel, and captures a proposal from a tension. While the
meeting runs, its proposals are amended there only: the proposal's page
points to the meeting instead of offering the drafting controls, the
agenda links proposals to their pages only for those not running it (the
sidebar's list of the meeting's proposals shows once it isn't running). "Discard"
withdraws the item's proposal (5.3.1, 5.3.4), the outputs list it, its
proposer gets a new draft of it with "Draft again"; "Done" leaves it
waiting for the next meeting. Objections aren't recorded (decided
2026-11-06): the facilitator asks for and tests them in the objection
round, the secretary integrates valid ones by amending the proposal, the
meeting's notes keep what matters. Adopting needs a proposer still
filling the proposal's role (5.3.1, like publishing): a guest's tension
needs a member owning it, the secretary chooses the role of proposals
without one. Concerns of members who
requested the meeting are shown as context. Adopting changes the
governance at once; the mail waits for the end.

**Elections** (`meetings/elections.py`): the facilitator runs the
integrative election process (5.3.5) without the app, which records the
result (person, term end) for Facilitator, Secretary, Circle Rep and
roles elected by policy. Only circle members are candidates, Circle
Leads aren't the Rep: an unfilled Circle Rep is nobody's (not held by the
Circle Leads like other unfilled roles, not a role to propose from, nobody invited with it to ad hoc tactical meetings). A circle may decide
to go without one: electing nobody (the Circle Rep only, `Election.user`
and `term_ends_on` empty) ends the Rep's assignment. Re-electing changes the term, electing somebody else
ends the previous assignment (removed if it only started today), a Rep
also holds the circle's role in the super-circle. Elected roles have one
Role Lead: recording the same role again in the meeting (a correction, a
second vote) replaces the earlier result, undone first (`Election`
keeps what it changed: the previous Role Lead keeps their assignment). Due elections (within 14 days, decided 2026-11-09: acting a few days or weeks beyond the term is fine; nobody elected except for the Circle
Rep, which may stay unfilled, or held without a term, e.g. a role made elected by policy while held; terms end in the
future) are marked with a badge "election due" in the circle's lists of
roles (core roles and roles) and on the person pages of who holds them
(decided 2026-11-09: no card of its own, the Facilitator's and
Secretary's person pages listed elections they weren't concerned
with), and are
on the agenda of a governance meeting when it starts (like GlassFrog: one
plain item per role, "Election: Secretary", owned by the Facilitator or who
stands in, `AgendaItem.role`; processing it shows the election's form
beside the agenda, recording completes it, not "Done" (decided
2026-12-08: an election not held is removed from the agenda or left
open, a due one is on the next meeting's agenda again); those running the meeting
add other elections with "Add election", also one recorded already to
correct it (its form starts from the result recorded), decided
2026-12-08: an election can always be held again, whatever the earlier
term);
Facilitators (5.3.5; else Secretaries, else Circle Leads) get a mail
on Mondays.

**Tactical meetings** (article 3): any circle member
starts a regular one (all roles of the circle invited, attendees its
members); anybody calls an ad-hoc one from the user's menu (`tactical_call`): the
roles of any circles first (a field filters them as you type,
`frontend/filter_rows.js`, also by the Role Leads' focus), then who of their Role Leads attend (with their focus), all
checked, some unchecked to narrow the invitation (3.1); the caller fills one of the roles at least (also as Circle Lead of an unfilled one, 1.4.2), else the roles are chosen again, and attends (not uncheckable). Ad hoc tactical meetings (without a circle) have
a badge of their own, hollow and dashed ("Ad hoc Tactical Meeting",
`Meeting.is_ad_hoc`). Steps: check-in, checklist review, metrics review (the
invited roles' entries, for regular ones also the circle's own, not a
sub-circle's whole circle's), progress updates (the circle's links, an ad hoc meeting's those of the
invited roles' circles, not the roles' own: `Meeting.progress_links()`, the outcomes and links of the circle's last three
tactical meetings having some, "Show earlier meetings" ten, then ten
more, `?earlier=`, which the page's updates keep; `progress_context()`),
agenda, processing tensions,
closing. An item may record an outcome and a link, both optional, saved
while the secretary types (`data-autosave`, `X-Autosave`, the others
see it with their next update; "Save and done" completes the item): many
items end with information, next actions and projects live in the task
management tool (several of them are one link to a to-do list; the
outcome mentions the role taking them on, `@`, rendered like other texts
with mentions, the mail with the roles' names), and a
governance tension is captured by its owner as a tension of their own
(the app doesn't add tensions for others). GlassFrog's actions and
projects weren't imported; the circles got the projects as Markdown to-do
lists for their task management tools at the switchover.
Open meetings are listed on the attendees' person pages.

## 5. Notifications

`docs/mails.md` lists them for the users (when, to whom); keep it up to
date with this section. Every mail greets the recipient by their first
name ("Hallo Ada,", copies "Hallo,") and ends with a link to that page
(`mails._send()`). A mail failing (SMTP down) is logged for Sentry and
lost, the other recipients get theirs and the request or job goes on:
the change it's about is saved already. The scheduled jobs run all their
steps also after one failed (`management/steps.py`) and fail at the end.

Mails in plain text with a little HTML next to it (decided 2026-12-02,
like Biwak's: inline styles, the proposal or what it's about linked,
texts as Markdown, changes as diffs, a button; each
`notifications/NAME.txt` has its `NAME.html` extending
`notifications/base.html`, with the same sentences, so that they're
translated once) per active recipient in their language (none for
people who left, also as proposers), after the transaction commits (`notifications/mails.py`), to the circle's members: published
async proposals, those taken back, those their proposer withdraws
(published or waiting for a meeting, `process.retract()`), those which
can't be adopted async and wait for a meeting (a problem at the
deadline or the last consent, `mails.proposal_to_meeting()` with the
problems), those back to the draft because a proposal adopted meanwhile
conflicts (`mails.proposal_conflicting()`, with the problems; those
waiting three months only to their proposer, `mails.proposal_expired()`), adopted ones with the diff (also to
the proposer, and to the members before adopting, e.g. the Role Leads of
roles the proposal removes or moves away), domain policy changes (section 3), strategy changes (to the members of the circle and its sub-circles, like domain policies; each save, merging quick edits is for later), and when a meeting ends
its outputs (adopted proposals, elections, notes, tactical outcomes;
ended by its circle's removal or turning back into a role, also without
any, naming the proposal, `end_meeting(closed_by=)`, decided 2026-12-08;
also to the attendees and, like adopting async, the Role Leads of roles
the adopted proposals changed or moved away; those losing roles get the
mail about their roles when adopted, decided 2026-12-17). A
circle emptied by its super-circle while its own meeting ran turns back
when that meeting ends: those losing its core roles get the mail about
their roles then. Like GlassFrog, assignments, removals, elections
and deactivations (`notifications.role_leads.announce()`; elections when
recorded, a correction mails what it changed: no undoing them to
announce the net result when the meeting ends, decided 2026-12-17) tell
people the roles
they get (with their focus) and lose (not the circle's role in the super-circle, which
follows the core roles), and the circle's Secretaries (else whoever fills the role, 5.3.6) who joined and
left the circle; changing a Role Lead's focus tells the Role Lead
(`mails.focus_changed()`, nobody else, decided 2026-11-07). Assigning, removing, changing the focus and a role's policies for its domains name who did it ("Ada assigned you the role Cook in Kitchen.", "Changed by Ada."), not to themselves; elections and deactivations name nobody (decided 2026-11-11). Adopted proposals mail it too, besides their own mail (decided 2026-12-17). Responses to proposals
(`mails.response_given()`): questions and comments go to the proposer,
the proposer's answers to everybody who got the proposal (the members,
"Everything"; an answer may matter to everybody deciding, decided
2026-11-29), requests for
a meeting to the proposer and the circle's Secretary (else who stands
in), who prepares the meeting (also further requests while it waits);
the last request taken back to everybody who got the proposal, not the
Secretary, who doesn't need it to decide on a meeting
(`mails.proposal_back_to_async()`, decided 2026-12-17); consents stay
silent until adopting. Proposals' mails go to the circle's recipients:
not also to the Secretaries and Circle Leads of sub-circles roles move
into or out of, nor to the sub-circles archived domain policies applied
to (decided 2026-12-17: rare, the members get them, worse is better).
Not configurable, people filter their mails; the
only setting is `User.notify_all` ("everything in all circles").
`MAIL_COPIES`, copies of every mail to verify them, was removed once
they had proven themselves (2026-11-15).

## 6. History

- **Proposals** say why: per circle, role and policy the adopted proposals
  with date, proposer, tension, meeting and diff.
- **The audit log** is the history of roles, accountabilities, domains and
  policies (`history/audit.py`): every change of a row, with who and when.
  The GlassFrog import wrote the time before the app as audit rows of
  "GlassFrog" from the git history of `glassfrog.json` (`history/backfill.py`,
  about 8500 rows instead of a structure per day). Accountabilities and
  domains which no longer exist get negative IDs; texts GlassFrog didn't
  record are rows without text and render as "n accountabilities (texts
  not recorded)". The core roles' constitutional texts come from the code
  from 5.0 on (2022-12-13), the texts of 4.1 before are rows.
- **"As of" a past date** (`structure_on()`): the last audit row of every
  row up to that day, which is simpler and more reliable than replaying
  incomplete proposals.
- **`history.Change`**: the differences from day to day, computed by
  replaying the audit log (`update_changes()`, also "changed outside
  governance" in the GlassFrog period); a cache for the history pages,
  updated by `fairy_tasks` for yesterday and today, after adopting and
  after assignments (also their focus), elections, domain policies and
  strategies (`update_today()`), one update after the other
  (`lock_history()`: two at once inserted a day's changes twice). Each row has a `subject` (empty for the
  role itself, `accountabilities`, `domains`, `policy`, `link` etc.) and
  an `action` (`added`, `removed`, `name`, `moved`, `assigned` …),
  two fields rather than one string to take apart (decided 2026-11-14).
  A role added lists who got it that day ("assigned"), a removed role's
  Role Leads lose it with it, nothing more (decided 2026-12-04).
  One row per accountability or domain
  added or removed; the pages merge a role's of a day into one entry
  ("Accountabilities changed", `views.merge_lists()`), like the proposal
  which made them, texts replaced by similar ones as a diff (`pairs()`,
  the most similar first).
- **Assignments** have `starts_on`/`ends_on`, reconstructed from GlassFrog's
  history; they are the Role Leads of the history too. A circle's role has its
  Circle Leads and Reps as Role Leads, GlassFrog's data missed some of them;
  the history lists the core role's assignment, not the circle's role's
  following it the same day (`views.without_following()`).
  An assignment keeps only its last term: re-elections (electing the
  Role Lead for a new term) come from the app's elections
  (`update.reelections()`), GlassFrog's aren't known. Likewise only its
  last focus: changes of the focus come from the audit log's updates of
  assignments (`update.focus_changes()`, per day the first and the last,
  not on the day of assigning).
- **Links, notes, metrics and checklist items** are changes too (subject `link`
  etc., `diff_items()`), operational: the history shows them on request
  (right away, `update_today()` on the pages and in the API), the role's
  page not. Those from GlassFrog have no past: the import deleted its
  audit rows, so history migration 0006 inserted a row for each just
  before GlassFrog's last day (`backfill.seed_items()`, the row before
  its first change in the app), else changing one seemed an addition
  and deleting it no change (decided 2026-12-07).
- **Filters** like Workbench's (`governance/filters.py`,
  `generic/_filters.html`, `frontend/filters.js`: GET forms submitting when
  changed). The history is one page (`/history/`, `?role=`): a circle
  with its roles (a sub-circle as a role; "With sub-circles" with what's
  inside them, also those removed or turned back into roles since; today's
  roles, whose past moved along with them, with the proposals of other
  circles which changed them, those which left show their move, decided
  2026-11-08 and 2026-11-29, so do policies: their changes by the role
  they have today, `of_roles()`, decided 2026-12-11) or a
  role alone (a former circle with its roles coming, going and moving out,
  its policies moving out, not their history, and the proposals of its
  governance, decided 2026-12-11), with assignments, with links, notes, metrics and
  checklists; links to a day (`?day=`) open its page. A policy's page has
  its own history (its changes, the adopted proposals changing it), the
  days linking to its role's. The proposals by status,
  circle (with its sub-circles) and the role they change; the meetings of a circle or role by kind (governance, regular tactical,
  ad hoc tactical).
- The audit log covers everything else the same way, row by row. In the
  Django admin its rows of proposals and responses include others' drafts,
  also deleted ones: admins looking for them can read them, unlike in the
  admin's proposals (accepted, decided 2026-12-22).

## 7. Views

- **Roles show their purpose, domains and accountabilities in this order**
  everywhere: the pages, "as of", the export, `gov roles show`, the
  drafting forms (and the instructions they make), the admin.
- **Lists of meetings** tease what they were about (`meetings/teasers.py`):
  the adopted proposals of governance meetings, else the agenda items,
  three of them and how many more.
- **Circle and role pages** are laid out for the desktop: on the left
  what the role is (purpose, domains, each with a button adding a policy
  for it, accountabilities, its own policies if it has any), on the right what is used most (Role Leads or core roles, a
  circle's meetings, pending proposals), then checklists,
  links and history; a circle's roles below both. What constrains it
  from outside is in the menu "…", in a modal ("Domains and policies
  affecting this role", `role_context`): per circle from the anchor circle down,
  the circle's domains and policies (5.2.1) and the domains of its roles
  with their policies (1.3.2; e.g. a role of the anchor circle holding
  the laptops). A running
  meeting has a button in the header. A role's governance meetings (for its inside, 1.3.1) are rare, its menu starts them and links its meetings (a circle's menu too, besides its Meetings card: easier to find), also the ad hoc tactical meetings it was invited to and a role's those of its circle, which invite all its roles (of each circle it was in while it was there, with the meetings moving it in, also when they started the day before, and out, decided 2026-11-29; `Meeting.objects.of_role()`; GlassFrog's tactical meetings have no invited roles; a circle's list has its own, not its super-circle's).
- **Circle page**: purpose, strategy, domains, accountabilities, its
  policies, core roles (due elections marked), meetings, pending proposals,
  checklists and metrics (two cards, like the tactical meeting's two steps,
  with those of its roles), links, notes, history, roles with Role Leads and sub-circles.
- **Role page**: purpose, domains (linking to their
  policies, which the link opens, `frontend/open_details.js`), accountabilities, its policies, Role Leads with focus and
  terms (next to the name; lists of current assignments don't say since
  when, the focus is often younger: `roles/_assignment_note.html`), pending proposals
  (also for its inside), checklists, metrics, links and notes (one card,
  notes folded, `#note-ID` unfolds one), history (its former
  names, the latest proposals and changes without the assignments and
  the counts of texts not recorded, `recent_history()`: GlassFrog
  renamed many roles without a proposal).
- **Start page** (`/`, <kbd>Alt-H</kbd>): the own person page, with what
  waits for the person; the anchor circle is `/organization/` (the
  navigation's "Organization", <kbd>Alt-O</kbd>).
- **Navigation**: Organization, Circles, People (from the `lg`
  breakpoint on, small screens have it in the menu only), Proposals,
  History and the search; the user's name opens a menu with their page, calling a tactical
  meeting (not tied to a circle or role), People, Mail addresses, Help,
  API and signing out. The menus "…" of circles and roles list the
  meetings first.
- **Mail addresses** (`/people/addresses/`, `roles/addresses.py`): to
  copy (`frontend/copy.js`) or to write to ("New mail", `mailto:`):
  everybody holding a role, all Circle Leads, Facilitators and
  Secretaries (unfilled ones: who stands in, like for the reminders of
  elections and `acting_secretaries()`), Circle Reps, and each circle's
  members (its menu links them). Names as they are, quoted when needed,
  not encoded for headers.
- **Members of a circle** (`/roles/<pk>/members/`, the circle's menu
  "…"): a matrix of its roles (core roles first) and its members
  (`permissions.members()`, the columns), filled where somebody holds the
  role, hollow where the Circle Leads hold an unfilled one
  (`role_leads()`), then the active people who aren't members (also
  those without roles) as columns on the right, to assign them directly.
  It fills the window below its top (`fitFlow()`) with the names and the
  roles sticky. Hovering over or focusing a cell shows its tools in a
  bubble (CSS only) where allowed: assign the person (`?user=` preselects
  them), edit the focus, remove; in modals, back to the matrix. A matrix
  of the whole organization breaks down beyond a few dozen people
  (decided 2026-11-11).
- **Person page**: roles grouped by circle in depth-first order (also
  those without anybody assigned, filled as Circle Lead, recursively through sub-circles
  without Circle Lead, not the Circle Rep), earlier
  roles (due elections marked); one's own also drafts, proposals waiting
  for a response, open meetings and the settings.
- **Settings** (`/accounts/settings/`, a modal from the menu with one's
  name and from one's page): name, short name, language (required:
  without one pages follow the browser but mails are German; preselected
  the page's) and mails (`notify_all`) in one form with one save button;
  the mail address shown but disabled, Google sign-in matches it
  (decided 2026-11-08).
- **Circle browser** (`/circles/`, `frontend/circles`, circle packing):
  zoom by clicking, `?circle=ID`, "My roles", colors for assigned,
  elected/core and unfilled roles with a legend (the list and tooltips
  name the Circle Leads filling roles without anybody assigned, "As
  Circle Lead", like the circle's page, a sub-circle's Circle Leads above
  also next to its Circle Rep; `filled_by()`), validated for light and
  dark mode. The path and "My roles" beside the page's title, the legend
  beside the circle from 992px on (screens are rather wide than tall),
  no explanation above it. The circle is as high as the window allows
  below its top (measured like the meeting's columns, `fitFlow()`) with
  the list's header still visible, and narrow enough for the legend
  beside it. The page also lists the tree, which works
  without JavaScript.
- **Search**: active people first (name, short name and mail address;
  with the circles whose roles they hold), then
  roles, accountabilities, domains, policies and links (title and
  description, which may hold keywords: rules for people as employees
  live in the handbook, not in policies, and are found through links of
  the roles keeping them) and notes (title and body, opening the note on
  its role's page), checklist items and metrics (their descriptions,
  leading to the role reporting them), all terms matching,
  ignoring case and accents, in the texts as the pages show them
  (mentions with the current names, the core roles' constitutional
  texts); snippets as plain text. The API and `gov search` too.
  "Archived and inactive too" (`?archived=1`, the API's `archived`,
  `gov search --archived`) adds archived roles with their texts, links,
  notes, checklist items and metrics, archived policies and inactive
  people, after the current ones (the limit of 50 counts them too),
  marked "archived on" or "inactive" (issue #6).
- **Export**: the whole current governance as Markdown (circles, roles,
  their texts, policies, metrics, checklist items, links and notes;
  policies' and notes' texts as block quotes), `/export/governance.md`
  (the people only with `?people=1`, `--with-people`: personal data
  is opt-in, decided 2026-11-08; the Circle Leads filling roles without
  anybody assigned "(As Circle Lead)", like the pages); no button, `gov export` (`GET
  export/`) offers it. `gov export --json` (`GET export/json/`,
  `governance_data()`) is the same as data: a tree from the anchor circle
  down (a circle's roles under `roles`, core roles first), each role with
  the fields of `roles/{id}/` (texts with their mentions, `mentions` once
  for all), `role_leads` only with `--with-people`. The current governance
  only, not complete like the backup was (decided 2026-12-05).
- **Help** (`/help/`, `governance/help.py`): the user documentation in
  `docs/` (Markdown, also readable on GitHub: `name.md` in English,
  `name.de.md` in German, shown in the page's language) and the
  constitution in the page's language. It explains the tool, not Holacracy, and what the tool
  doesn't do (the constitution choices below).
- **404**: the search and the main pages. Drafts are the only pages which
  disappear (roles and policies are archived, people become inactive), so
  their proposer learns from the audit log when they deleted the draft and
  its tension; others see "not found", like for others' drafts
  (`governance/not_found.py`).
- **No redirects** from GlassFrog URLs (app.glassfrog.com can't redirect);
  the handbook's links were updated at the switchover using the
  imported GlassFrog IDs.
- **Modals** like Workbench's for short forms opened from a page and
  going back to it: the strategy, metrics, checklist items, links, notes,
  policies of a domain and settings on the role's page, a Role Lead's focus,
  a draft's tension, and a role's Role Leads (a card
  on its page: assigning, the focus and removing, confirmed first, back
  to the page with `?next=`; a circle's page lists its roles' Role Leads,
  changed on their pages), and the confirmations of deleting metrics,
  checklist items, links and notes and of removing a domain's policy
  of deleting a draft or an API token and of withdrawing (`generic/confirm.html`, GET asks, POST does it). A `<dialog>` loaded by htmx
  with the `HX-Modal` header (`frontend/modal.js`,
  `governance/modals.py`), the views stay as they are:
  `generic/object_form.html` renders only the form, redirects become
  `HX-Redirect` and load the page. Escape closes changed forms only when
  pressed twice. Not for drafting roles and policies (long forms, the
  meeting has its panel).
- **Technical URLs** on purpose (`/roles/42/`), no slugs: names repeat
  (every circle has a Facilitator), change through governance (renames,
  moves) and differ in the history; the ID is what stays. Not even as
  decoration (`42-name`): links stay short and redirects don't get in the
  way of forms and htmx.

Everyone signed in reads everything except others' drafts. The Secretary
changes the circle's settings and stands in for the Circle Leads in
everything the app lets the Circle Leads do (`can_lead()`), although the
constitution doesn't say so. Superusers set things up.

The permission checks return why somebody may do something
(`roles/permissions.py`: `ALLOWED`, `AS_SECRETARY`, `AS_ADMIN`, empty
when not): what the constitution leaves to others, done as admin or as
Secretary standing in for the Circle Leads, has amber buttons with the
reason as their title (`btn-elevated`, the `button_class` tag), a note in
its form or confirmation (`generic/_right.html`), and in a meeting run
by an admin who isn't a member a note at the top. Buttons deleting,
removing somebody or withdrawing are red (`btn-destructive`, confirming
`btn-danger`); removing lines of a draft, agenda items or attendees
isn't destroying anything and stays quiet.

## 8. API

django-ninja at `/api/` (docs at `/api/docs`), the same rules as the web
interface, session or personal tokens (`APIToken`, read only or read and
write, valid until 30 days after their last use, created on the API
tokens page): `GET circles/`, `GET
roles/{id}/` (core roles with the constitution's texts, without IDs; with its links, notes, metrics and checklist items, a circle's with its roles' and those it reports in the super-circle like its page), `POST roles/{id}/links/`, `PATCH links/{id}/` and `DELETE links/{id}/`, the same for `notes` (anybody, of active roles, like on the pages), `POST roles/{id}/metrics/` and `roles/{id}/checklist/`, `PATCH` and `DELETE items/metrics/{id}/` and `items/checklist/{id}/` (`role_id` and `whole_circle` move them; metrics need the Circle Leads of the circle reviewing them, before and after), `GET
roles/{id}/context/` (the role's page's context, `roles/context.py`), `GET constitution/`, `GET search/`, `GET proposals/` (`?open=true`: the published ones of the user's
circles, nearest deadline first; each with `my_response`) and
`proposals/{id}/`, `POST proposals/` (a draft), `PATCH proposals/{id}/`,
`POST proposals/{id}/publish/`, `POST proposals/{id}/responses/` (like
the page's form: consent, meeting with the concern, comment), `GET policies/` and `policies/{id}/`, `GET domains/`, `GET roles/{id}/tensions/` (the circle's tension inbox, its members), `POST roles/{id}/tensions/`, `PATCH tensions/{id}/` (also `circle_id`, one of the owner's circles) and `DELETE tensions/{id}/` (the owner's, while in the inbox), `GET meetings/` (the newest 20, `?circle_id=` like the role's list of meetings, `?kind=` governance, tactical (regular ones, like the page) or ad_hoc) and `meetings/{id}/` (the agenda items with outcome and link, elections with `is_election` and their `role_id`, the roles an outcome mentions with their Role Leads and their email addresses, the links like the progress updates, the outputs; everybody, like the pages), `GET export/` and `export/json/`, `GET me/`
(the user, the token's access and their roles), `GET tokens/` (the user's
unexpired tokens, `current` marking the one authenticating the request),
`DELETE tokens/{id}/` and `DELETE tokens/current/` (revoking one's own
tokens; read only tokens may revoke themselves, but no others); objects come with the URL
of their page, times in local time (their first ten characters are the
day the pages show), published proposals with `adopted_on` (the others without). Clients send instructions only (e.g. written by an LLM from
a tension); the server fills in names and returns `problems` with every
draft, the readable `changes` of the proposal's page, and for published
proposals and those waiting for a meeting the `responses` like the page
(consents and meeting requests counted, questions and concerns with their
author, `process.response_summary()`). The API only
changes the user's own drafts: the secretary amends others' proposals in a
running meeting's page, not through scripts.

The JSON backup (`GET backup/`, `gov backup`, `scripts/fetch_backup.py`)
was removed (decided 2026-11-28): only what the token's user sees, never
automated, the database has backups of its own. The current state for reading is the Markdown export, as data with
IDs `gov export --json`, single ones from `gov search --json` and
`gov roles show --json`. Roles filled
without being assigned (1.4.2, 5.3.6) are in `/api/me/` and in the
`role_leads` of roles and meetings with `filled_as` ("lead",
"facilitator", "secretary"), like the pages' "As Circle Lead". Texts
keep their mentions (`@[Name](role:ID)`, what changes compare); roles
(also their links, notes, metrics and checklist items), proposals (also
their responses), meetings, policies, domains, a role's context,
tensions and the search come with `mentions`, the current names of the
roles their texts mention by ID, which `gov` shows as "@Name" everywhere.

The **`gov` CLI** (`cli/`, like Workbench's `wb`) is a thin client of the
API: `gov login` authorizes it in the browser (`/cli-login/`, read or
write; an expired token is replaced there too, installations redirecting
the API permanently to another host over HTTPS move in the configuration,
following the redirect would drop the token), `gov logout` revokes its token and forgets the installation,
`gov tokens` (list, delete) the user's tokens, `gov me`, `gov circles`, `gov roles show`, `gov policies`,
`gov roles context`, `gov domains`, `gov export`, `gov constitution`, `gov search`, `gov links`, `gov notes`, `gov metrics` and `gov checklist`
(list, add, update, remove), `gov meetings` (list, show) and `gov proposals` (list, show,
create, update, publish; open, consent, request-meeting, comment). The Claude Code skill `governance-proposal`
(`cli/gov/skills/`, `gov skills install` links them into Claude Code) prepares a draft from a tension with it; publishing stays
the user's decision. `governance-review` reviews a circle's or a role's
governance against the constitution (`gov constitution`), read only.
`governance-tactical` turns a tactical meeting's outcomes into tasks in
the circle's task management tool and checks the tasks already linked
(`gov meetings show`), through whatever reaches that tool in the session,
after the user confirmed them; the app stays without an integration
(actions and projects are out of scope, decided 2026-11-14: no embedding
of the task management tool in the progress updates either).

## 9. Import from GlassFrog

Until the switchover `./manage.py import_glassfrog` imported the export
(section 1) and, nightly, today's state from GlassFrog's API; the importer
(`governance/glassfrog/`) is in the git history, removed after the
switchover, when the app became the source of truth. It imported:

1. Users (see section 2), with German as their language.
2. The structure of live circles; circles with only core roles became
   roles.
3. Proposals, tensions and meetings. Proposals adopted in GlassFrog keep
   their instructions with GlassFrog IDs (`Proposal.adopted_in_glassfrog`),
   they are history; open ones got the app's IDs. Those without a tension
   (most elections) are titled after all they change (`summarize()`:
   "Election: Facilitator, Secretary", "Baker: Name, Purpose").
4. The assignment history and the history since 2018 as audit rows of
   "GlassFrog" (`history/backfill.py`, whose format `audit.structure()`
   reads), continued without differences by the app's audit log
   (`structure_from_database()`).
5. Mentions as `@[Name](role:ID)`.

## 10. Constitution choices

Decided differently:

- **The deadline of async proposals** (`async_acceptance_days`, 5.3)
  changes a default process, so by 5.2.1 a policy setting it applies
  only in its own circle unless it says so. The app treats the anchor's
  setting as applying to all sub-circles (each may set its own), like
  our anchor's policy; its wording has to say so.

Deliberately not modelled:

- **The Circle Lead** stays as defined (1.4.5): no accountabilities or
  domains added through governance (they would apply to every
  sub-circle's Circle Lead). The documentation has to say so. Neither
  do Facilitator, Secretary and Circle Rep get any (1.3.5, 5.1.1 would
  allow it; decided 2026-11-07): their Role Leads would set the policies
  of such domains, and our data has none.
- **Delegating the Circle Lead's authority** to another role or process
  by policy (1.4.5, e.g. how a role is assigned, 1.4.1) is allowed by
  the constitution, but not implemented: no current use case (decided
  2026-11-09). Such a policy stays text; the Circle Leads (or the
  Secretary standing in) still record the assignments in the app.
- **Linked roles** (1.3.4): no demand in our data, much complexity.
- **Redirecting references** from outside the circle (1.4.4): an edge
  case, a proposal in the circle containing the reference does the same.
- **Relational agreements** (2.4), **asking for permission** to impact a
  domain or announcing spending (4.1.2, 4.1.3), **explaining individual
  initiative** (4.3): communication between people, in the chat or
  the task management tool.
- **Election policies** (5.1.1, 5.1.2): policies widening the
  candidates beyond the members, limiting them (e.g. no Circle Lead as
  Facilitator) or allowing several Circle Reps; the app always elects
  among the members and one Rep (confirmed 2026-11-09). Circle Leads may
  be elected Facilitator or Secretary, only not Circle Rep (5.1.1; 4.1
  excluded the Lead Link from Facilitator too, 5.0 doesn't).
- **Special governance meetings** (5.4): a meeting requested for a
  stated intent, limited to certain changes; the request goes into the
  calendar and the notes, the app doesn't limit what it adopts.
- **The anchor circle's own governance** (1.3.3): the constitution only
  lets the anchor change its purpose and clarify its accountabilities,
  by policy; here the board of directors decides, the app lets the
  anchor's governance change its definition directly, the audit log
  records it.
- **Guests of Circle Reps** (5.3, 5.4.1) don't propose or object
  themselves, the inviting Rep does for them.
- **Meetings ending by inactivity after midnight** record their steps
  (e.g. a circle turning back into a role) on the day they end; people
  end meetings explicitly.
- **Process breakdowns** (5.5): rare; the super-circle's Facilitator
  stands in, an admin assigns an additional Circle Lead, the declaration
  goes into the notes.

## Backlog

- **Non-core members of a role** (later, not yet): people taking part in
  a role's inner circle (its proposals and governance meetings) without
  holding the role; today its members are only its Role Leads (`members()`).
  Then revisit `can_add_items` (`meetings/access.py`): whoever holds an
  invited role adds items to an ad hoc tactical meeting, also when the
  caller unchecked them and when filling it without being assigned
  (1.4.2, 5.3.6, `filling()`); fine while holding the role is what counts
  (decided 2026-11-08, 2026-11-19).
- **Verification** (round of 2026-11-08; fixed: an unfilled Circle Rep
  invited the Circle Leads to ad hoc tactical meetings, a sub-circle
  listed its super-circle's regular tactical meetings; decided: the
  focus of elected roles stays unchangeable, a role's meetings include
  its circle's governance meetings, ad hoc meetings' outputs go to their
  attendees only, a circle's history shows today's roles and the moves
  of those which left; its unproven risks fixed too). Enough rounds
  for the switchover: more would still find bugs, but few that matter
  (decided 2026-11-08); a round when features combine in new ways.
  Round of 2026-11-19 (Circle Leads filling unfilled roles, who reports
  items; its bugs fixed, decided: an unfilled Secretary or Facilitator is
  the other one's first, also the settings, "conflicting" not for
  proposals' own problems, those filling a role without being assigned
  count like those assigned; its risks: a sub-circle with a Circle Rep
  but without Circle Lead was only the Rep's in the super-circle, fixed;
  inactive people keeping current assignments only happens outside the
  admin, which ends them, and they can't sign in or use tokens;
  `recheck_conflicts()` takes about 4 ms per open proposal, 0.2 s for 50,
  fine). Round of 2026-11-28 (tension inboxes; its bugs fixed: a tension
  whose captured proposal waits for the next meeting returned to the
  inbox too when its agenda item was removed; the mails about roles
  moved into a sub-circle and about members missed whoever fills an
  unfilled Secretary; decided: admins
  don't change or delete others' tensions (nor read private ones), those
  filling a Secretary or Facilitator without being assigned propose from
  it and have its rights (the Circle Leads not anymore), the backup
  went instead of including the tensions, a removed circle's or one turned back into a
  role passes its open tensions to the super-circle's inbox (also
  those of the proposals it withdraws), all done, also adding the same tension to an agenda twice at once
  (locked). Private tensions of people who left stay forever: nobody
  else sees them, not in meetings either (decided 2026-11-28).
  Round of 2026-11-28 on mentions, items, domain policies and the admin
  (its bugs fixed: an ambiguous longer name linked a shorter one, "@" in
  URLs, links and code, the notes in the mail at a meeting's end and
  `gov`'s texts showed the mention syntax; decided: roles a proposal adds
  are linked when adopting, earlier names stay plain, the history shows
  today's names, core roles' items are archived with them). Its risks,
  open: a mention resolved to the circle's role ("@Facilitator")
  kept pointing there when its text moved to another circle (now done:
  mentions of the old circle's core roles mention the new circle's,
  `instructions.follow_mentions()`, the history compares texts without
  the mentioned roles' IDs; decided 2026-11-29); ad hoc
  tactical meetings didn't resolve shared names (no circle; now through
  the invited roles and their circle if they're all in one,
  `Meeting.mention_scope()`, decided 2026-11-29); a running regular
  tactical meeting keeps the roles invited when it started (only a role
  added while it runs, by an async adoption or the circle's governance
  meeting at the same time, isn't invited: decided 2026-11-29, too rare
  to matter).
  Round of 2026-11-29 on time and the scheduled jobs (its bugs fixed: a
  Circle Rep's election corrected after midnight left the circle's role
  in the super-circle to the person corrected away for a day and a gap
  for the previous Rep, the API's `adopted_on` of proposals in meetings
  or decided, the tokens' times in UTC, a mail failing stopped the job,
  a meeting ended twice at once, an adoption while its meeting ended
  sent no mail, a role moved in by a meeting past midnight didn't list
  it; decided: late requests for a meeting count, removed from the
  agenda after the deadline is adopted, Mondays' reminders stay
  Mondays', deadlines across DST stay). A note for later features: the
  history's changes are recomputed from today (`update_today()`) and
  nightly from yesterday; a day's Role Leads come from the assignments'
  dates, so a feature changing the dates of assignments covering earlier
  days (e.g. backdating) recomputes from that day (`update_today(since=)`,
  like corrected elections). Nothing else does today: assignments end
  and are deleted on the current day only, the admin doesn't change them.
  Round of 2026-11-29 on proposals open at the same time (its bugs
  fixed: a form opened before an adoption undid it when saved, the API
  took changes without `original_value`, a published proposal removed
  from the agenda after a conflicting adoption stayed published, a
  circle turning back into a role at its meeting's end didn't recheck the
  open proposals; decided and done: role names unique in their circle,
  names updated when adopting, async adoption checks the proposer's role,
  removals list the roles archived inside). Its risks: saving and
  publishing proposals didn't take the structure's lock (now done,
  `Proposal.lock()`); a proposal's role moved into a
  sub-circle by another proposal couldn't be edited in it anymore (now
  done: open proposals changing only what moved follow it into the new
  circle when their proposer may propose there, `process.follow()`, the
  others keep it open to discard; decided 2026-11-29); a proposal withdrawn with its circle turning back into
  a role could be drafted again in that role (now refused,
  `Proposal.closed_with_circle`, not set on those withdrawn before;
  decided 2026-11-29) Measured again with following
  (2026-11-29): an adoption rechecks about 8 ms per open proposal (0.8 s
  for 100), each proposal following a move costs about 40 ms more (saving
  it checks it again), 2.7 s for 50 following and 50 others; fine at our
  size, no change.
  Round of 2026-11-29 on the history, the API and `gov` after
  restructuring (its bugs fixed: policies moving out of a circle were
  missing in its history, roles becoming circles or circles turning back
  by themselves didn't list the proposal, `gov` showed the mention syntax
  in domains, policies, a role's context, tensions, the search, links,
  notes and items, the API and `gov` didn't say a role or policy was
  archived, a role's structure "as of today" took the server's day, new
  accountabilities and domains could come before existing ones; decided
  and done: the history with sub-circles includes removed ones and those
  turned back, a circle's history lists other circles' proposals which
  changed its roles, a role lists the meetings of each circle it was in
  while it was there; decided: the history stays a day's net changes,
  A→B→A in a day shows nothing, the proposals show the steps; recording
  steps would need a transaction ID in the audit log, decided
  2026-11-05 and again 2026-11-29). No leaks of drafts or private
  tensions through the API or the history, read tokens don't write.
  Round of 2026-11-29 on elections and restructuring (its bugs fixed:
  the API and `gov` didn't say an election's role was archived since;
  decided and done: those an election replaced in a role removed before
  the meeting's end get its outputs; decided: a sub-circle's Circle Rep
  elected while an async proposal moves the sub-circle elsewhere is
  announced in the new super-circle when the meeting ends, "left" for the
  previous Rep who was never there and nothing for the old one, too rare
  to matter). Its risks, open: a role elected by policy which the meeting
  moves away can't be corrected in it anymore (`ElectionForm` offers the
  meeting's circle's roles); a role elected by policy turned into a circle
  in the same meeting announces neither the elected nor the replaced
  person (circle roles aren't in `role_leads_and_members()`); somebody
  elected who loses the role before the meeting ends was suspected to get
  "no longer" without ever "you got" (checked 2026-11-29: nothing, the
  meeting's net change, the replaced person "no longer"); the history showed a re-election and a
  removal of the same person on one day (now only the removal, the day's
  net change); `undo_election()` reopens
  replaced assignments without checking (no lasting effect today,
  `record_election()` ends them again).
  Round of 2026-11-29 on permissions after restructuring (its bugs fixed:
  drafts withdrawn with their circle became visible to everybody, now
  their proposer's only; the API and `gov` couldn't choose a draft's role,
  so a draft which followed its roles couldn't be published there;
  decided and done: a proposal taken on in a meeting goes back to its
  proposer when removed from the agenda). Its risks: "draft again"
  copied the circle and role also after the roles moved or the role
  ended (now it follows the roles like open drafts, `follow()`, and
  leaves the role to choose when the proposer doesn't hold it anymore);
  a proposer
  without a role in the circle couldn't comment on their own published or
  waiting proposal (now they answer, on the page and through the API);
  the super-circle's Circle Lead edits a sub-circle's metrics on the
  sub-circle's page too (checked, a test), adds them on the
  super-circle's like its roles' metrics.
  Round of 2026-11-29 on the decision-making process and the operational
  side over time (its bugs fixed: taking a proposal back, withdrawing it
  or adding it to the agenda while the last consent or the hourly task
  adopted it undid the adoption's status, now locked
  (`process.locked_status()`); a proposal taken back to its draft and
  brought into a meeting showed the abandoned round's responses
  (`Proposal.responses_since`); two people starting a circle's meeting at
  once got an error; the API's and `gov`'s tactical meetings included the
  ad hoc ones; decided and done: without deadline the hourly task adopts
  proposals everybody remaining consented to, attendees and those filling
  the invited roles take over ad hoc meetings; decided: `gov proposals
  open` lists one's own published proposals and those answered, open
  isn't waiting for an answer). An async proposal whose processing
  started in a meeting and which is removed from the agenda becomes its
  proposer's draft without a mail (only put on the agenda and removed, it
  continues with its deadline); decided and done 2026-11-29: those
  bringing others' async proposals work on a copy, the published one
  goes on (`Proposal.copied_from`), so only proposers bringing their own
  get them back as drafts. Its risks: `item_adopt` doesn't check that
  the proposal is in the meeting (no path puts others on a running
  agenda anymore: `expire_waiting()` and `follow()` skip them; left);
  comments landed on proposals adopted at the same moment (now refused);
  submitting "Start the meeting" twice for an ad hoc meeting started two
  (now the running one with the same roles); the API's meetings took a
  core role's ID as `circle_id` (now 404 like the page); an async
  proposal brought into a meeting which ends without processing it waits
  for the next one without its deadline (only its proposer's own now,
  who was there; left); the proposer's answers went to those who
  commented, not to those who requested a meeting with a concern (now
  to everybody who got the proposal, decided 2026-11-29); the secretary's text being autosaved is lost when an
  adoption in the super-circle closes the circle while its meeting runs
  (rare, left).
  Round of 2026-11-29 on the day's features combined (its bugs fixed:
  a copy adopted in a meeting and its original added the same
  accountabilities, domains or policies twice, now a conflict; a waiting
  proposal processed and amended in a meeting, removed from the agenda,
  went async with consents to the earlier version; a meeting ending with
  it on its agenda broke the paused deadline; a proposal waiting after a
  failed adoption could be pushed back to async by any member, with
  mails each time: now `Proposal.async_paused_at`, set by requests only,
  cleared on any agenda; decided and done: the original's page links its
  copies). Open: a copy made by somebody without a role in the circle
  (an admin who took over) is theirs without role, the meeting picks who
  takes it on (`SponsorForm`), removed it's their draft; requests of the
  old circle's members don't count after a waiting proposal follows its
  roles into another circle (the current members' rule), its earlier
  consents of members of both circles do.
  Round of 2026-11-29 on what pages, lists, the API, `gov`, mails and
  the help show of the day's states (its bugs fixed: a copy adopted
  async closed its original as adopted in a meeting; a copy left waiting
  when its meeting ended: the original said it was on an agenda and was
  copied again; concerns raised on the original didn't reach the
  meeting processing its copy; decided and done: the status filters
  follow the shown status, lists mark copies, the API's `my_response`
  includes waiting proposals, `gov` says what taking a request back did,
  the help's sentences on conflicts of waiting proposals and copies).
  Decided: the history and the roles' pages credit the copy's proposer,
  whoever brought it into the meeting, who argues from their point of
  view there; "waiting for your response" lists published proposals
  only, waiting ones one may still request a meeting on are in the
  proposals' list (2026-11-29).
  Round of 2026-11-29 on existing data and the scheduled jobs after
  migrations 0017 to 0020 (its bugs fixed: proposals taken back and
  brought into a meeting before showed the earlier round's responses,
  migration 0021; "waiting for your response" compared with
  `published_at`, which GlassFrog's published proposals may lack).
  Left: waiting proposals requested before the deploy can't be taken
  back (nothing recorded when the request stopped them); 0017 also reset
  the round of drafts brought into a meeting and removed without ever
  being published (their comments hidden, minor). The first runs after
  the deploy may have adopted old published proposals without deadline
  everybody consented to and marked old ones adding an existing text as
  conflicting (published ones back to their drafts, mailed): decided
  behaviour, and no proposals were in flight at the deploy.
  Round of 2026-12-02 (copies and the state machine, the meeting page in
  the browser, docs and translations, the same actions through pages, API
  and `gov`; its bugs fixed: a proposal left unprocessed on the agenda
  didn't follow its roles moved while the meeting ran, autosaving the
  notes reverted a step or the meeting's end changed meanwhile, saving a
  proposal's forms undid a status changed at the same moment (now
  locked), the API took proposals without tension, adding a proposal
  adopted or copied meanwhile was a 404 which htmx dropped, the admin
  showed others' private tensions and drafts, the "Move roles and
  policies" panel led out of the meeting, signed out the meeting's
  updates emptied the page and autosave didn't mark failing, the help's
  claims about the amber buttons, the API, private tensions, the modals
  and ad hoc meetings). Decided 2026-12-02 and done: the proposer brings
  their own proposal into a meeting also while somebody's copy of it
  waits; adopting a copy always closes its original (amended: back to its
  proposer's draft with the conflict mail, not while it's on a running
  agenda itself), drafting a copy again keeps `copied_from`; the "No
  meeting needed anymore" mail goes to who took the request back too;
  ad hoc tactical meetings' unprocessed items end with them; an action
  or a modal failing in the meeting (403, 404) reloads it with a message
  above the region, what was typed is lost; those running a meeting open
  links leading out of it in a new tab; deactivating somebody deletes
  their API tokens; the API and `gov` draft from an inbox tension
  (`--from-tension`), say which proposals are copies, and `gov` says when
  consenting took a request back; requesting a meeting is "wünschen" in
  German everywhere. Its risks, done (decided 2026-12-02): changed forms
  in a modal or the panel ask before leaving the page (links, shortcuts)
  or before another action in the meeting drops them; an ended meeting's
  open pages stop polling; a copy waiting for a meeting is withdrawn when
  its original is adopted or withdrawn (its copier gets a mail); a copy
  isn't brought onto an agenda its original is on.
  Round of 2026-12-03 on the mails' HTML (its bugs fixed: the HTML
  linked drafts again for everybody (the text only for the proposer),
  the mail about a proposal following roles moved by a meeting said
  "None" was adopted, texts without Markdown (`plain`) were escaped
  twice in the HTML and the pages' snippets and showed entities in the
  text, the HTML said German for everybody, a space before the colon in
  the changes, the help still said plain text only, a copy withdrawn
  with its original's withdrawn draft linked it; decided and done:
  images in texts are links in mails, nothing loads by itself; a
  proposal's title is its first line without Markdown everywhere; no
  heading for changes without any; whoever stands in for an unfilled
  Secretary is told so in the mail about members, as Facilitator or
  Circle Lead, not that they fill the role). Its risks, checked: titles
  without Markdown cost about 0.2 ms each, 10 ms for a page of 50; drafts
  lose their meeting, so the meeting's mail never lists one; every mail
  is rendered with odd data (`notifications/test_odd_data.py`), which
  found names and titles longer than their field being a server error of
  the API (now a problem of the proposal). Gmail (web and mobile) shows
  the mails well (checked 2026-12-03); Outlook not looked at.
  Round of 2026-12-04 on tactical meetings over time and on permissions
  and security across all endpoints (its bugs fixed: the form removing a
  circle didn't escape its name in its help texts, names and titles with
  line breaks (from the API) broke the mails with them in their subject,
  signing out worked by GET, signing in with Google took other
  parameters of the query and failed; decided and done: a reopened item
  stays on the agenda with its decided proposal or outcome, items of
  guests and people deactivated meanwhile go into the inbox without
  owner at a meeting's end, the secretary's). Checked fine: CSRF of the
  API with a session, read tokens, `?next=` and htmx redirects, Markdown
  without HTML and `javascript:` links, private drafts and tensions in
  the meeting and the API, every meeting action's `can_run`. Its risks,
  open: `Meeting.progress_links()` includes archived circles' links
  for ad hoc meetings started before the removal (left, decided
  2026-12-04); `/cli-login/` posts a
  write token to any local port once confirmed (intended, the page
  warns). Done: tactical items' links are valid links or none (the
  URLField, not only `http(s)://`, not cut to fit), tensions' titles are
  as long as agenda items' labels (500), which went back into the inbox
  cut to 200, the domain policies' views only take policies for the
  role's domains (others need governance, only constructed data had
  them) (decided 2026-12-04).
  Round of 2026-12-04 on people and assignments over time and the views
  reading the structure (its bugs fixed: the history left out who got a
  role the day it was added (recomputed, history migration 0005),
  deactivating somebody in the admin didn't end a Circle Rep's
  assignment who then led the circle (inactive people don't lead, the
  roles end before saving), the mail about members told its recipient
  they changed them; decided and done: a removed role's Role Leads lose
  it with it in the history, a sub-circle with a Circle Rep but no
  Circle Lead lists the Circle Leads above next to the Rep). Its risks,
  done: the people search took queries per person found (about 10 s
  for 50, now the same for all), a role elected by policy turned into a
  circle kept "elected until", the help on the proposals' sub-circles
  and on the mail about one's roles. Left: a person's earlier roles list
  a circle's role next to its Circle Lead or Rep role, like the current
  ones. Done too: the circle browser agrees with the pages on who leads
  a sub-circle (decided 2026-12-04); a focus changed by removing and assigning somebody again the
  same day is in the history, nothing with the same focus (decided
  2026-12-04).
  Round of 2026-12-05 on metrics and checklist items, the exports, the
  search, the anchor circle and ordering, over restructuring (its bugs
  fixed: the Markdown export left out the Circle Leads leading a
  sub-circle from above without Circle Lead or Rep, a core role's page
  as of a day showed no purpose, items' descriptions showed the mention
  syntax on the role's page, in the meeting and the search, notes and
  items moved with their role kept mentioning the old circle's core
  roles; decided and done: "@Name" typed in strategies, notes and items
  becomes a mention too, the API's and `gov`'s earlier names include the
  renames in the tool, the search shows the core roles' purpose, the
  export lists core roles first and says which domain a policy
  regulates, ordering waits for adoptions (the structure's lock), the
  API's circle items are its page's; decided: the search finds roles by
  their current name only). Left: tactical meetings, ended ones too,
  show the current items of the invited roles; an item moved to another
  role keeps its position there. Done: policies' and notes' texts are
  block quotes in the export, their headings stay inside them (decided
  2026-12-05).
  Round of 2026-12-07 on GlassFrog's data over time and the exports (its
  bugs fixed: imported proposals without proposer showed "None" in the
  meeting's list of others' proposals; decided and done: GlassFrog's
  links, notes, metrics and checklist items get audit rows (history
  migration 0006), so changing or deleting them is a change, not an
  addition; a circle turning back into a role loses its strategy (roles
  migration 0009); GlassFrog's tactical meetings without a circle aren't
  ad hoc ones; the API and `gov` say which proposals were adopted in
  GlassFrog; conflicting proposals without a proposer signing in are
  withdrawn, not nobody's draft). Checked fine: GlassFrog's proposals'
  pages and lists after moves, the backfill's IDs into the app's audit
  rows, the JSON and Markdown exports agree. Its risks, open: saving a
  role's settings links "@Name" in an imported strategy left unresolved
  to a role created since; adopted proposals without `decided_at` among
  the history's days (fine alone, untested mixed); other ways back to a
  draft (removed from an agenda, following roles) don't check for a
  proposer signing in yet (checked in the next round: removal didn't,
  fixed; following needs the proposer's roles, fine).
  Round of 2026-12-07 on `gov`, its skills and the help (its bugs fixed:
  the history was a server error with an adopted proposal without
  `decided_at` next to others, the review and tactical skills and the
  help said `gov login` without the access it requires, changing a draft
  through the API could undo a status changed at the same moment (now
  locked like the forms), the mails' help listed wrong triggers and
  recipients, the tactical meeting's steps and smaller claims; decided
  and done: a proposal removed from an agenda isn't the draft of somebody
  who can't sign in anymore, it's withdrawn or stays with whoever took it
  on, without a mail, like the other proposals withdrawn for that; the
  API's roles mentioned in outcomes list those leading a sub-circle from
  above next to its Rep; `gov me` lists the sub-circles nobody leads,
  which the Circle Leads propose from; decided: saving a circle's
  settings or an item links "@Name" in its texts against today's roles,
  also when the text didn't change). Left: the members' overview calls
  its hollow dot "Circle Leads" also for the Facilitator or Secretary
  standing in (5.3.6); `gov proposals consent` says "Responded" when
  taking a request back withdrew the proposal; publishing or updating a
  draft changed meanwhile answers a plain 404 or "Only the proposer
  changes a draft".
  Round of 2026-12-08 on the governance meeting over time (adoptions in
  sequence moving, renaming, converting and removing the same roles,
  elections next to them) and its German side (its bugs fixed: a copy
  adopted unchanged went back to its original's proposer as amended when
  "@Name" in it had become a mention of a role added since, the mails
  said "Turned into a circle changed", election items were stored in the
  language of whoever started the meeting with the role's name then (now
  `AgendaItem.role`, meetings migration 0012); decided and done: election
  items don't offer capturing a proposal, show the election's form beside
  the agenda while processed and are completed by recording it (the
  meeting's updates wait for a changed election form), those running
  the meeting add elections not due (yet) to the agenda, the Elections
  card only lists those recorded (corrected by adding the election again), a proposal discarded after
  somebody took it on is drafted again by who proposed it before too,
  adopting failing in the meeting lists the proposal's conflicts next to
  the proposer's missing role; decided: tensions left in a role's own
  tactical meeting stay the role's, seen by their owner and its next
  meeting, not by the API). Checked fine: the catalog has no untranslated
  texts but the constitution's. Its risks: "Capture a proposal"
  sent twice at the same moment created two proposals (now the item is
  locked); every viewer's update of the meeting page every 5 seconds
  tried the current proposal twice (`problems()`, `consequences()`):
  measured 2026-12-08 with 40 roles and 13 changes, 210–250 ms and 175
  queries per update, three quarters of it the two; now once
  (`dry_run()`).
  Round of 2026-12-08 on the elections beside the agenda over time (its
  bugs fixed: an election item whose role was moved, removed or turned
  into a circle meanwhile pointed to a "Record the election" button
  which isn't there (now it says so, "Done" closes it), migration 0012
  took a role archived before the meeting over the one with that name
  then (0013 corrects it), capturing a proposal or adding to the agenda
  twice at the same moment did it twice (now locked); decided and done:
  a recorded election is corrected by adding it again, not by
  reopening its item (elections can always be held again), its form
  starts from the result recorded; the API's agenda items have
  `is_election` and `role_id`, `gov`'s text shows the label like
  before; "Done" on an election item recorded nothing and looked held,
  now it isn't offered, decided). Left: an election item of a role archived in the
  meeting reads "Election: Name" without saying so; a role elected by
  policy which the meeting moves away or turns into a circle isn't
  elected in it anymore (like before).
  Round of 2026-12-08 on meetings of related circles running at the same
  time (its bugs fixed: policies added to or moved into a circle waiting
  for its meeting's end to turn back were archived then without a word
  (now the proposals say so, decided: a warning, the meeting may still
  add a role), changing or deleting a tension while it was added to an
  agenda put it back into the inbox (now locked); decided and done: the
  meeting page's updates try the current proposal once (measured: 210–250
  ms and 175 queries an update with 40 roles, three quarters of it the
  two tries), a proposal following its roles doesn't point to the old
  circle's ended meeting, a meeting ended by its circle's removal or
  turning back says so in its outputs, also without any). Checked fine:
  removals and turning back while the meetings run, elections in both
  ended in either order, async adoptions and the hourly task in between.
  Left: dry runs write inside GET requests' transactions, two viewers'
  updates of the same proposal wait for each other (rolled back, short;
  a deadlock between two proposals' dry runs would drop one update,
  which the page ignores); a Circle Rep corrected in the sub-circle after
  the super-circle elected the person to one of its roles keeps that role.
  Round of 2026-12-09 on domains and their policies over restructuring
  (its bug fixed: a domain policy's title with a line break, posted by
  hand, was saved and nobody got its mails; decided and done: the
  policies a proposal archives with domains, roles and circles are
  listed as removed once adopted, and those who got their changes get
  the adoption's mail; decided: a role turned into a circle keeps its
  domain policies as the circle's, changed by its governance and mailed
  to its members, without `links/domain` for new ones; mentions in
  policies kept when a circle turns back into a role, or when a role
  becomes a circle, aren't re-pointed). Checked fine: a role with domain
  policies turned into a circle and back, permissions after assignments
  and moves, the instructions refusing a circle's changes of a role's
  domain policies, `structure_on()` agreeing with the database. Its
  risks: a policy's own page doesn't show a
  proposal archiving it with its domain (the role's page does, like
  for roles inside a removed circle; decided 2026-12-09: left). Checked
  again: a direct change can't make an open proposal conflict (no
  proposal changes a role's domain policies, its own inner ones neither,
  they have that problem from the start), a circle's policy and a role's
  domain policy sharing a title aren't duplicates (different roles).
  Done: renaming a policy or moving it into a circle with one of the
  same title is refused like adding one (decided 2026-12-09).
  Done: the API and `gov` say which adopted proposals were direct
  changes (`is_direct`, like `adopted_in_glassfrog`).
  Round of 2026-12-09 on the newest features combined (direct domain
  policies, election items, copies, tensions; its bugs fixed: moving a
  circle's last role out withdrew the open proposals about it with the
  circle instead of letting them follow it, also those left on its
  meeting's agenda when the meeting turned it back (decided 2026-12-09:
  they follow first, those whose proposer can't propose there are
  withdrawn), a tension drafted into a proposal stayed behind when the
  proposal followed its roles, and deleting the draft put it into the
  old circle's inbox, also when that circle was removed meanwhile, where
  nobody saw it (decided 2026-12-09: it follows its proposal), drafting
  a proposal from a tension while it was added to an agenda did both,
  sent twice it made two drafts (now locked, refused once it left the
  inbox), a role's domain policies could share a title when changed
  directly (refused like in proposals); decided and done: a direct
  change's page and its row in the lists say "Changed directly" too,
  "changed by" instead of the proposer; decided: removing a circle's
  domain policy through its governance mails the super-circle and its
  sub-circles (`domain_policies_archived()`), more than changing it.
  Its risks: the outcome of tactical meetings' items, posted by hand in
  a governance meeting, completed proposals and elections unprocessed
  (now refused); a meeting removing a domain and then moving its role
  into a sub-circle mailed the archived domain policies to the
  sub-circle only, not to the circle's other sub-circles which got their
  changes (now the circle before the meeting's later moves,
  `circle_moved_from()`); the API's proposals had no role filter, so
  `gov` didn't list a role's direct changes by the role (now `role_id`,
  `gov proposals --role`, like the page's "Changing" filter).
  Round of 2026-12-09 on the scheduled jobs over time (its bug fixed: a
  copy on a running agenda whose original was adopted or withdrawn
  meanwhile, e.g. by the hourly task, kept waiting after the meeting
  ended, now withdrawn then with its mail; decided and done: an original
  withdrawn by the housekeeping because nobody would see its draft
  (expiring, conflicting, removed from an agenda) leaves its copies to
  their copiers, `transition(keep_copies=True)`, also those on a
  running agenda when the meeting ends, `Proposal.orphaned`; adopted
  unchanged, it closes such an original too, decided 2026-12-10), a copy adopted
  unchanged closes its original also when it went back to its draft
  meanwhile (e.g. expired), a proposal somebody took on in a meeting
  goes back to who proposed it also when left unprocessed at the
  meeting's end or expiring, like removed from the agenda
  (`process.given_back()`), the three months of waiting start again when
  a proposal follows its roles into another circle or is removed from a
  running agenda. Its risks, open: `standing_in(day=)` falls back to
  today's Circle Leads (only used with today); accepted: the roles for
  mentions' autocompletion are loaded once per page, a running meeting
  doesn't suggest those added or renamed meanwhile (pages are reloaded
  often, "@Name" typed becomes a mention when saved anyway).
  Round of 2026-12-09 on the meeting page in the browser (its bugs fixed:
  an update moving to the next item while the secretary typed its
  outcome kept the text in the next item's form, which saved it there
  (the fields' IDs are per item, morphing kept them), a changed form the
  server refused didn't ask anymore before being lost, confirming a
  modal in the meeting (which reloads it) and other actions with a
  changed election form didn't ask about the panel's or the election's
  changes, an update failing (5xx, e.g. while deploying) reloaded every
  viewer's page as changed meanwhile (now ignored, the next one comes),
  adopting failing because the proposer lost the role said so only in a
  message gone with the next update (now with the problems); decided and
  done: the shortcuts don't apply while typing in a field, Ctrl-H and
  Ctrl-O edit text on Macs and left the page with what was typed). Its
  risks, open: a refused or signed-out reordering on a role's page keeps
  the new order on screen without saying it wasn't saved; cancelling
  the question when dragging the agenda with changes in the panel keeps
  the dragged order until the next update; the session ending while the
  panel or a modal is open loses what was typed (like 403 and 404,
  decided 2026-12-02).
  Round of 2026-12-10 on people leaving and joining over time (its bugs
  fixed: the tension of a proposal whose proposer can't sign in anymore
  went back into the inbox also when a meeting discarded the proposal or
  adopted its copy, a private one of a draft withdrawn with its circle
  became public; members could make a former member's tension private,
  hidden from everybody for good; a copy left on a running agenda was
  withdrawn at the meeting's end although its original was only
  withdrawn by the housekeeping (`Proposal.orphaned`); decided and done:
  the secretary puts tensions of people who left the circle or were
  deactivated on the agenda, like those without owner). Decided
  2026-12-10, left: a proposal waiting for a meeting keeps waiting when
  the only member who requested one leaves (their concern goes to the
  meeting); deactivated people's published proposals stay published
  (adopting them async fails their role, they wait for a meeting, where
  somebody takes them on or discards them), a public tension drafted
  into a deactivated person's draft stays hidden with the draft. Its
  risk: an async proposal brought by its proposer, taken on by somebody
  else before being processed and removed from the agenda went back
  published to its proposer without role, which never passed (fixed in
  the next round).
  Round of 2026-12-10 on the side effects of the status changes across
  their callers (its bugs fixed: that proposal is now its proposer's
  draft, they choose a role (decided 2026-12-10); the meeting's outputs
  listed an original adopted as its copy as withdrawn; the mail about a
  copy withdrawn said its original was withdrawn when it was adopted as
  another copy; decided and done: removed from the agenda unprocessed, a
  proposal everybody else consented to is adopted at once like when the
  requests are taken back, a copy adopted unchanged closes an orphaned
  original too; the transitions' table and the help's claims about
  copies on one agenda). Decided 2026-12-10, left: removed unprocessed
  while it stays with whoever took it on (its proposer can't sign in
  anymore), an async proposal goes on published under their name with
  its round so far. Left: a draft brought into a meeting by somebody who
  can't sign in anymore and removed is withdrawn publicly (it was on the
  agenda). Its risks, open: `agenda_remove()`'s branch
  keeping a proposal waiting saved without `locked_status()` (both lock
  now, see the next round); `close_circles()` withdrawing an original before
  its waiting copy in the same circle would withdraw the copy as a copy
  (mail, not `closed_with_circle`), only in that order, which the
  proposals' ordering (newest first) avoided (now copies first
  explicitly, 2026-12-11).
  Round of 2026-12-11 on the API and `gov` as a second door into what
  pages, a running meeting and the scheduled jobs do (its bugs fixed: a
  request for a meeting taken back while an adoption moved the
  proposal's role into a sub-circle left it published there with the old
  circle's round, `follow()` now reads the status under the lock; saving,
  publishing or consenting to a proposal, or adopting another, while an
  adoption made it follow its roles or conflict deadlocked, one of them
  failed (now everything locking proposals, tensions, agenda items or
  meetings takes the structure's lock first, `lock_structure()`, decided
  2026-12-11: writes to proposals one after the other); a proposal
  removed from the agenda while the other person running the meeting
  adopted it lost its meeting and waited again, adopted (now "changed
  meanwhile"); a waiting proposal added to a running agenda while the
  daily task expired it became a draft on the agenda (now checked again
  under the lock); decided and done: the API's proposals have
  `meeting_id` and `meeting_is_running`, `gov proposals show` says when
  the secretary amends one in a running meeting; the API and `gov` move
  metrics and checklist items within their circle only, like the pages
  offer, not into another circle).
  Round of 2026-12-11 on the history combined with the newer features
  (its bugs fixed: two updates of the history at the same moment, e.g.
  two requests' `update_today()`, wrote today's changes twice, now one
  after the other, `lock_history()`; decided and done: a policy's past
  moves along with it into another circle like a role's, the circle it
  left shows its move only (`of_roles()`), a circle turned back into a
  role lists the proposals of its own governance). Decided 2026-12-11:
  a circle turning back when the hourly task ends its meeting (nobody
  closed it) does so in the history on the task's day, possibly after
  the proposal's; closing the meeting turns it back at once. Checked
  fine: copies and direct changes credited, async adoptions' local days,
  no drafts or private tensions in the history.
  Round of 2026-12-13 on tactical meetings, tensions, metrics, the help
  and the mails (its bugs fixed: a tension captured into a proposal in a
  meeting stayed tied to its agenda item, so it never came back when the
  proposal let go of it (its draft deleted, withdrawn for its proposer or
  with its circle); items typed in a meeting lost their owners when its
  circle was removed while it ran; tensions added from the inbox while
  the meeting ended landed on its ended agenda for good; the help on the
  updates' earlier outcomes; decided and done: items with an outcome or a
  link are processed when the meeting ends, also without "Done", not
  back in the inbox). Decided 2026-12-13: a running tactical meeting
  keeps a circle emptied from above from turning back until it ends,
  like a governance meeting (it's hardly different from an ad hoc
  meeting of those roles). Checked fine: `docs/mails.md` against the
  mails, the English and German help in step. Its risks were all bugs
  (fixed in the next round).
  Round of 2026-12-13 on pages trusting the request and checks made
  before the structure's lock (its bugs fixed: the actions in a meeting
  checked it ran before waiting for the lock, so a meeting ending
  meanwhile got a discard withdrawing its proposal unmailed, a proposal
  captured on it, notes and items changed after its outputs; the
  proposer withdrew a waiting proposal put on a running agenda
  meanwhile; a meeting started in a circle removed meanwhile kept running
  in the archived circle; a tension left in a role's own meeting
  couldn't be edited; the role page's `?circle=` moved checklist items
  into any circle; decided and done: a discard in a meeting ended
  meanwhile is refused, the proposal waits; a meeting ended by its
  circle's removal mails its outputs to the members until then; items
  of governance meetings aren't reopened, their decisions are applied
  and the next items start from them, elections are added again).
  Checked fine: the forms' choices and the IDs the other POST views
  take are limited to what their pages offer. Decided 2026-12-14, left:
  `agenda_tensions()` builds the inbox with `can_run()` before the
  lock, somebody whose secretary role was just taken over could still
  add attendees' tensions in that moment.
  Round of 2026-12-14 on
  membership read after removals and checks before the lock in the API
  and the jobs (its bugs fixed: those assigned the day their circle was
  removed while its meeting ran missed its outputs and their items lost
  their owner, now the members until then include the removal's ended
  Role Leads (decided 2026-12-14); the hourly task ended a meeting which
  became active while it waited, its adoption then never mailed; an
  async adoption applied the version it had loaded, also when its
  proposer had published it again meanwhile (now read again under the
  lock and checked still due, which also covers the last consent racing
  a member joining); a member of the old circle took back a request
  after the proposal followed its roles meanwhile (decided 2026-12-14:
  refused like afterwards, "Only the circle's members respond."); a
  tension or a draft added to a circle removed meanwhile, from the pages
  and the API; the mail about a proposal following its roles missed the
  old circle's members when it turned back into a role). Checked fine:
  the help and the skills on today's changes. Its risks, open: items,
  links and notes added to or moved onto a role archived at that moment
  stay on it (pages and API, no lock); `members_changed` about a circle
  turned back by its super-circle's proposal goes to the Role Leads of
  the role it became.
  Round of 2026-12-14 on the proposals' instructions (its bugs fixed: a
  role renamed and moved in one proposal, or a policy retitled and moved,
  wasn't checked for its name where it ended up (the applier kept the
  first copy it loaded, now one instance per object); mentions of the old
  circle's core roles came back in a moved role's texts the proposal set
  when linking a role it adds, now they follow at the end, whatever the
  order (decided 2026-12-14); a proposal following its roles conflicted
  with the texts it changes when they mentioned a core role, now its
  values follow too; problems showed the mentions' syntax; turning a
  circle back and then moving its roles out on the pages could never be
  adopted (the turning back goes after the moves now, `normalize()`); the
  API took a new key added twice, names with spaces around them and a
  move's `from` naming something else; adopted, a new role made a circle
  read as two changes, a new role moved kept `n1` in `from` and read as a
  raw path before). Decided 2026-12-14 and done: an accountability or
  domain changed to a text its role already has is a problem like adding
  it. Decided 2026-12-14: removing or moving a role or policy changed
  meanwhile isn't a conflict (only `test` checks it's still there). Left:
  instructions after adding something new skip the governance and
  archived checks for it (harmless within one proposal); policies added
  before the first role making a role a circle are refused through the
  API, after it accepted, and the pages don't add one in that proposal.
  Round of 2026-12-17 on identity over time (names and things reused or
  coming back; its bugs fixed: mentions of a circle's core roles in roles
  moved out of it didn't follow when the same adoption removed the
  circle or turned it back, a proposal following them conflicted; notes,
  links and items could be added to a role removed while the request
  waited). Decided 2026-12-17: mentions of archived roles are marked
  "archived"; a text a proposal sets mentioning a role it removes and adds
  again under the same name keeps pointing at the archived one (a rule
  for it was added and reverted, too rare). The round ended in a
  simplification (decided 2026-12-17, worse is better, see `AGENTS.md`):
  mails go to the circle's recipients, those whose roles change get "Your
  roles" from every source (proposals and elections at once, no stored
  `ended_role_leads`, no undoing elections for the net result), no
  recipients of their own for moves into sub-circles, archived domain
  policies, proposals following their roles (the proposer only) or
  requests taken back (not the Secretary). Rough edges accepted: two
  mails (the proposal's and "Your roles"), a corrected election mails
  twice, members absent from a meeting whose circle turns back or is
  removed get "Your roles" but not the outputs, someone assigned the
  day their circle is removed loses their items' ownership. Done
  2026-12-17: a role turned into a circle or back stays its Role Leads',
  "Your roles" names only the core roles they get or lose ("Circle Lead
  (Cook)", "no longer Circle Lead (Bakery)"), not the role as lost or
  new (`announce()` leaves out roles which are circles afterwards). Done
  2026-12-17: copies of async proposals
  are independent proposals, as if typed again (no `copied_from`,
  `closed_by_copy`, `orphaned`, shown status, `adopted_as` or the mails
  about originals adopted as a copy and copies withdrawn; the copy's
  tension ends with "Copied from #123: title", in the language of who
  copied it; `transition(keep_copies=)` is `release=`). Rough edges
  accepted: a copy adopted sends its published original back to its
  proposer's draft with the conflict mail ("Conflict", not "Adopted"),
  the proposer withdraws it; an original whose changes don't overlap
  the amended copy's anymore goes on and is adopted at its deadline;
  the other one waiting for a meeting (copy or original) is only marked
  conflicting until a meeting discards it or it expires, nobody gets a
  mail; the original stays on offer for agendas, it can be copied twice
  (also by a double click) or be on one agenda with its copy, the second
  one conflicts once the first is adopted; concerns raised on the
  original aren't shown with the copy (the note links it); a policy
  without title both add is added twice (`check_duplicates()` compares
  titles); originals closed by their copy before show withdrawn and
  offer "Draft again" (whose draft conflicts at once).
  Round of 2026-12-17 on that simplification (no bugs counting; done:
  the help and the spec still named the removed recipients and the
  adoption's mail in meetings, a role turned into a circle or back was
  announced as lost or new). Left: past meetings' outputs may list an
  original closed by its copy as withdrawn next to the copy, copies made
  before have no "Copied from"; `announce()` reads the members of every
  circle below the one adopting twice (not measured, fine at our size).
  Round of 2026-12-18 on the simplification combined with the older
  features over time (elections and corrections, deactivation,
  following, circles closing, expiring, the hourly task, the API and
  `gov`): no bugs; done: `transition(skip_locked=)`, unused since copies
  are independent, went. Left: an original withdrawn for a proposer who
  can't sign in anymore after its copy was adopted puts its tension back
  into the inbox although the copy resolved it (deleting the original's
  conflicting draft does too; the members delete it; decided
  2026-12-18); a copy's note
  quotes "@Cook (archived)", which saving links to a newer role named
  Cook; a Circle Rep of a circle turning back gets "no longer" for the
  circle's role and for Circle Rep (both true); Role Leads of roles in
  sub-circles a proposal removes get "Your roles" only, not the
  adoption's mail (`docs/mails.md` doesn't say so); a meeting running
  at the deploy of proposals migration 0023 didn't tell those losing
  roles it removed (once, likely none).
  Round of 2026-12-20 on what the earlier rounds touched least (search,
  exports, people and assignments, domain policies with copies and
  moves, the circle browser, the admin, migrations 0023 and 0024; a
  crawl of every page and API endpoint after about 40 test classes found
  no errors; its bugs fixed: a role's or circle's settings saved while
  an adoption changed the role wrote the whole row back, a removed role
  came back unarchived, now locked like the strategy; saving one's
  settings undid an admin's deactivation at the same moment, now only
  the form's fields). Left: correcting an election after the replaced
  person holds the role again fails (see `undo_election()` above, an
  unlikely sequence of settings in one meeting); a role elected by policy keeps the flag while it's a circle, where it
  has no effect, and is elected again when turned back ("election due",
  right: the policy still applies; decided 2026-12-20).
  Round of 2026-12-21 on lost updates beyond roles, policies,
  assignments and people (every save of proposals, meetings, agenda
  items, tensions, elections, items, notes, responses and the API's
  changes) and the scheduled jobs with running meetings: no bugs; done
  (rough edges, simple to fix): publishing checks the draft as saved
  after the lock (a version saved in another tab left the old one's
  roles listed), taking over as secretary and moving agenda items wait
  for changes running at the same moment. Left: an ad hoc tactical
  meeting may invite a role archived at that moment (like
  `progress_links()`); the daily `recheck_conflicts()` may mark a draft
  saved in that second conflicting again (only shown, rechecked the next
  night); `follow()` and `back_to_async()` rely on their callers loading
  the proposal under the lock (they all do).
  Round of 2026-12-22 on features combined at random (132 runs of 60
  actions each through the pages and jobs, with invariants checked after
  each; no failures) and by reading (its bug fixed: a proposal adding an
  accountability or domain and removing it again, only possible through
  the API or `gov`, had no problems but couldn't be adopted, which kept
  the hourly task from adopting those after it; decided and done: the
  hourly task carries on after one failing unexpectedly; decided: admins
  can read drafts in the admin's audit log, accepted). Server errors for
  odd requests, storing nothing, fixed too: a role as of 9999-12-31, NUL
  characters in the API's texts (now 400), an impossible date in an API
  draft's `assignment/until`. Not run: requests at the same moment,
  the history over several days (the audit trigger has the database's
  clock).
- **Circle Leads as the circle's role** (idea, 2026-12-17, not yet): no
  assignments of the Circle Lead core role, the Role Leads of a circle's
  role in the super-circle are its Circle Leads (assigned there by the
  super-circle's Circle Leads), the Rep added when reading like the
  Circle Leads above (`role_leads()`, `assignments_on()`). Removes the
  copy kept in sync (`sync_circle_role_leads()`,
  `undo_circle_role_leads()`, the history's `without_following()`, the
  copying in `Applier.convert()`, most of `announce()`'s filter of
  circles' roles), about 100 lines, adds back about 40–50 and a
  migration merging the assignments, the history recomputed and checked
  against past days; about 100 places in the tests assign the Circle
  Lead role. Held off: a small net removal, the risk in the history over
  existing data. Revisit when the sync causes another bug (it did twice:
  a Circle Rep corrected after midnight, roles turned into circles and
  back announced as lost and new).
- **Elections of circles by policy** (5.2, low priority, 2026-12-20:
  we have no such policy): a super-circle's policy may make a
  sub-circle's role elected, whoever is elected is its Circle Lead.
  `Role.is_elected` ignores the flag for circles, the settings of a
  circle don't offer it (they're the circle's own, the flag is the
  super-circle Secretary's); recording the election would have to go
  through `sync_circle_role_leads()`, simpler after "Circle Leads as the
  circle's role".
- **Published interpretations** (4.2.1): the Secretary's rulings, binding
  for the circle and its sub-circles, shown on the circle page. Postponed,
  we never had the case.
- **Pushing updates to the meeting page** (SSE or WebSockets; idea,
  held off 2026-12-21): the page merges its region every 5 seconds while
  idle, negligible for a few meetings a week. Pushing needs ASGI (granian
  has it), async views, `LISTEN/NOTIFY` or a broker, no buffering in the
  ingress, reconnects and more end-to-end tests, and doesn't prevent
  requests writing at the same moment (the locks do). If 5 seconds feel
  slow, poll more often while somebody is in the meeting.
- **Django Tasks** for jobs which belong to a moment, not a schedule:
  ending a meeting when its inactivity runs out (instead of the hourly
  `end_inactive_meetings`), sending mails outside the request.
- **Tensions piling up** in the inboxes: only collapsed after three
  months for now; expiring them (e.g. into their owners' drafts, like
  proposals waiting for a meeting) or deleting them when it becomes a
  problem (decided 2026-11-25).
