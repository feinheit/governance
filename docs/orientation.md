# Finding your way

You sign in with your Google account, provided you're recorded as an
active person. Everybody signed in sees everything except others' drafts and private
tensions.

## Navigation

- **Organization**: the anchor circle, from which everything can be
  reached.
- **Circles**: the circle browser shows the circles inside each other. A
  click zooms into a circle, a second one opens its page; the background
  or Escape zooms out again. "My roles" highlights your roles (also those you fill without being assigned). Below is
  the same structure as a list.
- **Your name** (top right) opens a menu: your page, settings, "API
  tokens", "Call a tactical meeting", **People** (everybody with their
  roles), **Mail addresses**, Help, for admins "Administration" (the
  Django admin) and signing out. On wide screens **People** is also in the navigation.
- **Proposals**: all proposals, filtered by status, circle ("With
  sub-circles" also those inside it) and the role they change.
- **History**: what changed when; for a circle with its roles ("With
  sub-circles" also what's inside them, also sub-circles removed since) or for a role, on request with
  the assignments and with links, notes, metrics and checklists. The pages of
  circles and roles link theirs.
- **Search** finds people (by name, short name and mail address, with their circles),
  roles, accountabilities, domains, policies, links (by title and
  description), notes (by title and text), checklist items and metrics
  containing all the words entered. A link's description
  may list keywords, e.g. for a section of the handbook. "Archived and
  inactive too" also finds archived roles (with their texts, links,
  notes, checklist items and metrics), archived policies and inactive
  people, after the current ones and marked.

**Mail addresses** lists the addresses of everybody holding a role, of
all Circle Leads, Facilitators, Secretaries and Circle Reps (for
unfilled Facilitators and Secretaries who stands in: the Secretary or
Facilitator, else the Circle Leads) and of each circle's members, to
copy into a mail ("Copy") or to write to them ("New mail"). A circle's
menu "…" and its roles link its members' addresses.

## Keyboard shortcuts

| Shortcut | |
| --- | --- |
| <kbd>Alt-H</kbd> | Start page: your page |
| <kbd>Alt-O</kbd> | Organization |
| <kbd>Alt-Q</kbd> | Into the search field |

Hovering over a link with the mouse shows its shortcut. They don't
apply while you type in a field (on Macs, where they're Ctrl, Ctrl-H and
Ctrl-O edit the text there).

## Circles, roles and people

A **circle** shows its purpose, strategy, domains, accountabilities, its
policies, its core roles and meetings, open proposals, checklists and
metrics, links, notes, the history and its roles with their Role Leads (who
fills a role, constitution 1.1; a circle's Role Leads are the Circle
Leads inside it, 1.4). Elected roles whose term ends within 14 days or
which nobody holds (not the Circle Rep, which may stay unfilled) are
marked "election due", here and on the person
pages of who holds them.
"Members" in the menu "…" shows who fills which of the circle's roles,
a column per member (a hollow dot where the Circle Leads hold a role
nobody holds), then, on the right in gray under "Others", everybody who isn't a
member.
The Circle Leads assign, also people outside the circle, edit the focus
and remove right in the table: hovering over or tapping a cell shows the
buttons.

A **role** shows its purpose, domains, accountabilities, its policies,
who holds it (with focus and term, the Circle Leads assign and remove
here), checklists, metrics, links and notes. Anybody drags the domains,
accountabilities, links and notes into another order by their handles, which isn't a
change of governance. A domain with policies links to
them ("2 policies"), which opens them; the policies card is there only
when the role has policies of its own. "Domains and policies affecting
this role" in the menu "…" shows what applies to it from outside: the
domains and policies of its circles and the domains of their roles, from
the outermost circle down. Its meetings, those of its circle and those it was invited to (see [Meetings](meetings.md)), are in the menu "…".
Roles without anybody assigned are filled by the Circle Leads, except the
Circle Rep; a Circle Lead without anybody by those of the circle above,
who are also listed for the sub-circle next to its Circle Rep;
the Secretary by the Facilitator and the other way round, only without
either of them by the Circle Leads (constitution 5.3.6). Whoever fills a
role proposes from it, and filling the Secretary gives its rights.
The pages list them with "As Circle Lead" ("As Facilitator", "As
Secretary"; the role's, its circle's,
the circle browser, your page, assigning, calling a tactical meeting,
the Markdown export).

**Your page**, the start page, shows your roles (also those without anybody assigned, which
you fill, marked "As Circle Lead" or the like), your drafts and tensions, proposals
waiting for your response, your meetings and your settings: name, short
name (in the menu at the top), language (German or English) and mails.
"Settings" in the menu with your name changes them in one form; the
mail address is only shown, you sign in with it.

Running meetings you attend are shown at the top of every page.

## Looking back

Every role and circle has a history: the proposals that changed it, with
the tension and a comparison, and what changed without a proposal (e.g.
in GlassFrog; a role's policies for its domains as "Changed directly",
and by whom, also on the change's page and in the proposals' lists).
Roles and policies moved into another circle take their history along,
the circle they left shows the move. The role's page shows the latest of it and its former
names. "Show as of" shows the structure on an
earlier day, back to 2018.

## Texts

Texts are simple Markdown (`**bold**`, lists with `-`, links). With `@`
you mention a role: the field suggests names, the link always shows the
role's current name, "archived" after it when the role is archived. A
role's whole name typed after `@` becomes a link
when saving too; when several roles have the name (like Facilitator),
the one of the circle (of the proposal, tension, meeting or role; a
circle's own for its strategy, notes and items). Roles a
proposal adds or renames become links when it's adopted; its texts
mentioning a role it removes mention the role of that name it adds in
the circle instead, without one it can't be adopted. Not in code
(`` `@Name` ``) and links.

Short forms (strategy, metrics, checklist items, links, notes, policies of a
domain, settings, assigning, a Role Lead's focus and removing them, the
tension of a draft, tensions in the inbox, API tokens, a meeting's
attendees and "From the inbox") and confirmations (starting, taking over
and ending a meeting, those on a proposal's page) open above the page.
Once you've changed something in one, leaving the page (also with a
shortcut) asks first, like other actions in a meeting while you change
its proposal. Escape closes them; once something has
been entered, only when pressed twice.

## Mails

You get mails about what happens in the circles you hold a role in, and
about your roles and proposals; in your settings you can choose mails
about everything in all circles. [Mails](mails.md) lists which mails go
to whom.

## API

For scripts and other tools: under "API tokens" (in the menu of your name) you create a token (read only,
or read and write, valid until 30 days after its last use); "Delete" there
revokes it immediately. The API reads the structure,
proposals and meetings, creates, publishes and answers proposals, and
manages tensions in the inboxes and the links, notes, metrics and
checklist items of roles and circles; its documentation is at `/api/docs`.

The command line tool `gov` uses the API and gets its token by itself
(`gov login --read` or `--write`, confirmed in the browser). It shows circles, roles,
proposals (`gov proposals --role ID` those changing a role, also its
direct changes) and meetings, searches, prepares, publishes and answers
proposals (`gov proposals publish`, `consent`, `request-meeting`,
`comment`) and manages tensions, links, notes, metrics and checklist
items (`gov tensions`, `gov links`, `gov notes`, `gov metrics`, `gov
checklist`); how to install it, and the Claude Code skills
coming with it, is on the "API tokens" page. `gov logout` revokes the
token `gov` uses on this computer, `gov tokens` lists your tokens and
`gov tokens delete ID` revokes them.
