"""The async process of proposals, see section 3 of SPEC.md

A published proposal is adopted when every circle member consented, or by
the hourly task when its deadline passed without an objection or a request
for a meeting. Objections and requests move it to the next governance
meeting, like a conflict found when adopting it at the deadline. Waiting
for a meeting three months, it goes back to its proposer's draft.
"""

import datetime as dt
import re
from functools import partial

from django.db import transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_lazy

from governance.notifications import mails
from governance.proposals.instructions import (
    NEW_KEY,
    ProposalError,
    adopt,
    mentions_follower,
    problems,
    subject_of,
)
from governance.proposals.models import Proposal, Response
from governance.proposals.transitions import (
    OPEN,
    locked_status,
    transition,
)
from governance.roles.constitution import LEAD
from governance.roles.models import Policy, Role
from governance.roles.permissions import is_member, members, proposer_roles


def affected(proposal):
    """The existing roles and policies the instructions refer to"""
    ids = {"roles": set(), "policies": set()}
    for instruction in proposal.instructions:
        for text in [instruction["path"], instruction.get("from", "")]:
            for kind, pk in re.findall(r"/(roles|policies|circles)/(\d+)", text):
                ids["roles" if kind == "circles" else kind].add(int(pk))
    return Role.objects.filter(pk__in=ids["roles"]), Policy.objects.filter(
        pk__in=ids["policies"]
    )


def check_role(proposal):
    """The tension of one of the proposer's roles (5.3.1), still now"""
    if proposal.role is None:
        raise ProposalError([
            _("Choose the role of the proposer the tension comes from.")
        ])
    if (
        proposal.role_id == proposal.circle_id
        and Role.objects.filter(pk=proposal.circle_id, is_circle=True).exists()
    ):
        # From inside a role which became a circle meanwhile, e.g. by an
        # earlier proposal of the meeting: its Role Leads are its Circle Leads
        proposal.circle.refresh_from_db()
        if lead := proposal.circle.roles.active().filter(core_role=LEAD).first():
            proposal.role = lead
            proposal.save(update_fields=["role"])
    roles = proposer_roles(proposal.proposer, proposal.circle)
    if not roles.filter(pk=proposal.role_id).exists():
        raise ProposalError([
            _(
                "%(user)s doesn't hold %(role)s in %(circle)s anymore: choose another role."
            )
            % {
                "user": proposal.proposer,
                "role": proposal.role,
                "circle": proposal.circle,
            }
        ])


@transaction.atomic
def publish(proposal):
    if proposal.status != Proposal.DRAFT or not proposal.has_changes:
        raise ProposalError([_("Only drafts with changes can be published.")])
    # After adoptions running at the same moment, checked against their
    # result
    proposal.lock()
    # Also drafts imported from GlassFrog, which have no role
    check_role(proposal)
    if found := problems(proposal):
        raise ProposalError(found)
    now = timezone.now()
    # Without a period set by policy only when everybody consented (5.3)
    days = proposal.circle.effective_async_acceptance_days()
    if not transition(
        proposal,
        Proposal.PUBLISHED,
        from_={Proposal.DRAFT},
        published_at=now,
        responses_since=now,
        deadline=None if days is None else now + dt.timedelta(days=days),
    ):
        raise ProposalError([_("Only drafts with changes can be published.")])
    if everybody_consented(proposal):
        # Nobody else to ask, e.g. a role's only Role Lead adding roles inside
        try_adopting(proposal)
        return proposal
    transaction.on_commit(partial(mails.proposal_published, proposal))
    return proposal


def current_responses(proposal):
    """Responses since the latest publication: a proposal taken back to its
    draft and published again starts over"""
    responses = proposal.responses.all()
    if proposal.responses_since:
        responses = responses.filter(created_at__gte=proposal.responses_since)
    return responses


