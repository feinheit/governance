# Proposals

Governance only changes through proposals. A proposal is a **draft**,
**published** (async), **waiting for a meeting**, **adopted** or
**withdrawn**:

![States of proposals](proposal-states.svg)

A tension turned into a proposal in a meeting starts out waiting.
Removed from a meeting's agenda, a proposal goes back to where it was,
except a published one the meeting processed already: that one becomes
a draft. Somebody else bringing your published proposal into a meeting
works on a copy, a proposal of its own: yours stays published, and
conflicts once the copy is adopted, like with any other change. While the copy waits for a meeting, you still bring
yours into one, e.g. after editing it. Once the requests for a meeting
are taken back, a waiting proposal is published again (see "Publishing
async" below). Removing a circle or role withdraws its open proposals, drafts
too (those stay visible only to you).

## Capturing a tension and drafting changes

"New proposal" on the circle's page. Choose the role the tension comes
from and describe it: what's missing, an example, how the proposal helps.
Then you add the changes; the draft waits on your page until you publish
it. A tension you only want to note, without a proposal yet, goes into
the circle's inbox, private if only you should see it (see
[meetings](meetings.md)); "Draft a proposal" makes a draft of it.

Under "Propose changes" you add, change or remove roles and policies,
move them into a sub-circle (also deeper down) or out of one into the
circle (the sub-circle's Secretary and Circle Leads get the mail about
it; policies regulating a domain stay with it), or turn a role into a
circle and back. The
draft shows everything as a comparison (in changed texts the removed
words in red, the added ones in green), together with what adopting it
would cause or why it can't be adopted like this. The changes are
grouped by role and policy: the pencil next to the name opens the role
or policy in the proposal with all its changes, the trash can discards
them all (after asking). In a role's form each new accountability and
domain has a field of its own, "Add another accountability" adds one;
"Remove" below an existing one removes it.

Adding roles inside a role makes it a circle; its Role Leads propose that
themselves. Policies come only after that: a role sets the policies for
its domains on its page. A circle without roles of its own turns back into a role when
the proposal is adopted, or, when it lost its last roles while its own
meeting runs, when that meeting ends (after its closing round), unless
the meeting adds a role; its policies are archived unless the same
proposal moves them up (the draft says so, like proposals adding
policies to it before its meeting ends), its strategy goes (the history keeps it). A circle removed or turned back into a role takes its open
proposals with it (they're withdrawn), a removed circle's running
meeting ends; so does a removed role with the proposals for inside it.
Removing a domain, a role or a circle archives their policies, the
proposal lists them (once adopted as removed, in its mail too), like the roles inside removed roles and circles
(also those added after drafting). Names of roles are unique within their circle: a
proposal adding, renaming or moving a role into a circle which already
has a role of that name can't be adopted. Roles which shared a name
before stay until one is renamed; the circle's page tells its Secretary
and Circle Leads. The same goes for the titles of a circle's policies:
adding, renaming or moving one into a circle which already has a policy
of that title is refused, and for a role's accountabilities and domains:
adding one or changing it to a text the role already has.

The core roles (Circle Lead, Facilitator, Secretary, Circle Rep) stay as
the constitution defines them: proposals don't add accountabilities or
domains to them. A policy may transfer authority of the Circle Leads to
another role or process (e.g. how a role is assigned); the tool doesn't
enforce such policies, the Circle Leads (or the Secretary) still record
the assignments.

Drafts are private until you publish them or bring them to a meeting.

## Publishing async

"Publish (async)" sends the proposal by mail to the circle's members (as
long as you still hold the role the tension comes from; if you don't
anymore when it would be adopted, it waits for a meeting).
Until the deadline the circle sets (if a policy sets one), they respond:

- **no objection**, without a text (it's only counted)
- **question or comment**: you get a mail and answer it; your answer
  goes by mail to the circle's members.
- **discuss in a meeting**, if needed with the concern. The proposal then
  waits for the next governance meeting; you and the circle's Secretary
  get a mail. Until it's on a meeting's agenda, others request a meeting
  too (one each), don't rely on somebody else's request. Changed your
  mind? "no objection" takes your request back; once nobody's remains,
  it's async again, and the time it waited doesn't count against its
  deadline. Everybody gets a mail then.

When everybody else has no objection, the proposal is adopted right away,
otherwise within an hour after the deadline ("to be adopted on"); without
a deadline only when everybody consented. Somebody leaving the circle doesn't make it pass
earlier: it waits for the deadline; without one, it's adopted within an
hour once everybody remaining consented.
Objections don't exist async, they're tested in the meeting: async is for
uncontroversial changes.

Consents are only counted ("3 of 7", of the current members), requests
for a meeting not even that: nobody relies on others' requests.
Questions and concerns show their author.

Published proposals can't be changed: "Back to the draft" (the circle
starts over afterwards) or "Withdraw". Both tell the circle's members by
mail. While its meeting runs, the secretary discards it there instead.

## Conflicts

When a proposal adopted meanwhile (async or in a meeting) changes what an
open proposal changes too, e.g. the same accountability, or adds what
it adds too (an accountability or domain with the same text, a policy
with the same title), the open one can't be adopted like this anymore. Lists and its page mark it as
**conflict**, its page says why. A published one goes back to your draft
right away, and the circle's members get a mail: open the role or policy
in the proposal, the form shows both versions to merge, and publish it
again (the circle starts over). One waiting for a meeting stays there,
the secretary merges it in the meeting; when the requests for the
meeting are taken back, it's your draft again like a published one.
When whoever proposed it can't sign in anymore, or one from GlassFrog
has no proposer, it's withdrawn instead: nobody would see the draft. A role's own changes of the
policies for its domains are found the next night.

A form open while a change is adopted doesn't undo it when saved: what
you left as it was takes the new version, accountabilities and domains
added meanwhile stay, and what you changed differently comes back to
merge before it's saved.

When a proposal moves roles or policies into another circle (or out of a
sub-circle), the open proposals changing only those follow them there,
if their proposer may propose in that circle (from the same role if it's
there; else you choose one of yours when publishing, with `gov`
`proposals update ID --role ROLE_ID`, one waiting for a
meeting comes from one of them): a draft stays a draft, a
published one becomes the proposer's draft again (the new circle's
members respond once it's published again), one waiting for a meeting
waits for the new circle's. One on the agenda of a running meeting
follows once it's removed from the agenda or the meeting ends
without processing it. Otherwise the proposal is a
conflict: its changes of what moved away can still be opened and
discarded. When a circle loses its last role like this and turns back
into a role, the proposals following that role go along first, the
others are withdrawn with the circle.

## Waiting for a meeting

A proposal waiting for a meeting (asked for, or left waiting by a meeting
with "Done") goes back to your draft after three months, counted from when
it started waiting, from the end of the last meeting it was on, from its
removal from a running meeting's agenda or from following its roles into
another circle; you get
a mail. Not while a meeting has it on its agenda. Bring it to a meeting,
publish it again or delete it.

## Without a proposal

- **Policies of a domain**: whoever holds a role with a domain sets its
  policies on the role's page ("Policy" on the domain's line). The tool
  records the change as an adopted proposal and sends a mail. The policies
  move with the role; removing the domain, the role or its circle removes
  them too. Proposals of the circle don't change them, they may remove the
  domain.
- **Spelling** goes through governance: the secretary corrects it in a
  governance meeting.
