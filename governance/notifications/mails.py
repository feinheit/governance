"""Mails to the subscribers of circles, see section 5 of SPEC.md"""

import logging
import re

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.db.models import Q
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.translation import gettext as _, gettext_noop, override

from governance.accounts.models import User
from governance.proposals.describe import describe
from governance.roles.constitution import FACILITATOR, SECRETARY
from governance.roles.permissions import (
    acting_secretaries,
    circle_leads,
    members,
    members_until_today,
    standing_in,
)


# Into a sub-circle (any depth, 5.2) and out of one, ``Applier.move()``
MOVED_INTO = re.compile(r"/roles/(\d+)/supporting_circle/(?:roles|policies)/\d+")
MOVED_OUT_OF = re.compile(r"/circles/(\d+)/(?:roles|policies)/\d+")


def recipients(circle):
    """The circle's members, and everybody who wants to know everything"""
    return User.objects.active().filter(Q(pk__in=members(circle)) | Q(notify_all=True))


logger = logging.getLogger(__name__)


def send(users, subject, template, context):
    """One mail per user, in their language; nothing for people who left.
    ``subject`` is a callable, called in each recipient's language."""
    sent = 0
    for user in users.filter(is_active=True).distinct():
        try:
            _send(user, subject, template, context)
        except Exception:
            # Sent after the change was saved (on_commit): the others still
            # get theirs, the rest of the request or job goes on; Sentry
            # gets the error
            logger.exception("Sending %r to %s failed", template, user.email)
        else:
            sent += 1
    return sent


def first_name(user):
    return user.full_name.split()[0] if user.full_name.strip() else ""


def _send(user, subject, template, context):
    """Plain text and HTML (``template`` with ``.html`` instead of
    ``.txt``, extending ``notifications/base.html``)"""
    with override(user.language or settings.LANGUAGE_CODE):
        # Greeted by the first name, why they get it at the end
        # (docs/mails.md)
        name = first_name(user)
        greeting = _("Hello %(name)s,") % {"name": name} if name else _("Hello,")
        help_url = f"{settings.BASE_URL}/help/mails/"
        subject = str(subject())
        context = context | {
            "user": user,
            "subject": subject,
            "greeting": greeting,
            "help_url": help_url,
            "base_url": settings.BASE_URL,
        }
        body = render_to_string(template, context).strip()
        footer = _("Why you get this mail: %(url)s") % {"url": help_url}
        message = EmailMultiAlternatives(
            subject=subject,
            body=f"{greeting}\n\n{body}\n\n-- \n{footer}\n",
            to=[user.email],
        )
        message.attach_alternative(
            render_to_string(template.removesuffix(".txt") + ".html", context),
            "text/html",
        )
        message.send()


def proposal_context(proposal):
    return {
        "proposal": proposal,
        # Called by the template, in the recipient's language
        "changes": lambda: describe(proposal.instructions, proposal.names),
        "url": settings.BASE_URL + proposal.get_absolute_url(),
    }


def everybody(proposal):
    """The recipients and the proposer, e.g. an admin who isn't a member"""
    return User.objects.filter(
        Q(pk__in=recipients(proposal.circle)) | Q(pk=proposal.proposer_id)
    )


def to_everybody(proposal, subject, template, **context):
    """A mail about the proposal to its circle and its proposer; ``subject``
    is marked with ``gettext_noop()``, translated for each recipient"""
    return send(
        everybody(proposal),
        lambda: _(subject) % {"circle": proposal.circle, "proposal": proposal},
        template,
        proposal_context(proposal) | context,
    )


def proposal_published(proposal):
    return to_everybody(
        proposal,
        gettext_noop("Proposal in %(circle)s: %(proposal)s"),
        "notifications/proposal_published.txt",
    )


def proposal_back_to_draft(proposal):
    return to_everybody(
        proposal,
        gettext_noop("Back to the draft in %(circle)s: %(proposal)s"),
        "notifications/proposal_back_to_draft.txt",
    )