def waiting_for(user):
    """Published proposals of the user's circles without their consent or
    request in the current round (like ``current_responses()``: all of them
    without its start, e.g. from GlassFrog), the nearest deadline first"""
    responded = (
        Response.objects
        .filter(proposal=OuterRef("pk"), user=user)
        .filter(
            Q(proposal__responses_since=None)
            | Q(created_at__gte=OuterRef("responses_since"))
        )
        .exclude(kind=Response.COMMENT)
    )
    return [
        proposal
        for proposal in Proposal.objects
        .filter(status=Proposal.PUBLISHED)
        .exclude(proposer=user)
        .exclude(Exists(responded))
        .select_related("circle", "proposer")
        .order_by("deadline", "pk")
        # Also inside a role one holds and sub-circles led from above
        if is_member(user, proposal.circle)
    ]


def response_summary(proposal):
    """What the proposal page and the API show of the responses: who
    consented, requested a meeting or didn't respond yet isn't shown, only
    counted; questions and concerns have their author, because they are
    answered and integrated with them"""
    others = set(
        members(proposal.circle)
        .exclude(pk=proposal.proposer_id)
        .values_list("pk", flat=True)
    )
    # Not those of people who left the circle since
    found = [r for r in positions(proposal).values() if r.user_id in others]
    return {
        "responses": current_responses(proposal)
        .filter(
            Q(kind=Response.COMMENT)
            # Concerns, and objections raised async before, not those taken
            # back
            | Q(pk__in=[r.pk for r in requests(proposal)]) & ~Q(text="")
        )
        .select_related("user"),
        "consents": sum(1 for r in found if r.kind == Response.CONSENT),
        "others": len(others),
    }


def positions(proposal):
    """The latest consent, request or objection of every member"""
    result = {}
    for response in current_responses(proposal).exclude(kind=Response.COMMENT):
        result[response.user_id] = response
    return result


def everybody_consented(proposal):
    consented = {
        user_id
        for user_id, response in positions(proposal).items()
        if response.kind == Response.CONSENT
    }
    others = set(members(proposal.circle).values_list("pk", flat=True)) - {
        proposal.proposer_id
    }
    return others <= consented


def to_meeting(proposal):
    """Only while it's published: not one adopted meanwhile (try_adopting()
    failing because another request adopted it)"""
    return transition(proposal, Proposal.IN_MEETING, from_={Proposal.PUBLISHED})


@transaction.atomic
def respond(proposal, user, kind, text=""):
    """Records the response, adopts or moves the proposal if it decides"""
    # Locked, with its status in the database (two last consents at once);
    # comments also while it waits for a meeting
    status = locked_status(proposal)
    # Its circle read again: following its roles into another circle
    # meanwhile, only that circle's members respond (decided 2026-12-14)
    proposal.circle = Role.objects.get(
        pk=Proposal.objects.values_list("circle", flat=True).get(pk=proposal.pk)
    )
    if user.pk != proposal.proposer_id and not is_member(user, proposal.circle):
        raise ProposalError([_("Only the circle's members respond.")])
    taking_back = status == Proposal.IN_MEETING and kind == Response.CONSENT
    if kind == Response.OBJECTION:
        # Objections are tested by the facilitator, so they're raised in the
        # meeting: async, members request a meeting with their concern
        raise ProposalError([_("Request a meeting to object.")])
    if user.pk == proposal.proposer_id and kind != Response.COMMENT:
        # The proposer only answers questions
        raise ProposalError([_("You don't respond to your own proposal.")])
    if kind not in response_kinds(proposal, user):
        raise ProposalError([_("The proposal isn't open for responses anymore.")])
    response = Response.objects.create(
        proposal=proposal, user=user, kind=kind, text=text
    )
    transaction.on_commit(partial(mails.response_given, response))
    if taking_back:
        back_to_async(proposal)
    elif kind in {Response.MEETING, Response.OBJECTION} and to_meeting(proposal):
        # A request stopped the async period (not a failed adoption)
        proposal.async_paused_at = proposal.waiting_since
        Proposal.objects.filter(pk=proposal.pk).update(
            async_paused_at=proposal.async_paused_at
        )
    elif kind == Response.CONSENT and everybody_consented(proposal):
        try_adopting(proposal)
    return response


