from collections import defaultdict

from django.db.models import Prefetch, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.translation import gettext

from governance.accounts.models import User
from governance.history.models import Change
from governance.history.views import (
    ASSIGNMENT_ACTIONS,
    of_roles,
    timeline,
    without_items,
)
from governance.meetings.elections import mark_due_elections
from governance.meetings.models import Meeting, Tension
from governance.meetings.teasers import with_teasers
from governance.meetings.tensions import (
    can_change as can_change_tension,
    can_delete as can_delete_tension,
    can_use_inbox,
    circles_for,
    split_older,
)
from governance.proposals.models import Proposal
from governance.proposals.process import waiting_for
from governance.roles.constitution import REP
from governance.roles.context import affecting, with_policies
from governance.roles.domain_policies import can_change_domain_policies
from governance.roles.editing import (
    can_edit_items,
    can_edit_strategy,
    references,
)
from governance.roles.models import (
    Assignment,
    ChecklistItem,
    Link,
    Metric,
    Policy,
    Role,
    by_frequency,
)
from governance.roles.permissions import (
    acting_secretaries,
    asks_before_starting,
    can_assign,
    can_change_settings,
    can_end_assignment,
    can_start_meeting,
    filled_by,
    filling_unassigned,
    held_as_circle_lead,
    is_circle_lead,
    members,
    proposer_roles,
    role_leads,
)


PENDING = [Proposal.PUBLISHED, Proposal.IN_MEETING]


def current_assignments():
    return Prefetch(
        "assignments",
        queryset=Assignment.objects.current().for_display().select_related("user"),
        to_attr="current_assignments",
    )


def mark_reps(circles):
    """Marks the Role Leads of the circles' roles who are their Circle Reps

    The constitution makes Circle Reps members of the super-circle just
    like Circle Leads, so both hold the circle's role there.
    """
    circles = [circle for circle in circles if circle.is_circle]
    reps = defaultdict(set)
    for circle_id, user_id in (
        Assignment.objects
        .current()
        .of_core_role(REP, circles)
        .values_list("role__circle", "user")
    ):
        reps[circle_id].add(user_id)
    for circle in circles:
        for assignment in getattr(circle, "current_assignments", []):
            assignment.is_rep = assignment.user_id in reps[circle.pk]


def items_of(role, model):
    """The role's checklist items or metrics; for a circle also those of its
    roles, like GlassFrog shows them, and those its sub-circles report in it
    (the page and the API)"""
    query = Q(role=role)
    if role.is_circle:
        # Not the sub-circles' own items, they're on the sub-circles' pages
        roles = role.roles.active()
        query |= Q(role__in=roles, whole_circle=False)
    return model.objects.filter(query).select_related("role__circle")


def role_items(user, role, model):
    """``items_of()`` grouped by their frequency"""
    items = list(items_of(role, model))
    for item in items:
        item.editable = can_edit_items(
            user, item.role, model, whole_circle=item.whole_circle
        )
        # Items of the circle's roles name their role, the circle's own
        # reported in the super-circle name the super-circle
        item.other_role = item.role if item.role_id != role.pk else None
        item.super_circle = (
            item.role.circle
            if item.role_id == role.pk and role.is_circle and not item.whole_circle
            else None
        )
    return by_frequency(items)


def start(request):
    """The own page: roles, drafts, proposals waiting for a response,
    meetings; the organization is a link away"""
    return redirect(request.user)


def organization(request):
    anchor = Role.objects.active().circles().filter(circle=None).first()
    if anchor:
        return redirect(anchor)
    return render(request, "start.html")


def split_more(objects, shown):
    """The objects shown right away and those behind the button of
    ``_show_more.html``; "Show 1 more" would take as much space as the
    object itself"""
    objects = list(objects)
    if len(objects) > shown + 1:
        return objects[:shown], objects[shown:]
    return objects, []