def proposal_followed(proposal, old, adopted, knew=None):
    """``adopted`` moved the roles or policies it changes from ``old`` to
    its circle, it followed them; those who knew it in ``old`` (``knew``,
    read when it followed: ``old`` may turn back into a role before the
    mail goes out) and its proposer learn where it went, the new circle's
    Secretary (or whoever stands in) about one waiting for its meeting,
    like a request for one"""
    if knew is None:
        knew = list(recipients(old).values_list("pk", flat=True))
    users = Q(pk__in=knew) | Q(pk=proposal.proposer_id)
    if proposal.status == proposal.IN_MEETING:
        users |= Q(pk__in=acting_secretaries(proposal.circle))
    return send(
        User.objects.filter(users),
        lambda: (
            _(gettext_noop("Moved to %(circle)s: %(proposal)s"))
            % {"circle": proposal.circle, "proposal": proposal}
        ),
        "notifications/proposal_followed.txt",
        proposal_context(proposal)
        | {
            "old": old,
            "adopted": adopted,
            "adopted_url": adopted and settings.BASE_URL + adopted.get_absolute_url(),
        },
    )


def proposal_to_meeting(proposal, problems):
    """It couldn't be adopted async (e.g. a conflict with a change made
    meanwhile): it waits for a meeting"""
    return to_everybody(
        proposal,
        gettext_noop("Waiting for a meeting in %(circle)s: %(proposal)s"),
        "notifications/proposal_to_meeting.txt",
        problems=problems,
    )


def proposal_back_to_async(proposal):
    """Those who requested a meeting took it back: everybody who got the
    proposal learns it's async again (they may have relied on the request),
    with its deadline, and the circle's Secretary (or who stands in), who
    got the requests"""
    users = User.objects.filter(
        Q(pk__in=everybody(proposal)) | Q(pk__in=acting_secretaries(proposal.circle))
    )
    return send(
        users,
        lambda: (
            _(gettext_noop("No meeting needed anymore in %(circle)s: %(proposal)s"))
            % {"circle": proposal.circle, "proposal": proposal}
        ),
        "notifications/proposal_back_to_async.txt",
        proposal_context(proposal),
    )


def proposal_adopted_as(original, copy):
    """Somebody brought a copy of the published proposal into a meeting,
    which adopted it unchanged: the original is adopted as it"""
    return to_everybody(
        original,
        gettext_noop("Adopted in %(circle)s: %(proposal)s"),
        "notifications/proposal_adopted_as.txt",
        copy=copy,
        copy_url=settings.BASE_URL + copy.get_absolute_url(),
    )


def proposal_conflicting(proposal, problems, adopted):
    """A proposal adopted meanwhile (or another change, ``adopted`` is
    ``None``) conflicts with the published one: it's its proposer's draft
    again"""
    return to_everybody(
        proposal,
        gettext_noop("Conflict in %(circle)s: %(proposal)s"),
        "notifications/proposal_conflicting.txt",
        problems=problems,
        adopted=adopted,
        adopted_url=adopted and settings.BASE_URL + adopted.get_absolute_url(),
    )


def proposal_expired(proposal):
    """It waited for a meeting too long: the proposer's draft again"""
    return send(
        User.objects.filter(pk=proposal.proposer_id),
        lambda: (
            _(gettext_noop("Back to your draft in %(circle)s: %(proposal)s"))
            % {"circle": proposal.circle, "proposal": proposal}
        ),
        "notifications/proposal_expired.txt",
        proposal_context(proposal),
    )


def copy_withdrawn(copy, original):
    """The original of the copy waiting for a meeting was adopted or
    withdrawn meanwhile: the copy is withdrawn, its copier learns it"""
    return send(
        User.objects.filter(pk=copy.proposer_id),
        lambda: (
            _(gettext_noop("Withdrawn in %(circle)s: %(proposal)s"))
            % {"circle": copy.circle, "proposal": copy}
        ),
        "notifications/copy_withdrawn.txt",
        proposal_context(copy)
        | {
            "original": original,
            "original_url": settings.BASE_URL + original.get_absolute_url(),
        },
    )


def proposal_retracted(proposal):
    return to_everybody(
        proposal,
        gettext_noop("Withdrawn in %(circle)s: %(proposal)s"),
        "notifications/proposal_retracted.txt",
    )