def response_kinds(proposal, user):
    """How the user may respond (circle members, the views check it):
    published, consent, request a meeting or comment, the proposer only
    comments; waiting for a meeting, comments, and while it isn't on an
    agenda yet others request a meeting too and who requested one takes it
    back with a consent (decided 2026-11-29). With its status and meeting in
    the database (``respond()`` locked it)."""
    status, paused = Proposal.objects.values_list("status", "async_paused_at").get(
        pk=proposal.pk
    )
    if status == Proposal.PUBLISHED:
        if user.pk == proposal.proposer_id:
            return [Response.COMMENT]
        return [Response.COMMENT, Response.CONSENT, Response.MEETING]
    if status != Proposal.IN_MEETING:
        return []
    kinds = [Response.COMMENT]
    if paused is None or user.pk == proposal.proposer_id:
        # Not stopped by a request, or on an agenda since
        return kinds
    position = positions(proposal).get(user.pk)
    if position is not None and position.kind == Response.MEETING:
        kinds.append(Response.CONSENT)
    else:
        kinds.append(Response.MEETING)
    return kinds


def requests(proposal):
    """The requests for a meeting and objections raised async before, not
    those taken back since"""
    return [
        response
        for response in positions(proposal).values()
        if response.kind in {Response.MEETING, Response.OBJECTION}
    ]


def standing_requests(proposal):
    """The current members' requests (``requests()``)"""
    others = set(members(proposal.circle).values_list("pk", flat=True))
    return [response for response in requests(proposal) if response.user_id in others]


def back_to_async(proposal):
    """No request for a meeting remains: published again, adopted like
    before (at once when everybody consented, else by the hourly task after
    its deadline)"""
    if standing_requests(proposal):
        return
    # The time it waited doesn't count: the period continues where the
    # first request stopped it (decided 2026-11-29)
    locked_status(proposal)
    paused = Proposal.objects.values_list("async_paused_at", flat=True).get(
        pk=proposal.pk
    )
    if paused is None:
        return
    deadline = proposal.deadline
    if deadline and paused < deadline:
        deadline = timezone.now() + (deadline - paused)
    # A change adopted while it waited conflicts with it: its proposer's
    # draft, like a published one at the adoption (transition())
    if (
        not transition(
            proposal, Proposal.PUBLISHED, from_={Proposal.IN_MEETING}, deadline=deadline
        )
        or proposal.status != Proposal.PUBLISHED
    ):
        return
    transaction.on_commit(partial(mails.proposal_back_to_async, proposal))
    if everybody_consented(proposal):
        try_adopting(proposal)


def try_adopting(proposal):
    """Adopts the proposal, or moves it to a meeting if it conflicts now;
    not one which left the async process meanwhile (brought into a meeting,
    taken back to its draft)"""
    try:
        with transaction.atomic():
            if not adopt_published(proposal):
                return False
    except ProposalError as exc:
        # Those who got it learn why it didn't pass async
        problems = exc.problems
        if to_meeting(proposal):
            transaction.on_commit(
                partial(mails.proposal_to_meeting, proposal, problems)
            )
        return False
    return True


def adopt_published(proposal):
    if locked_status(proposal) != Proposal.PUBLISHED:
        return False
    # Read again under the lock: taken back, changed and published again
    # meanwhile, its new round decides, adopted in the version it is now
    proposal.refresh_from_db()
    if not (
        (proposal.deadline and proposal.deadline <= timezone.now())
        or everybody_consented(proposal)
    ):
        return False
    # Like publishing and adopting in a meeting: the proposer may have left
    # the role since (decided 2026-11-29); not those imported from
    # GlassFrog, without role
    if proposal.glassfrog_id is None:
        check_role(proposal)
    adopt(proposal)
    return True


@transaction.atomic
def back_to_draft(proposal):
    """The proposer takes a published proposal back to change it"""
    if not transition(proposal, Proposal.DRAFT, from_={Proposal.PUBLISHED}):
        raise ProposalError([_("Only published proposals go back to their draft.")])
    transaction.on_commit(partial(mails.proposal_back_to_draft, proposal))