def recent_history(role, count=10):
    """The newest adopted proposals and changes of the role, like the
    history page's but without the assignments (the Role Leads card has them)"""
    proposals = role.changed_by_proposals.filter(status="adopted").select_related(
        "proposer"
    )[:count]
    changes = without_items(  # Operational, the history page shows them on request
        Change.objects
        .filter(of_roles([role]))
        .exclude(action__in=ASSIGNMENT_ACTIONS)
        # Only counts, the proposals of those days say more
        .exclude(action="unrecorded")
    )
    # Whole days, their texts are merged into one change (merge_lists())
    days = changes.order_by("-date").values_list("date", flat=True).distinct()[:count]
    changes = changes.filter(date__in=list(days)).select_related("role", "policy")
    return [
        entry for _day, entries in timeline(changes, proposals) for entry in entries
    ][:count]


def former_names(role):
    """The names the role had before, each once with the day it last ended,
    oldest first"""
    names = {}
    for change in role.changes.filter(subject="", action="name").order_by("date", "pk"):
        if change.old and change.old != role.name:
            names.pop(change.old, None)
            names[change.old] = change.date
    return list(names.items())


def role_detail(request, pk):
    role = get_object_or_404(
        Role.objects.select_related("circle").prefetch_related(current_assignments()),
        pk=pk,
    )
    mark_reps([role])
    policies = list(role.policies.active().select_related("domain"))
    # Linked to in the domains, opened there (frontend/open_details.js)
    domains = with_policies(list(role.domains.all()), policies)
    context = {
        "role": role,
        "ancestors": role.ancestors(),
        "can_assign": can_assign(request.user, role),
        "can_end_assignment": can_end_assignment(request.user, role),
        "can_change_settings": can_change_settings(request.user, role),
        "can_edit_strategy": can_edit_strategy(request.user, role),
        # Added as the whole circle's on a circle's page
        "can_edit_metrics": can_edit_items(
            request.user, role, Metric, whole_circle=role.is_circle
        ),
        "can_edit_checklist": can_edit_items(request.user, role, ChecklistItem),
        # Links and notes in one card, anybody orders them (roles/editing.py)
        "can_edit_references": can_edit_items(request.user, role, Link),
        "references": references(role),
        # From a role of theirs in the circle, in a role its Role Leads (adding
        # roles inside), like proposal_create(); admins too only then
        "can_propose": not role.archived_on
        and not role.core_role
        and proposer_roles(request.user, role).exists(),
        "accountabilities": (accountabilities := list(role.accountabilities.all())),
        # Anybody orders them, it isn't governance (roles/editing.py)
        "can_reorder_accountabilities": not role.archived_on
        and len(accountabilities) > 1,
        "can_reorder_domains": not role.archived_on and len(domains) > 1,
        "domains": domains,
        "policies": policies,
        # A role's policies for its domains, without governance (1.3.2)
        "can_change_domain_policies": can_change_domain_policies(request.user, role),
        # Two cards like the two steps of the tactical meetings
        "checklist_items": role_items(request.user, role, ChecklistItem),
        "metrics": role_items(request.user, role, Metric),
        # Published or in a meeting: proposals affecting the role, and its
        # own (a circle's, or a role's for its inside, 1.3.1)
        "pending": Proposal.objects
        .filter(status__in=PENDING)
        .filter(Q(roles=role) | Q(circle=role))
        .distinct()
        .select_related("proposer"),
        "history": recent_history(role),
        # GlassFrog's history has many renames without a proposal
        "former_names": former_names(role),
    }
    context["pending"], context["pending_more"] = split_more(context["pending"], 5)
    context["history"], context["history_more"] = split_more(context["history"], 5)
    if role.is_circle:
        roles = list(
            role.roles
            .active()
            .prefetch_related(current_assignments())
            .order_by("position", "name")
        )
        # Who fills the roles without anybody assigned
        leads = {}
        for r in roles:
            r.filled_by = (
                filled_by(r, leads) if r.is_circle or not r.current_assignments else []
            )
        context["core_roles"] = [r for r in roles if r.core_role]
        # Shared names from before they were unique in a circle (decided
        # 2026-11-29): those changing the circle's governance rename them
        if acting_secretaries(role).filter(pk=request.user.pk).exists() or (
            is_circle_lead(request.user, role)
        ):
            names = defaultdict(list)
            for r in roles:
                names[r.name.lower()].append(r.name)
            # Each spelling, they differ in case only
            context["duplicate_names"] = sorted(
                (
                    ", ".join(sorted(set(same)))
                    for same in names.values()
                    if len(same) > 1
                ),
                key=str.lower,
            )
        # Sub-circles are roles too, the badge tells them apart
        context["roles"] = [r for r in roles if not r.core_role]
        mark_reps(context["roles"])
        mark_due_elections(roles)
        # The tension inbox, its members see it
        if right := can_use_inbox(request.user, role):
            tensions = list(
                role.tensions
                .open()
                .visible_to(request.user)
                .select_related("circle", "owner")
            )
            for tension in tensions:
                tension.can_change = can_change_tension(request.user, tension)
                tension.can_delete = can_delete_tension(request.user, tension)
            tensions, older = split_older(tensions)
            context |= {
                "inbox_right": right,
                "tensions": tensions,
                "older_tensions": older,
            }
    if not role.core_role and not role.archived_on:
        # Circles, and roles whose Role Leads break them down in their inner
        # circle (1.3.1, governance meetings only)
        # With what they were about, a circle's page lists them
        context["meetings"] = with_teasers(
            role.meetings.filter(
                Q(ended_at=None) | Q(pk__in=role.meetings.order_by("-started_at")[:3])
            ).order_by("-started_at", "-pk")[:6]
            if role.is_circle
            else role.meetings.none()
        )
        context["can_start_meeting"] = can_start_meeting(request.user, role)
        context["asks_before_starting"] = asks_before_starting(request.user, role)
        context["running_meeting"] = role.meetings.running().first()
        # A circle's page shows its meetings, a role's menu links them
        context["show_meetings"] = role.is_circle
        # Also the ad hoc tactical meetings it was invited to
        context["has_meetings"] = Meeting.objects.of_role(role).exists()
    if not role.is_circle:
        context["has_proposals_inside"] = (
            Proposal.objects.visible_to(request.user).filter(circle=role).exists()
        )
    if role.circle_id:
        # Who covers the role while nobody holds it (1.4.2, 5.3.6), a
        # circle's role the super-circle's Circle Leads
        context["leads"] = filling_unassigned(role)
    return render(request, "roles/role_detail.html", context)