def response_given(response):
    """Questions and comments go to the proposer, the proposer's answers to
    everybody who got the proposal; requests for a meeting to the proposer and the
    circle's Secretary (or who stands in), who prepares the meeting.
    Consents stay silent, adopting sends its own mail."""
    from governance.proposals.models import Response

    proposal = response.proposal
    asking = response.user_id != proposal.proposer_id
    if response.kind == Response.COMMENT and asking:
        users = User.objects.filter(pk=proposal.proposer_id)
        subject = gettext_noop("Question or comment in %(circle)s: %(proposal)s")
    elif response.kind == Response.COMMENT:
        # Everybody who got the proposal: an answer may matter to everybody
        # deciding, not only to those who asked (decided 2026-11-29)
        users = recipients(proposal.circle)
        subject = gettext_noop("Answer in %(circle)s: %(proposal)s")
    elif response.kind == Response.MEETING:
        users = User.objects.filter(
            Q(pk=proposal.proposer_id) | Q(pk__in=acting_secretaries(proposal.circle))
        )
        subject = gettext_noop("To discuss in a meeting in %(circle)s: %(proposal)s")
    else:
        return 0
    return send(
        users.exclude(pk=response.user_id),
        # In each recipient's language
        lambda: _(subject) % {"circle": proposal.circle, "proposal": proposal},
        "notifications/response_given.txt",
        proposal_context(proposal) | {"response": response, "asking": asking},
    )


def moved_between(proposals):
    """The (acting) Secretaries and Circle Leads of the sub-circles the
    proposals moved roles or policies into or out of: the Secretary invites
    them to meetings"""
    from governance.roles.models import Role

    pks = {
        match[1]
        for proposal in proposals
        for instruction in proposal.instructions
        if instruction["op"] == "move"
        for match in [
            MOVED_INTO.fullmatch(instruction["path"]),
            MOVED_OUT_OF.fullmatch(instruction.get("from", "")),
        ]
        if match
    }
    circles = list(Role.objects.filter(pk__in=pks))
    # Also whoever fills an unfilled Secretary (5.3.6)
    return Q(
        pk__in=[
            user.pk
            for circle in circles
            for users in [acting_secretaries(circle), circle_leads(circle)]
            for user in users
        ]
    )


def proposal_adopted(proposal, members_before=()):
    """``members_before``: the members when adopting began, e.g. the Role Leads
    of roles the proposal moved away; also those losing roles with it (like
    ``meeting_ended()``)"""
    return send(
        everybody(proposal)
        | User.objects.active().filter(pk__in=members_before)
        | proposal.ended_role_leads.all()
        | User.objects.filter(moved_between([proposal]))
        | User.objects.filter(domain_policies_archived([proposal])),
        lambda: (
            _("Adopted in %(circle)s: %(proposal)s")
            % {"circle": proposal.circle, "proposal": proposal}
        ),
        "notifications/proposal_adopted.txt",
        proposal_context(proposal),
    )


def proposal_withdrawn(proposal, adopted=None):
    """Closing the proposal's circle or role withdrew it (``adopted``: the
    proposal doing so, if any)"""
    if proposal.proposer_id is None:
        return 0
    return send(
        User.objects.filter(pk=proposal.proposer_id),
        lambda: _("Withdrawn: %(proposal)s") % {"proposal": proposal},
        "notifications/proposal_withdrawn.txt",
        proposal_context(proposal)
        | {
            "removed": bool(proposal.circle.archived_on),
            "adopted": adopted if adopted and adopted.pk else None,
            "adopted_url": settings.BASE_URL + adopted.get_absolute_url()
            if adopted and adopted.pk
            else "",
        },
    )


def circle_and_below(circle, user_id):
    """Everybody affected by what applies in the circle and all its
    sub-circles: their members, those who want to know everything, and
    who changed it"""
    circles = [circle, *circle.sub_circles()]
    return User.objects.filter(
        Q(pk__in=User.objects.active().filter(notify_all=True))
        | Q(pk=user_id)
        | Q(pk__in=[user.pk for circle in circles for user in members(circle)])
    )


def domain_policies_archived(proposals):
    """Everybody the policies of roles for their domains which the proposals
    archived applied to, who got their changes (``domain_policy_changed()``,
    decided 2026-12-09)"""
    from governance.roles.models import Policy, Role

    # In the order adopted: a meeting's later proposals may move the role
    proposals = sorted(
        proposals, key=lambda p: (p.decided_at is None, p.decided_at, p.pk)
    )
    archived_by = {
        int(match[1]): index
        for index, proposal in enumerate(proposals)
        for instruction in proposal.instructions
        if instruction["op"] == "remove"
        and (match := re.fullmatch(r"/policies/(\d+)", instruction["path"]))
    }
    if not archived_by:
        return Q(pk__in=[])
    policies = (
        Policy.objects
        .filter(pk__in=archived_by, archived_on__isnull=False)
        .filter(Q(domain__isnull=False) | ~Q(domain_text=""))
        .select_related("role")
    )
    circles = Role.objects.filter(
        pk__in=[
            circle_moved_from(policy.role, proposals[archived_by[policy.pk] + 1 :])
            or policy.role.circle_id
            for policy in policies
        ]
    )
    return Q(
        pk__in=[
            user.pk for circle in circles for user in circle_and_below(circle, None)
        ]
    )