def close_original(original, copy):
    """The copy was adopted with the same changes in a meeting: the original,
    still published or waiting, or back in its draft (e.g. expired, decided
    2026-12-09), is adopted as it, shown as adopted and withdrawn so that
    only the copy counts (``Proposal.closed_by_copy``); those who got it
    learn it; also one withdrawn by the housekeeping meanwhile, whose copy
    carried it on (``orphaned``, decided 2026-12-10)"""
    if transition(
        original,
        Proposal.WITHDRAWN,
        from_={Proposal.DRAFT, Proposal.PUBLISHED, Proposal.IN_MEETING},
        # Locked after the structure: one being adopted async at the same
        # moment (its row, then the structure) would deadlock; skipped, its
        # adoption finds the conflict
        skip_locked=True,
        closed_by_copy=True,
    ) or Proposal.objects.filter(
        pk=original.pk,
        status=Proposal.WITHDRAWN,
        orphaned=True,
        closed_by_copy=False,
    ).update(closed_by_copy=True):
        original.refresh_from_db()
        transaction.on_commit(partial(mails.proposal_adopted_as, original, copy))


def return_original(original, copy):
    """The copy was adopted amended in a meeting: the original, still
    published or waiting, goes back to its proposer's draft, also when
    their changes don't overlap (decided 2026-12-02); not while it's on a
    running meeting's agenda itself (the meeting sees both)"""
    if original.meeting_id and original.meeting.is_running:
        return
    if nobody_sees_draft(original):
        transition(
            original,
            Proposal.WITHDRAWN,
            from_={Proposal.PUBLISHED, Proposal.IN_MEETING},
            skip_locked=True,
        )
        return
    if transition(
        original,
        Proposal.DRAFT,
        from_={Proposal.PUBLISHED, Proposal.IN_MEETING},
        skip_locked=True,  # Like close_original()
    ):
        problems = [gettext_lazy("A copy of it was adopted amended in a meeting.")]
        transaction.on_commit(
            partial(mails.proposal_conflicting, original, problems, copy)
        )


def withdraw_copies(original):
    """Its original adopted or withdrawn: its copies waiting for a meeting
    have nothing left to do, they're withdrawn and their copiers learn it
    (decided 2026-12-02); not one on a running meeting's agenda (the
    meeting sees the conflict)"""
    copies = (
        original.copies
        .filter(status=Proposal.IN_MEETING)
        .exclude(meeting__isnull=False, meeting__ended_at=None)
        .select_related("circle", "proposer")
    )
    for copy in copies:
        # Locked after the original: skipped when another request holds it
        if transition(
            copy, Proposal.WITHDRAWN, from_={Proposal.IN_MEETING}, skip_locked=True
        ):
            transaction.on_commit(partial(mails.copy_withdrawn, copy, original))


def given_back(proposal):
    """The fields giving a proposal somebody took on in a meeting back to
    who proposed it, who chooses a role (decided 2026-11-29): removed from
    the agenda, left unprocessed when the meeting ends or expiring (decided
    2026-12-09); it stays with whoever took it on when they can't sign in
    anymore (decided 2026-12-07)"""
    if not proposal.taken_on_from_id:
        return {}
    original = proposal.taken_on_from
    if not original.is_active:
        return {"taken_on_from": None}
    return {"proposer": original, "taken_on_from": None, "role": None}


def nobody_sees_draft(proposal):
    """Without a proposer (from GlassFrog) or one not signing in anymore:
    instead of going back to their draft, open proposals are withdrawn"""
    return proposal.proposer is None or not proposal.proposer.is_active


def release_tension(proposal):
    """Withdrawn by the housekeeping because nobody would see its draft
    (``transition(keep_copies=True)``, a published or waiting proposal):
    its tension goes back into the inbox of its circle, without owner once
    they left (the members change or delete it, ``meetings.tensions.left()``,
    decided 2026-12-10)"""
    from governance.meetings.models import Tension

    for tension in Tension.objects.filter(proposal=proposal).select_related(
        "circle", "owner"
    ):
        tension.proposal = None
        if tension.owner and not is_member(tension.owner, tension.circle):
            # Published with the proposal anyway
            tension.owner, tension.is_private = None, False
        tension.save(update_fields=["proposal", "owner", "is_private"])