def role_context(request, pk):
    """What constrains the role from outside: per circle containing it, from
    the outermost down, the circle's domains and policies (5.2.1) and the
    domains of its roles with their policies (1.3.2); the role's page opens
    it in a modal"""
    role = get_object_or_404(Role.objects.select_related("circle"), pk=pk)
    return render(
        request,
        "roles/role_context.html",
        {
            "role": role,
            "title": gettext("Domains and policies affecting this circle")
            if role.is_circle
            else gettext("Domains and policies affecting this role"),
            "circles": affecting(role),
        },
    )


def circle_members(request, pk):
    """Who fills which of the circle's roles (the core roles first): its
    members, then the active people who aren't members as columns on the
    right, with tools to assign, edit the focus and remove where allowed;
    the circle's menu links it"""
    circle = get_object_or_404(Role.objects.active().circles(), pk=pk)
    roles = list(
        circle.roles
        .active()
        .prefetch_related(current_assignments())
        .order_by("position", "name")
    )
    core = [r for r in roles if r.core_role]
    roles = core + [r for r in roles if not r.core_role]
    # The line between the core roles and the circle's own ones
    if core and len(core) < len(roles):
        core[-1].last_core = True
    people = list(members(circle))
    others = list(User.objects.active().exclude(pk__in=[p.pk for p in people]))
    rows = []
    for role in roles:
        # The cells' tools, the rights also make them amber (button_class)
        role.can_assign = can_assign(request.user, role)
        role.can_end = can_end_assignment(request.user, role)
        assignments = {a.user_id: a for a in role.current_assignments}
        # Nobody holds it: the Circle Leads do (1.4.2), a sub-circle's
        # Circle Leads above also next to its Rep, see role_leads()
        stand_ins = (
            set(role_leads(role).values_list("pk", flat=True)) - assignments.keys()
        )
        rows.append((
            role,
            [
                {
                    "person": person,
                    "assignment": assignments.get(person.pk),
                    "stands_in": person.pk in stand_ins,
                    # The line between members and the others
                    "first_other": others and person == others[0],
                }
                for person in [*people, *others]
            ],
        ))
    return render(
        request,
        "roles/circle_members.html",
        {
            "role": circle,
            # The circle above the title, the page is about it
            "ancestors": [*circle.ancestors(), circle],
            "people": people,
            "rows": rows,
            "others": others,
        },
    )