def circle_moved_from(role, proposals):
    """The pk of the circle the first of the proposals moved the role out
    of, ``None`` if none moved it"""
    for proposal in proposals:
        for instruction in proposal.instructions:
            if instruction["op"] != "move":
                continue
            path, source = instruction["path"], instruction.get("from", "")
            if MOVED_INTO.fullmatch(path) and path.endswith(f"/roles/{role.pk}"):
                # Into a sub-circle of the proposal's circle
                return proposal.circle_id
            if (match := MOVED_OUT_OF.fullmatch(source)) and source.endswith(
                f"/roles/{role.pk}"
            ):
                return int(match[1])
    return None


def domain_policy_changed(proposal):
    """A role changed a policy for its domains"""
    return send(
        circle_and_below(proposal.circle, proposal.proposer_id),
        lambda: (
            _("Policy of %(role)s changed: %(policy)s")
            % {"role": proposal.role, "policy": next(iter(proposal.names.values()), "")}
        ),
        "notifications/domain_policy_changed.txt",
        proposal_context(proposal),
    )


def strategy_changed(circle, before, after, user):
    """The Circle Leads changed the circle's strategy, which applies in its
    sub-circles too"""
    return send(
        circle_and_below(circle, user.pk),
        lambda: _("Strategy of %(circle)s changed") % {"circle": circle},
        "notifications/strategy_changed.txt",
        {
            "circle": circle,
            "before": before,
            "after": after,
            "changed_by": user,
            "url": settings.BASE_URL + circle.get_absolute_url(),
        },
    )


def roles_changed(started, ended, by=None):
    """``started`` and ``ended`` are sets of ``(user_id, role_id)``; the
    roles started with their focus. ``by`` changed them (named to others)"""
    from governance.roles.models import Assignment, Role

    roles = Role.objects.select_related("circle").in_bulk({
        role for _user, role in started | ended
    })
    focus = {
        (user, role): focus
        for user, role, focus in Assignment.objects
        .current()
        .filter(role__in={role for _user, role in started})
        .values_list("user", "role", "focus")
    }
    sent = 0
    for user_id in sorted({user for user, _role in started | ended}):
        changes = [
            (roles[role], True, focus.get((user, role), ""))
            for user, role in sorted(started)
            if user == user_id
        ] + [
            (roles[role], False, "") for user, role in sorted(ended) if user == user_id
        ]
        sent += send(
            User.objects.filter(pk=user_id),
            lambda changes=changes: (
                _("Your roles: %(changes)s")
                % {
                    "changes": ", ".join(
                        (
                            f"{role} ({role.circle})"
                            if holds
                            else _("no longer %(role)s")
                            % {"role": f"{role} ({role.circle})"}
                        )
                        for role, holds, _focus in changes
                    )
                }
            ),
            "notifications/roles_changed.txt",
            {
                "changes": changes,
                "base_url": settings.BASE_URL,
                "by": by if by and by.pk != user_id else None,
            },
        )
    return sent


def focus_changed(assignment, before, by=None):
    """To the Role Lead, whose focus ``by`` changed from ``before``"""
    role = assignment.role
    return send(
        User.objects.filter(pk=assignment.user_id),
        lambda: (
            _("Your focus in %(role)s: %(focus)s")
            % {"role": f"{role} ({role.circle})", "focus": assignment.focus}
            if assignment.focus
            else _("Your focus in %(role)s was removed")
            % {"role": f"{role} ({role.circle})"}
        ),
        "notifications/focus_changed.txt",
        {
            "assignment": assignment,
            "role": role,
            "before": before,
            "by": by if by and by.pk != assignment.user_id else None,
            "url": settings.BASE_URL + role.get_absolute_url(),
        },
    )