def can_draft_again(proposal):
    """Withdrawn, not with its circle (its changes were about the circle's
    inside, decided 2026-11-29), not adopted as its copy"""
    return (
        proposal.status == Proposal.WITHDRAWN
        and not proposal.closed_with_circle
        and not proposal.closed_by_copy
        and not proposal.circle.archived_on
    )


def may_draft_again(proposal, user):
    """Its proposer, also who proposed it before somebody took it on in a
    meeting (decided 2026-12-08)"""
    return can_draft_again(proposal) and user.pk in {
        proposal.proposer_id,
        proposal.taken_on_from_id,
    }


def draft_again(proposal, proposer=None):
    """A new draft of a withdrawn proposal for its proposer (or ``proposer``,
    ``may_draft_again()``), e.g. one the meeting discarded"""
    if not can_draft_again(proposal):
        raise ProposalError([_("Only withdrawn proposals are drafted again.")])
    draft = Proposal.objects.create(
        circle=proposal.circle,
        proposer=proposer or proposal.proposer,
        role=proposal.role,
        tension=proposal.tension,
        instructions=proposal.instructions,
        names=proposal.names,
        created_at=timezone.now(),
        # Still a copy of somebody else's proposal: adopted, it closes it
        # (decided 2026-12-02)
        copied_from=proposal.copied_from,
    )
    # Into the circle its roles moved to, like open drafts; its role only
    # while the proposer may still propose from it there, else they choose
    # one when publishing
    follow(draft)
    if (
        draft.role_id
        and draft.proposer
        and not proposer_roles(draft.proposer, draft.circle).filter(pk=draft.role_id)
    ):
        draft.role = None
        draft.save(update_fields=["role"])
    return draft


def withdraw(proposal, *, with_circle=False, keep_copies=False):
    """Withdrawn, from any open status (with its circle or role, discarded
    in the meeting, by its proposer)"""
    return transition(
        proposal,
        Proposal.WITHDRAWN,
        from_=OPEN,
        keep_copies=keep_copies,
        closed_with_circle=with_circle,
    )


@transaction.atomic
def retract(proposal):
    """The proposer withdraws a published proposal or one waiting for a
    meeting; everybody learns where it went, also those who consented"""
    if not transition(
        proposal,
        Proposal.WITHDRAWN,
        from_={Proposal.PUBLISHED, Proposal.IN_MEETING},
        closed_with_circle=False,
    ):
        raise ProposalError([_("The proposal isn't open anymore.")])
    transaction.on_commit(partial(mails.proposal_retracted, proposal))


def governing_circle(subject):
    """The pk of the circle governing an existing role or policy
    (``roles/123``), ``None`` for new or archived ones and the policies of
    roles for their domains"""
    kind, _sep, key = (subject or "").partition("/")
    if NEW_KEY.fullmatch(key) or not key.isdigit():
        return None
    if kind == "roles":
        role = Role.objects.active().filter(pk=key).first()
        return role and (role.circle_id or role.pk)
    policy = Policy.objects.active().filter(pk=key).select_related("role").first()
    return policy and policy.role.is_circle and policy.role_id or None


def follow_target(proposal):
    """The circle now governing everything the proposal changes, if another
    one and the proposer may propose there, with a role to propose from
    (the proposal's own if it's there too, else their first)"""
    if proposal.proposer_id is None or any(
        instruction["op"] == "move" or "/supporting_circle" in instruction["path"]
        for instruction in proposal.instructions
    ):
        # Moves and conversions are about the circle's own structure
        return None
    owners = {
        governing_circle(subject_of(instruction["path"]))
        for instruction in proposal.instructions
    }
    if len(owners) != 1 or None in owners or proposal.circle_id in owners:
        return None
    target = Role.objects.active().filter(pk=owners.pop(), is_circle=True).first()
    if target is None:
        return None
    roles = proposer_roles(proposal.proposer, target)
    role = (
        roles.filter(pk=proposal.role_id).first()
        or roles.order_by("-core_role", "name").last()
    )
    return role and (target, role)