def policy_detail(request, pk):
    policy = get_object_or_404(Policy.objects.select_related("role", "domain"), pk=pk)
    # Its changes and the adopted proposals changing it, few: all of them
    history = [
        entry
        for _day, entries in timeline(
            policy.changes.select_related("role", "policy"),
            policy.changed_by_proposals.filter(status="adopted").select_related(
                "circle", "proposer"
            ),
        )
        for entry in entries
    ]
    history, history_more = split_more(history, 5)
    return render(
        request,
        "roles/policy_detail.html",
        {
            "policy": policy,
            "ancestors": [*policy.role.ancestors(), policy.role],
            "history": history,
            "history_more": history_more,
            "pending": policy.changed_by_proposals.filter(
                status__in=PENDING
            ).select_related("proposer"),
        },
    )


def people(request):
    users = (
        User.objects
        .active()
        .filter(
            assignments__in=Assignment.objects.current().filter(role__archived_on=None)
        )
        .distinct()
    )
    return render(request, "roles/people.html", {"users": users})


def person_detail(request, pk):
    user = get_object_or_404(User, pk=pk)
    assignments = (
        Assignment.objects
        .current()
        .filter(user=user, role__archived_on=None)
        .select_related("role__circle")
    )
    # Roles without anybody assigned are the Circle Leads' (1.4.2), between
    # the assigned ones in the circle's order
    rows = [(assignment.role, assignment) for assignment in assignments]
    if user.is_active:
        rows.extend((role, None) for role in held_as_circle_lead(user))
    by_circle = defaultdict(list)
    for role, assignment in sorted(
        rows, key=lambda row: (row[0].position, row[0].name, row[0].pk)
    ):
        by_circle[role.circle].append({"role": role, "assignment": assignment})
    # Circles in depth-first order, like the organization's structure
    order = {
        circle.pk: index for index, circle in enumerate(Role.objects.depth_first())
    }
    by_circle = dict(
        sorted(
            by_circle.items(),
            key=lambda item: order.get(item[0].pk if item[0] else None, -1),
        )
    )
    past = (
        Assignment.objects
        .filter(user=user, ends_on__isnull=False)
        .select_related("role__circle")
        .order_by("-ends_on")
    )
    past, past_more = split_more(past, 5)
    context = {
        "person": user,
        "by_circle": by_circle,
        "past": past,
        "past_more": past_more,
    }
    mark_due_elections(assignment.role for assignment in assignments)
    if user == request.user:
        context |= {
            # Ad-hoc tactical meetings have no circle page
            "meetings": Meeting.objects
            .filter(attendees=user, ended_at=None)
            .select_related("circle")
            .order_by("started_at", "pk"),
            "drafts": Proposal.objects
            .filter(proposer=user, status=Proposal.DRAFT)
            .select_related("circle")
            .order_by("-created_at"),
            "waiting": waiting_for(user),
            # Into one of the circles' inboxes, chosen in the form
            "can_add_tension": bool(circles_for(Tension(owner=user))),
        }
        context["drafts"], context["drafts_more"] = split_more(context["drafts"], 5)
        # One's tensions in all circles' inboxes, the private ones too
        tensions = list(
            Tension.objects
            .open()
            .filter(owner=user)
            .select_related("circle", "owner")
            .order_by("-created_at", "-pk")
        )
        for tension in tensions:
            tension.can_change = can_change_tension(user, tension)
            tension.can_delete = can_delete_tension(user, tension)
            tension.can_propose = (
                not tension.circle.archived_on
                and proposer_roles(user, tension.circle).exists()
            )
        context["tensions"], context["tensions_more"] = split_more(tensions, 5)
        context["waiting"], context["waiting_more"] = split_more(context["waiting"], 5)
    return render(request, "roles/person_detail.html", context)