def members_changed(circle, joined, left, by=None):
    """To the circle's (acting) Secretaries, like GlassFrog, naming ``by``
    who changed the roles"""
    joined = list(User.objects.filter(pk__in=joined).order_by("full_name", "email"))
    left = list(User.objects.filter(pk__in=left).order_by("full_name", "email"))

    def subject():
        parts = []
        if joined:
            parts.append(
                _("%(people)s joined") % {"people": ", ".join(map(str, joined))}
            )
        if left:
            parts.append(_("%(people)s left") % {"people": ", ".join(map(str, left))})
        return _("Members of %(circle)s: %(changes)s") % {
            "circle": circle,
            "changes": "; ".join(parts),
        }

    # Also whoever stands in for an unfilled Secretary (5.3.6), told so
    core_role, users = standing_in(circle, [SECRETARY, FACILITATOR])
    context = {
        "core_role": core_role,
        "circle": circle,
        "joined": joined,
        "left": left,
        "url": settings.BASE_URL + circle.get_absolute_url(),
    }
    template = "notifications/members_changed.txt"
    if by is None:
        return send(users, subject, template, context | {"by": None})
    # Not "Changed by" themselves (e.g. the Secretary standing in for the
    # Circle Leads)
    return send(
        users.exclude(pk=by.pk), subject, template, context | {"by": by}
    ) + send(users.filter(pk=by.pk), subject, template, context | {"by": None})


def elections_due(day=None):
    """The weekly reminder to the Facilitators about terms ending soon
    (5.3.5), else the Secretaries and then the Circle Leads (5.3.6)"""
    from collections import defaultdict

    from governance.meetings.elections import due_elections
    from governance.roles.models import Role

    # Per user: ``(circle, the role they get it for, the due elections)``
    by_user = defaultdict(list)
    for circle in Role.objects.active().circles():
        if not (due := due_elections([circle], day=day)):
            continue
        core_role, users = standing_in(circle, [FACILITATOR, SECRETARY], day=day)
        for user_id in users.values_list("pk", flat=True):
            by_user[user_id].append((circle, core_role, due))
    sent = 0
    for user in User.objects.active().filter(pk__in=by_user):
        sent += send(
            User.objects.filter(pk=user.pk),
            lambda: _("Elections due"),
            "notifications/elections_due.txt",
            {"circles": by_user[user.pk], "base_url": settings.BASE_URL},
        )
    return sent


def meeting_recipients(meeting, proposals, closed_by=None):
    """The attendees, the circle's members, those its elections replaced in
    roles archived since, and for adopted proposals the
    Role Leads of the roles they changed or moved away, also when absent,
    like adopting async (members before adopting)"""
    from governance.proposals.models import Proposal
    from governance.roles.models import Assignment

    users = Q(pk__in=meeting.attendees.all())
    if meeting.circle:
        # Ended by its circle's removal: those who were members until then
        # (decided 2026-12-13)
        users |= Q(pk__in=members_until_today(meeting.circle, closed_by)) | Q(
            notify_all=True, is_active=True
        )
    # Those its elections replaced in roles archived since, which announce
    # nothing (``announce_elections()``, decided 2026-11-29)
    users |= Q(
        pk__in={
            data["user"]
            for election in meeting.elections.exclude(role__archived_on=None)
            for data in election.replaced
        }
    )
    if not proposals:
        return User.objects.filter(users)
    started = timezone.localdate(meeting.started_at)
    users |= Q(
        pk__in=Assignment.objects
        .filter(role__changed_by_proposals__in=proposals)
        # Those of archived roles are the proposals' ``ended_role_leads``
        .filter(role__archived_on=None)
        .filter(Q(ends_on=None) | Q(ends_on__gte=started))
        .values("user")
    ) | Q(
        # Also roles archived with them, e.g. inside a removed circle,
        # and assignments deleted because they started the same day
        pk__in=Proposal.ended_role_leads.through.objects.filter(
            proposal__in=proposals
        ).values("user")
    )
    return User.objects.filter(
        users | moved_between(proposals) | domain_policies_archived(proposals)
    )


def meeting_ended(meeting, closed_by=None):
    """The outputs of a meeting: adopted proposals and elections, or the
    outcomes of a tactical meeting's tensions; ``closed_by`` the proposal
    removing its circle or turning it back into a role, which ended it
    (always mailed, decided 2026-12-08)"""
    from governance.meetings.outputs import meeting_outputs

    outputs = meeting_outputs(meeting)
    if not (any(outputs.values()) or meeting.minutes or closed_by):
        return 0
    proposals = [entry["proposal"] for entry in outputs["proposals"]]
    return send(
        meeting_recipients(meeting, proposals, closed_by),
        lambda: _("Outputs of the %(meeting)s") % {"meeting": meeting},
        "notifications/meeting_ended.txt",
        outputs
        | {
            "meeting": meeting,
            "closed_by": closed_by,
            "url": settings.BASE_URL + meeting.get_absolute_url(),
        },
    )