def follow(proposal, adopted=None, knew=None):
    """The proposal follows the roles and policies it changes into the
    circle they were moved to (decided 2026-11-29): a draft as it is, a
    published one as its proposer's draft (the new circle starts over),
    one waiting for a meeting waits for the new circle's; not one on a
    running meeting's agenda (removed from it or left there when the
    meeting ends, it follows); ``knew``: ``{circle pk: [user pks]}``, who
    knew it in the circles it leaves, read before the adoption turned them
    back into roles"""

    def may_follow():
        return proposal.status in {
            Proposal.DRAFT,
            Proposal.PUBLISHED,
            Proposal.IN_MEETING,
        } and not (proposal.meeting_id and proposal.meeting.is_running)

    if not may_follow() or (found := follow_target(proposal)) is None:
        return False
    # Locked, as it is now: e.g. a request for a meeting taken back
    # meanwhile published it again, it follows as a draft
    locked_status(proposal)
    proposal.refresh_from_db(fields=["meeting"])
    if not may_follow():
        return False
    old, was = proposal.circle, proposal.status
    target, role = found
    if role.pk != proposal.role_id and was in {Proposal.DRAFT, Proposal.PUBLISHED}:
        # Its role stayed behind: the proposer chooses one of theirs when
        # publishing it (decided 2026-11-29); one waiting for a meeting
        # comes from one of them, the secretary may change it there
        role = None
    # Mentions of the old circle's core roles too, like the roles' texts
    # did (instructions.follow_mentions()), else they'd conflict
    follow_text = mentions_follower(old, target)
    instructions = [
        instruction
        | {
            key: follow_text(instruction[key])
            for key in ["value", "original_value"]
            if isinstance(instruction.get(key), str)
        }
        for instruction in proposal.instructions
    ]
    fields = {
        "circle": target,
        "role": role,
        "conflicting": False,
        "instructions": instructions,
    }
    if was == Proposal.PUBLISHED:
        # The new circle starts over
        if not transition(
            proposal, Proposal.DRAFT, from_={Proposal.PUBLISHED}, **fields
        ):
            return False
    else:
        # Waiting for a meeting of the new circle, not pointing to the old
        # circle's ended one (decided 2026-12-08), which gets three months
        # for it (decided 2026-12-09)
        fields["meeting"] = None
        if was == Proposal.IN_MEETING:
            fields["waiting_since"] = timezone.now()
        for field, value in fields.items():
            setattr(proposal, field, value)
        proposal.save(update_fields=list(fields))
    # Its tension too: deleting the draft leaves it in the inbox of the
    # circle it's in now, not in one which may be removed meanwhile
    # (decided 2026-12-09)
    from governance.meetings.models import Tension

    Tension.objects.filter(proposal=proposal).update(circle=target)
    if was != Proposal.DRAFT:
        # Those who knew it learn where it went
        users = (knew or {}).get(old.pk)
        if users is None:
            users = list(mails.recipients(old).values_list("pk", flat=True))
        transaction.on_commit(
            partial(mails.proposal_followed, proposal, old, adopted, users)
        )
    return True


def follow_moves(circles, adopted, knew=None):
    """After adopting ``adopted``, which moved roles or policies out of the
    ``circles``: their open proposals changing only those follow them
    (``knew``: see ``follow()``)"""
    for proposal in (
        Proposal.objects
        .filter(
            circle__in=circles,
            status__in=[Proposal.DRAFT, Proposal.PUBLISHED, Proposal.IN_MEETING],
        )
        .exclude(pk=adopted.pk)
        .exclude(instructions=[])
        .select_related("circle", "proposer", "meeting")
    ):
        follow(proposal, adopted, knew)


def recheck_conflicts(adopted=None, only=None):
    """After adopting a proposal (and daily, also for changes outside
    proposals, e.g. a role's policies for its domains): the open proposals which can't be adopted
    like this anymore, but could when last saved (``had_problems``), are marked as conflicting (lists and pages show it,
    decided 2026-11-13), published ones go back to their proposer's draft
    right away (their consents were to a proposal which can't pass) and
    the circle learns why, withdrawn without anybody to see the draft; saving them merged with the current structure
    clears it (``Proposal.save()``); ``only`` the given proposals, e.g.
    one back in the async process after leaving a meeting's agenda"""
    open_proposals = (
        Proposal.objects
        .filter(status__in=[Proposal.DRAFT, Proposal.PUBLISHED, Proposal.IN_MEETING])
        .exclude(instructions=[])
        .select_related("circle", "proposer")
    )
    if adopted is not None:
        open_proposals = open_proposals.exclude(pk=adopted.pk)
    if only is not None:
        open_proposals = open_proposals.filter(pk__in=[p.pk for p in only])
    for proposal in open_proposals:
        found = problems(proposal)
        if found and proposal.status == Proposal.PUBLISHED:
            # Only while it's published: not one adopted meanwhile (the
            # daily run doesn't lock the structure)
            if nobody_sees_draft(proposal):
                transition(
                    proposal,
                    Proposal.WITHDRAWN,
                    from_={Proposal.PUBLISHED},
                    keep_copies=True,
                    conflicting=True,
                )
            elif transition(
                proposal, Proposal.DRAFT, from_={Proposal.PUBLISHED}, conflicting=True
            ):
                transaction.on_commit(
                    partial(mails.proposal_conflicting, proposal, found, adopted)
                )
        else:
            # Not its own problems, those it had when last saved (decided
            # 2026-11-19)
            conflicting = bool(found) and (
                proposal.conflicting or not proposal.had_problems
            )
            if conflicting != proposal.conflicting:
                Proposal.objects.filter(pk=proposal.pk).update(conflicting=conflicting)


# How long a proposal waits for a meeting before going back to its
# proposer's draft (decided 2026-11-13)
WAITING_PERIOD = dt.timedelta(days=90)


def expire_waiting(now=None):
    """Proposals waiting for a meeting for three months without being on a
    running meeting's agenda go back to their proposer's draft, so that the
    list of waiting ones doesn't only grow; those without a proposer still
    signing in are withdrawn (``nobody_sees_draft()``)"""
    expired = (
        Proposal.objects
        .filter(
            status=Proposal.IN_MEETING,
            waiting_since__lt=(now or timezone.now()) - WAITING_PERIOD,
        )
        # On the agenda of a meeting not ended yet
        .exclude(meeting__isnull=False, meeting__ended_at=None)
        .select_related("circle", "proposer", "taken_on_from")
    )
    result = []
    for proposal in expired:
        with transaction.atomic():
            # Still, locked: not added to a running agenda meanwhile
            locked_status(proposal)
            if not expired.filter(pk=proposal.pk).exists():
                continue
            fields = given_back(proposal)
            if nobody_sees_draft(proposal) and "proposer" not in fields:
                withdraw(proposal, keep_copies=True)
                continue
            if not transition(
                proposal, Proposal.DRAFT, from_={Proposal.IN_MEETING}, **fields
            ):
                continue
            transaction.on_commit(partial(mails.proposal_expired, proposal))
            result.append(proposal)
    return result


def adopt_due_proposals(now=None):
    """Adopts the published proposals whose deadline passed (hourly task),
    and those without deadline which everybody consented to, e.g. after
    the last one missing left the circle (decided 2026-11-29)"""
    due = Proposal.objects.filter(
        Q(deadline__lte=now or timezone.now()) | Q(deadline=None),
        status=Proposal.PUBLISHED,
    ).select_related("circle")
    # In the order they were published: a later one may conflict with them
    due = due.order_by("published_at", "pk")
    return [
        proposal
        for proposal in due
        if (proposal.deadline or everybody_consented(proposal))
        and try_adopting(proposal)
    ]
