import re
from itertools import groupby
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import IntegrityError, transaction
from django.db.models import Prefetch, Q
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import Truncator
from django.utils.translation import gettext, gettext_lazy as _, ngettext
from django.views.decorators.http import require_POST

from governance.accounts.models import User
from governance.filters import FilterForm
from governance.forms import ModelForm
from governance.locking import lock_structure
from governance.meetings.access import (
    autosaving,
    can_add_items,
    can_run,
    can_take_over,
)
from governance.meetings.activity import end_inactive_meetings, end_meeting
from governance.meetings.elections import (
    ElectionForm,
    due_elections,
    elected_roles,
    records_election,
)
from governance.meetings.models import (
    STEP_CHOICES,
    TACTICAL_STEP_CHOICES,
    AgendaItem,
    Meeting,
    Tension,
)
from governance.meetings.outputs import meeting_outputs
from governance.meetings.teasers import with_teasers
from governance.meetings.tensions import inbox
from governance.modals import is_modal
from governance.proposals.describe import summarize
from governance.proposals.drafting import can_edit
from governance.proposals.instructions import ProposalError, Rollback, dry_run
from governance.proposals.models import Proposal, Response
from governance.proposals.process import (
    check_role,
    everybody_consented,
    follow,
    given_back,
    locked_status,
    requests,
    try_adopting,
)
from governance.proposals.transitions import transition
from governance.proposals.views import (
    annotate_changes,
    drafting_context,
    group_changes,
)
from governance.roles.constitution import FACILITATOR, SECRETARY
from governance.roles.models import Assignment, ChecklistItem, Metric, Role
from governance.roles.permissions import (
    acting_secretaries,
    asks_before_starting,
    can_start_meeting,
    filled_by,
    filling,
    members,
    proposer_roles,
    role_leads,
    stand_ins,
)


class MeetingFilters(FilterForm):
    kind = forms.ChoiceField(
        label=_("Kind"),
        choices=[
            ("", _("All meetings")),
            (Meeting.GOVERNANCE, _("Governance Meetings")),
            (Meeting.TACTICAL, _("Tactical Meetings")),
            # Called with any roles, not a circle's (constitution 3.1)
            ("ad_hoc", _("Ad hoc Tactical Meetings")),
        ],
        required=False,
    )


def meeting_list(request, pk):
    circle = get_object_or_404(Role.objects.with_inside(), pk=pk)
    filters = MeetingFilters(request.GET)
    meetings = Meeting.objects.of_role(circle)
    kind = filters.get("kind")
    if kind == "ad_hoc":
        meetings = meetings.ad_hoc()
    elif kind == Meeting.TACTICAL:
        meetings = meetings.filter(kind=kind).exclude(circle=None)
    elif kind:
        meetings = meetings.filter(kind=kind)
    page = Paginator(meetings, 50).get_page(request.GET.get("page"))
    page.object_list = with_teasers(page.object_list)
    return render(
        request,
        "meetings/meeting_list.html",
        {
            "circle": circle,
            "filters": filters,
            "ancestors": [*circle.ancestors(), circle],
            "page": page,
            "can_start_meeting": can_start_meeting(request.user, circle),
            "asks_before_starting": asks_before_starting(request.user, circle),
            # One meeting at a time per circle
            "running_meeting": circle.meetings.running().first(),
        },
    )


def meeting_detail(request, pk):
    meeting = get_object_or_404(
        Meeting.objects.select_related("circle", "secretary"), pk=pk
    )
    # Following, people look at another step on their own screen (?step=,
    # which the page's updates keep), the meeting stays there; only the
    # reviews show something of their own, the others are clickable all the
    # same, a step that isn't would look broken
    shown_step = meeting.step
    if (
        meeting.is_running
        and meeting.kind == Meeting.TACTICAL
        and request.GET.get("step") in dict(meeting.steps)
    ):
        shown_step = request.GET["step"]
    return render(
        request,
        "meetings/meeting_detail.html",
        agenda_context(request, meeting)
        | {
            "ancestors": [*meeting.circle.ancestors(), meeting.circle]
            if meeting.circle
            else [],
            "proposals": meeting.proposals.select_related("proposer"),
            # The summary once the meeting ended
            "outputs": meeting_outputs(meeting) if meeting.ended_at else None,
            "elections": meeting.elections.select_related("role", "user"),
            "attendees": meeting.attendees.order_by("full_name", "email"),
            "invitable": User.objects
            .active()
            .exclude(pk__in=meeting.attendees.values("pk"))
            .order_by("full_name", "email"),
            # Others taking over as the meeting's secretary are asked first
            "is_acting_secretary": not meeting.circle
            or acting_secretaries(meeting.circle).filter(pk=request.user.pk).exists(),
            "shown_step": shown_step,
            # The circle's tension inbox, beside adding items
            "inbox_count": inbox(request.user, meeting).count(),
        }
        | current_context(request, meeting)
        | tactical_context(
            meeting, step=shown_step, earlier=request.GET.get("earlier")
        ),
    )


# The tactical meetings whose outcomes the progress updates show: three,
# "Show earlier meetings" ten, then ten more each time
EARLIER_MEETINGS = 3
MORE_EARLIER_MEETINGS = 10
MAX_EARLIER_MEETINGS = 200


def tactical_context(meeting, *, step, earlier=None):
    """Checklists and metrics of the invited roles (and the circle's own)"""
    if meeting.kind != Meeting.TACTICAL:
        return {}
    # The invited roles report theirs, sub-circles too; a sub-circle's
    # whole circle's items are reported in the sub-circle's meetings
    items = Q(role__in=meeting.invited_roles.all(), whole_circle=False)
    if meeting.circle:
        items |= Q(role=meeting.circle, whole_circle=True)
    return {
        "tactical_steps": TACTICAL_STEP_CHOICES,
        "invited_roles": meeting.invited_roles.select_related("circle").order_by(
            "circle__name", "position", "name"
        ),
        "checklist_items": ChecklistItem.objects
        .filter(items)
        .select_related("role")
        .order_by("role__name", "position"),
        "metrics": Metric.objects
        .filter(items)
        .select_related("role")
        .order_by("role__name", "position"),
    } | (progress_context(meeting, earlier) if step == "progress" else {})


def progress_context(meeting, count):
    """Progress updates: where the projects are (``progress_links()``), and the outcomes of the circle's last tactical
    meetings with outcomes or links to check on (``count`` of them)"""
    try:
        count = min(max(int(count), EARLIER_MEETINGS), MAX_EARLIER_MEETINGS)
    except TypeError, ValueError:
        count = EARLIER_MEETINGS
    meetings = (
        Meeting.objects
        .filter(circle=meeting.circle, kind=Meeting.TACTICAL)
        .exclude(ended_at=None)
        .exclude(pk=meeting.pk)
        .filter(
            pk__in=AgendaItem.objects.exclude(outcome="", link="").values("meeting")
        )
        .order_by("-started_at")
        if meeting.circle
        else Meeting.objects.none()
    )
    earlier = list(meetings[: count + 1])
    more = None
    if len(earlier) > count:
        # From three right to ten, then ten more each time
        more = (count if count >= MORE_EARLIER_MEETINGS else 0) + MORE_EARLIER_MEETINGS
    return {
        "earlier_more": more,
        "progress_links": meeting.progress_links(),
        "earlier_outcomes": AgendaItem.objects
        .filter(meeting__in=earlier[:count])
        .exclude(outcome="", link="")
        .select_related("meeting")
        .order_by("-meeting__started_at", "position"),
    }


def current_context(request, meeting):
    """The agenda item being processed"""
    if meeting.active_item_id is None:
        return {}
    item = meeting.current_item
    context = {
        "current": item,
        "steps": STEP_CHOICES,
        # From the circle's inbox, with what it's about
        "current_tension": Tension.objects.filter(agenda_item=item).first(),
    }
    if (
        meeting.is_running
        and can_run(request.user, meeting)
        and records_election(meeting, item)
    ):
        # Recorded right there, which completes the item; not a role moved,
        # removed or turned into a circle meanwhile, "Done" closes it
        context["current_election_form"] = ElectionForm(
            meeting=meeting, role=item.role, auto_id="current_%s"
        )
    if proposal := item.proposal:
        changes = annotate_changes(proposal)
        context |= {
            "changes": changes,
            "change_groups": group_changes(changes),
            # What it proposes now, while the secretary amends it
            "summary": summarize(changes),
            # Concerns of the members who requested the meeting, for a copy
            # also those raised on the original, which the meeting may adopt
            # with it (process.close_original())
            "concerns": Response.objects
            .filter(
                pk__in=[
                    r.pk
                    for p in [proposal, proposal.copied_from]
                    if p is not None
                    for r in requests(p)
                ]
            )
            .exclude(text="")
            .select_related("user")
            .order_by("created_at"),
        }
        if can_edit(request.user, proposal):
            # The secretary amends the proposal in the meeting
            context |= drafting_context(proposal) | {
                "can_amend": True,
                "next_query": "?" + urlencode({"next": meeting.get_absolute_url()}),
            }
        elif proposal.instructions and proposal.status != Proposal.ADOPTED:
            # Conflicts, e.g. with a proposal adopted earlier in the
            # meeting, and circles turning back into roles are shown before
            # adopting, to everybody
            context["problems"], context["consequences"] = dry_run(proposal)
        if proposal.status != Proposal.ADOPTED and "problems" in context:
            # Adopting checks the proposer's role too: shown with the
            # problems, its message is gone with the next update
            context["problems"] = [*context["problems"], *role_problems(proposal)]
    return context


def role_problems(proposal):
    """Whether the proposer still has the role (``check_role()``, which may
    change it to the Circle Lead role of a role turned into a circle: not
    while showing the page)"""
    role = proposal.role
    try:
        with transaction.atomic():
            check_role(proposal)
            raise Rollback
    except ProposalError as exc:
        return exc.problems
    except Rollback:
        return []
    finally:
        proposal.role = role


def runnable_meeting(request, pk, *, running=True):
    """A meeting the user runs; changes only while it runs, after its end
    (and its mail) it stays as it was; changes check it under the
    structure's lock, which ending it holds"""
    if request.method == "POST":
        lock_structure()
    meeting = get_object_or_404(Meeting.objects.select_related("circle"), pk=pk)
    if not can_run(request.user, meeting):
        raise PermissionDenied
    if running and not meeting.is_running:
        raise PermissionDenied
    return meeting


def meeting_create(request, pk):
    """Starting a meeting; in a role (not a circle) asked first: rarely
    what people want (meetings/meeting_confirm.html)"""
    if request.method == "POST":
        # Not in a circle removed or turned back while the request waited
        # (the adoption holds the lock, closing its running meetings)
        lock_structure()
    circle = get_object_or_404(Role.objects.active().with_inside(), pk=pk)
    if not (right := can_start_meeting(request.user, circle)):
        raise PermissionDenied
    if request.method != "POST":
        # Asked first (asks_before_starting()), e.g. in a modal
        return render(
            request,
            "meetings/meeting_confirm.html",
            {
                "role": circle,
                "right": right,
                "tactical": request.GET.get("kind") == Meeting.TACTICAL
                and circle.is_circle,
                "secretaries": acting_secretaries(circle).order_by("full_name", "email")
                if circle.is_circle
                else None,
            },
        )
    kind = (
        Meeting.TACTICAL
        if request.POST.get("kind") == Meeting.TACTICAL
        else Meeting.GOVERNANCE
    )
    if kind == Meeting.TACTICAL and not circle.is_circle:
        # Inside a role: governance meetings only
        raise PermissionDenied
    # One meeting at a time per circle: starting another one joins it,
    # unless it has been inactive for hours
    end_inactive_meetings(circle.meetings.all())
    if running := circle.meetings.running().first():
        return redirect(running)
    # Calling a meeting starts it, the agenda is built in the meeting
    try:
        with transaction.atomic():
            meeting = Meeting.objects.create(
                circle=circle,
                kind=kind,
                started_at=timezone.now(),
                called_by=request.user if kind == Meeting.TACTICAL else None,
                # Whoever starts it: others than the acting Secretary confirmed
                # it (asks_before_starting()), they don't take over afterwards
                secretary=request.user,
            )
    except IntegrityError:
        # Started by somebody else at the same moment
        # (one_running_meeting_per_circle): joining it
        return redirect(circle.meetings.running().get())
    meeting.attendees.set(members(circle))
    if kind == Meeting.TACTICAL:
        # The circle's regular tactical meetings invite all its roles
        meeting.invited_roles.set(circle.roles.active())
    else:
        # Due elections on the agenda, like GlassFrog, owned by the Facilitator
        # (or who stands in), who holds them; the election itself is recorded
        # in the Elections card
        roles = dict.fromkeys(role for role, _assignment in due_elections([circle]))
        for position, role in enumerate(roles, start=1):
            add_election(meeting, role, position)
    return redirect(meeting)


def add_election(meeting, role, position):
    """An election on the agenda, owned by the Facilitator (or who stands
    in), who holds it; recorded beside the agenda when processed"""
    return AgendaItem.objects.create(
        meeting=meeting,
        position=position,
        owner=stand_ins(meeting.circle, [FACILITATOR, SECRETARY])
        .order_by("pk")
        .first(),
        label=gettext("Election: %(role)s") % {"role": role.name},
        is_election=True,
        role=role,
    )


def callable_roles():
    """The roles an ad hoc tactical meeting may invite, with their Role Leads,
    by circle in the organization's order"""
    order = {
        circle.pk: index for index, circle in enumerate(Role.objects.depth_first())
    }
    roles = (
        Role.objects
        .active()
        .exclude(circle=None)
        .select_related("circle")
        .prefetch_related(
            Prefetch(
                "assignments",
                queryset=Assignment.objects
                .current()
                .for_display()
                .select_related("user"),
                to_attr="current_assignments",
            )
        )
    )
    roles = sorted(
        (role for role in roles if role.circle_id in order),
        key=lambda role: (order[role.circle_id], role.position, role.name),
    )
    # Who fills the roles without anybody assigned
    leads = {}
    for role in roles:
        role.filled_by = [] if role.current_assignments else filled_by(role, leads)
    return roles


def invitees(roles):
    """The people invited with the roles, each once with their roles, focus
    and as what they fill it without being assigned: the Role Leads, the
    Circle Leads of a role without anybody assigned (1.4.2), for the
    Secretary and the Facilitator the other one first (5.3.6)"""
    focus = {
        (assignment.user_id, assignment.role_id): assignment.focus
        for assignment in Assignment.objects.current().filter(role__in=roles)
    }
    people, leads = {}, {}
    for role in roles:
        filled_as = filled_by(role, leads).label
        for user in role_leads(role):
            key = (user.pk, role.pk)
            people.setdefault(user, []).append((
                role,
                focus.get(key),
                None if key in focus else filled_as,
            ))
    return sorted(people.items(), key=lambda item: str(item[0]).lower())


def tactical_call(request):
    """An ad hoc tactical meeting, called by anybody: the roles first, then
    who of their Role Leads is invited (constitution 3.1)"""
    data = request.POST if request.method == "POST" else request.GET
    chosen = list(
        Role.objects
        .active()
        .exclude(circle=None)
        .filter(pk__in=[pk for pk in data.getlist("role") if pk.isdigit()])
        .select_related("circle")
    )
    people = invitees(chosen)
    # The caller fills one of the roles at least (also as Circle Lead of an
    # unfilled one, 1.4.2)
    error = (
        gettext("You don't hold any of these roles.")
        if chosen and all(user != request.user for user, _roles in people)
        else None
    )
    if request.method == "POST" and chosen and not error:
        # Submitted twice, or started again while it runs: that one (one
        # request after the other, the caller's row locked)
        User.objects.select_for_update().filter(pk=request.user.pk).exists()
        for running in (
            Meeting.objects
            .running()
            .filter(kind=Meeting.TACTICAL, circle=None, called_by=request.user)
            .prefetch_related("invited_roles")
        ):
            if set(running.invited_roles.all()) == set(chosen):
                return redirect(running)
        checked = set(data.getlist("attendee"))
        meeting = Meeting.objects.create(
            kind=Meeting.TACTICAL,
            called_by=request.user,
            secretary=request.user,
            started_at=timezone.now(),
        )
        meeting.invited_roles.set(chosen)
        meeting.attendees.set([
            request.user,
            *(user for user, _roles in people if str(user.pk) in checked),
        ])
        return redirect(meeting)
    choosing = not chosen or bool(error) or "change" in data
    return render(
        request,
        "meetings/tactical_call.html",
        {
            "choosing": choosing,
            "chosen": chosen,
            "chosen_pks": {role.pk for role in chosen},
            "error": error,
            "groups": [
                (circle, list(roles))
                for circle, roles in groupby(
                    callable_roles(), key=lambda role: role.circle
                )
            ]
            if choosing
            else [],
            "people": people,
        },
    )


@require_POST
def meeting_step(request, pk):
    """The step of a meeting: the rounds around the agenda"""
    meeting = runnable_meeting(request, pk)
    if request.POST.get("step") in dict(meeting.steps):
        meeting.step = request.POST["step"]
        meeting.save(update_fields=["step"])
    return redirect(meeting)


def meeting_attendees(request, pk):
    """The attendees (e.g. in a modal); the secretary invites somebody or
    removes them, the modal shows the list again"""
    if request.method == "POST":
        meeting = runnable_meeting(request, pk)
        user = get_object_or_404(User.objects.active(), pk=request.POST.get("user"))
        if request.POST.get("action") == "remove":
            meeting.attendees.remove(user)
        else:
            meeting.attendees.add(user)
        if not is_modal(request):
            return redirect(meeting)
    meeting = get_object_or_404(Meeting.objects.select_related("circle"), pk=pk)
    runs = meeting.is_running and can_run(request.user, meeting)
    return render(
        request,
        "meetings/attendees.html",
        {
            "meeting": meeting,
            "attendees": meeting.attendees.order_by("full_name", "email"),
            "can_run": runs,
            "invitable": User.objects
            .active()
            .exclude(pk__in=meeting.attendees.values("pk"))
            .order_by("full_name", "email")
            if runs
            else None,
        },
    )


class MeetingForm(ModelForm):
    class Meta:
        model = Meeting
        fields = ["minutes"]
        labels = {"minutes": _("Notes")}


def meeting_update(request, pk):
    """The meeting's notes, saved while the secretary types (autosaving())"""
    meeting = runnable_meeting(request, pk)
    form = MeetingForm(request.POST or None, instance=meeting)
    if form.is_valid():
        # Only the notes: the meeting's step, item or end may have changed
        # meanwhile (they're autosaved while typing)
        form.save(commit=False).save(update_fields=["minutes"])
        if autosaving(request):
            return HttpResponse(status=204)
        return redirect(meeting)
    return render(
        request,
        "generic/object_form.html",
        {
            "title": gettext("Edit %(meeting)s") % {"meeting": meeting},
            "form": form,
            "cancel_url": meeting.get_absolute_url(),
        },
    )


def meeting_secretary(request, pk):
    """Somebody taking part takes over as the meeting's secretary, e.g.
    standing in for a late Secretary (5.3.6); those who aren't acting as
    the circle's Secretary are asked first (in a modal)"""
    meeting = get_object_or_404(Meeting.objects.select_related("circle"), pk=pk)
    if not (right := can_take_over(request.user, meeting)):
        raise PermissionDenied
    if request.method != "POST":
        return render(
            request,
            "generic/confirm.html",
            {
                "question": gettext("Take over as the meeting's secretary?"),
                "help": gettext("You aren't the circle's Secretary. Take over anyway?"),
                "submit_label": gettext("Take over"),
                "submit_class": "btn-primary",
                "right": right,
                "cancel_url": meeting.get_absolute_url(),
            },
        )
    if meeting.is_running:
        meeting.secretary = request.user
        meeting.save(update_fields=["secretary"])
    return redirect(meeting)


def meeting_end(request, pk):
    """Ending the meeting; with unprocessed agenda items asked first (in a
    modal)"""
    meeting = runnable_meeting(request, pk, running=False)
    if request.method != "POST":
        count = meeting.agenda_items.filter(is_completed=False).count()
        return render(
            request,
            "generic/confirm.html",
            {
                "question": gettext("End the meeting?"),
                "help": (
                    ngettext(
                        "%(count)s agenda item hasn't been processed yet: a"
                        " proposal waits for the next meeting, a tension goes"
                        " into the circle's inbox.",
                        "%(count)s agenda items haven't been processed yet:"
                        " proposals wait for the next meeting, tensions go"
                        " into the circle's inbox.",
                        count,
                    )
                    if meeting.circle_id
                    # Ad hoc: no inbox (decided 2026-12-02)
                    else ngettext(
                        "%(count)s agenda item hasn't been processed yet: it"
                        " ends with the meeting.",
                        "%(count)s agenda items haven't been processed yet:"
                        " they end with the meeting.",
                        count,
                    )
                )
                % {"count": count},
                "submit_label": gettext("End the meeting"),
                "submit_class": "btn-primary",
                "cancel_url": meeting.get_absolute_url(),
            },
        )
    if meeting.is_running:
        end_meeting(meeting)
        # Celebrated once (meetings/_celebration.html)
        return redirect(f"{meeting.get_absolute_url()}?celebrate=1")
    return redirect(meeting)


# Agenda ######################################################################


def agenda_context(request, meeting):
    circle = meeting.circle
    runs = can_run(request.user, meeting)
    takes_over = can_take_over(request.user, meeting)
    can_add = can_add_items(request.user, meeting)
    items = list(meeting.agenda_items.select_related("owner", "proposal"))
    for item in items:
        # The secretary processes an item by clicking its row
        item.can_process = (
            runs
            and meeting.is_running
            and not item.is_completed
            and item.pk != meeting.active_item_id
        )
        # Those running the meeting stay in it, the attendees read the
        # proposal on its page
        item.links_out = bool(item.proposal) and not (runs and meeting.is_running)
        # A completed item's row leads to its result (_results.html), shown
        # while processing the tensions
        item.has_result = (
            meeting.kind == Meeting.TACTICAL
            and meeting.is_running
            and meeting.step == "tensions"
            and item.is_completed
            and bool(item.outcome or item.link)
        )
        item.can_remove = (
            can_add
            and (runs or item.owner_id == request.user.pk)
            and not item.is_completed
            # Reopened to correct it: the decided proposal or the outcome
            # stays (decided 2026-12-04)
            and not (item.proposal and item.proposal.status != Proposal.IN_MEETING)
            and not (item.outcome or item.link)
        )
    context = {
        "meeting": meeting,
        "agenda": items,
        # Tactical meetings stack the completed items' results (_results.html)
        "results": [item for item in items if item.has_result],
        "can_run": runs,
        "can_take_over": takes_over,
        # Ending the meeting asks first while some aren't processed
        "open_items": sum(1 for item in items if not item.is_completed),
        "can_add_items": can_add,
    }
    if can_add and meeting.kind == Meeting.GOVERNANCE:
        on_agenda = [item.proposal_id for item in items if item.proposal_id]
        # Nor copies of those on it (a copy taken off it is its copier's
        # draft): one of them is processed
        on_agenda += Proposal.objects.filter(copied_from__in=on_agenda).values_list(
            "pk", flat=True
        )
        # Not others' proposals whose copy is on the agenda or waits for a
        # meeting (agenda_add()): that one is brought instead; the proposer
        # brings their own, e.g. edited since (decided 2026-12-02)
        on_agenda += (
            Proposal.objects
            .filter(copies__status=Proposal.IN_MEETING)
            .exclude(proposer=request.user)
            .values_list("pk", flat=True)
        )
        # One's own proposals, also async ones (re-proposed at the meeting,
        # 5.3): others ask their proposers by requesting a meeting. Those
        # running the meeting also bring others' proposals waiting for one
        # or async, set apart (the proposer asked them, isn't there)
        waiting = Q(status__in=[Proposal.IN_MEETING, Proposal.PUBLISHED])
        own = Q(proposer=request.user) & (waiting | Q(status=Proposal.DRAFT))
        addable = (
            Proposal.objects
            .filter(circle=circle)
            .filter(own | waiting if runs else own)
            .exclude(pk__in=on_agenda)
            # Empty drafts have nothing to bring, the tension's field adds one
            .exclude(status=Proposal.DRAFT, tension="", instructions=[])
            .select_related("proposer")
            .order_by("status", "-created_at")
        )
        context["addable_proposals"] = addable
        context["own_proposals"] = [
            p for p in addable if p.proposer_id == request.user.pk
        ]
        context["others_proposals"] = [
            p for p in addable if p.proposer_id != request.user.pk
        ]
        if runs:
            # Elections not due yet, e.g. before a term ends, or roles
            # elected by policy: those running it put them on the agenda
            context["electable_roles"] = elected_roles([circle]).exclude(
                pk__in=[
                    item.role_id
                    for item in items
                    if item.is_election and not item.is_completed
                ]
            )
    return context


@require_POST
def agenda_add(request, pk):
    # Locked: added twice at the same moment, the second one sees the first's
    # item, e.g. an election (ATOMIC_REQUESTS holds the lock until the
    # request ends); the structure first, the proposal added takes it
    # (``lock_structure()``)
    lock_structure()
    meeting = get_object_or_404(
        Meeting.objects.select_related("circle").select_for_update(
            of=("self",), no_key=True
        ),
        pk=pk,
    )
    context = agenda_context(request, meeting)
    if not context["can_add_items"]:
        raise PermissionDenied
    position = max((item.position for item in context["agenda"]), default=0) + 1
    if proposal_id := request.POST.get("proposal"):
        if "addable_proposals" not in context:
            raise PermissionDenied  # Tactical meetings don't process proposals
        changed = gettext("The proposal has changed meanwhile.")
        if (
            not context["addable_proposals"].filter(pk=proposal_id).exists()
            and Proposal.objects
            .visible_to(request.user)
            .filter(pk=proposal_id, circle=meeting.circle)
            .filter(
                ~Q(status__in=[Proposal.DRAFT, Proposal.PUBLISHED, Proposal.IN_MEETING])
                | (Q(copies__status=Proposal.IN_MEETING) & ~Q(proposer=request.user))
            )
            .exists()
        ):
            # Adopted, withdrawn or its copy brought in since the page
            # offered it: a 404 would be dropped silently (htmx)
            messages.error(request, changed)
            return redirect(meeting)
        proposal = get_object_or_404(context["addable_proposals"], pk=proposal_id)
        status = proposal.status
        if locked_status(proposal) != status:
            # Adopted or withdrawn by another request meanwhile
            messages.error(request, changed)
            return redirect(meeting)
        if status == Proposal.PUBLISHED and proposal.proposer_id != request.user.pk:
            # Somebody else's async proposal: the meeting works on a copy of
            # their own, like their own draft brought in; the published one
            # goes on, conflicting once the copy is adopted (decided
            # 2026-11-29)
            proposal = Proposal(
                circle=proposal.circle,
                proposer=request.user,
                role=proposer_roles(request.user, proposal.circle).first(),
                tension=proposal.tension,
                instructions=proposal.instructions,
                names=proposal.names,
                created_at=timezone.now(),
                copied_from=proposal,
                # Created waiting, on this agenda
                status=Proposal.IN_MEETING,
                meeting=meeting,
            )
            proposal.save()
            status = Proposal.DRAFT
        elif status in {Proposal.DRAFT, Proposal.PUBLISHED}:
            # Brought into the meeting: a draft isn't private anymore, an
            # async proposal's acceptance period ends
            if not transition(
                proposal, Proposal.IN_MEETING, from_={status}, meeting=meeting
            ):
                messages.error(request, changed)
                return redirect(meeting)
        else:
            # Waiting: on an agenda, no more requests or taking them back,
            # the meeting may amend it (process.response_kinds())
            proposal.meeting = meeting
            proposal.async_paused_at = None
            proposal.save(update_fields=["meeting", "async_paused_at"])
        AgendaItem.objects.create(
            meeting=meeting,
            position=position,
            owner=request.user,
            proposal=proposal,
            proposal_status=status,
            label=Truncator(str(proposal)).chars(500),
        )
    elif role_id := request.POST.get("election"):
        if "electable_roles" not in context:
            raise PermissionDenied
        if role := context["electable_roles"].filter(pk=role_id).first():
            add_election(meeting, role, position)
        else:
            # On the agenda or archived since the page offered it
            messages.error(request, gettext("The election can't be added anymore."))
    elif label := request.POST.get("label", "").strip():
        label, owner = owner_from_label(meeting, label)
        AgendaItem.objects.create(
            meeting=meeting,
            position=position,
            owner=owner or request.user,
            label=label[:500],
        )
    return redirect(meeting)


# "Knives – Eve": the agenda shows items like this, the secretary adds
# others' items the same way
OWNER_TRAILER = re.compile(r"^(.*\S)\s+[-–—]\s+([^-–—]*\S)\s*$")


def owner_from_label(meeting, label):
    """The label without the trailer naming its owner and the owner, if
    the name is unique among the circle's members, the attendees and the
    people filling the invited roles (full, first or short name); else the
    label as typed and None"""
    if not (match := OWNER_TRAILER.match(label)):
        return label, None
    name = match[2].casefold()
    people = (
        User.objects
        .active()
        .filter(
            Q(pk__in=meeting.attendees.values("pk"))
            | Q(pk__in=filling(meeting.invited_roles.all()))
            | (
                Q(pk__in=members(meeting.circle).values("pk"))
                if meeting.circle
                else Q()
            )
        )
        .distinct()
    )
    found = [
        user
        for user in people
        if name
        in {
            user.full_name.casefold(),
            user.full_name.split(" ")[0].casefold(),
            user.get_short_name().casefold(),
            user.email.split("@")[0].casefold(),
        }
    ]
    return (match[1], found[0]) if len(found) == 1 else (label, None)


@require_POST
def agenda_remove(request, pk):
    # Not from a meeting ended meanwhile (``end_meeting()`` holds the lock)
    lock_structure()
    item = get_object_or_404(
        AgendaItem.objects.select_related("meeting__circle", "proposal"), pk=pk
    )
    context = agenda_context(request, item.meeting)
    if not next((i.can_remove for i in context["agenda"] if i.pk == item.pk), False):
        raise PermissionDenied
    proposal = item.proposal
    if proposal and proposal.status != locked_status(proposal):
        # Adopted or discarded by the other person running the meeting
        # meanwhile: it stays on the agenda with its decision
        messages.error(request, gettext("The proposal has changed meanwhile."))
        return redirect(item.meeting)
    if proposal and proposal.status == Proposal.IN_MEETING:
        # Back where it was, not amended in this meeting anymore: a draft
        # stays private, one waiting for a meeting (also a tension turned
        # into a proposal here) waits for the next one, an async proposal
        # continues with its deadline unless the meeting processed (maybe
        # amended) it: then its proposer gets it as a draft, publishing it
        # again starts a new round (brought to a meeting, it left the async
        # process, 5.3)
        to = item.proposal_status or Proposal.IN_MEETING
        if to == Proposal.PUBLISHED and item.step:
            to = Proposal.DRAFT
        # Somebody took it on in the meeting: back to who proposed it
        fields = given_back(proposal)
        owner = fields.get("proposer", proposal.proposer)
        if to == Proposal.PUBLISHED and "role" in fields:
            # Without the role they choose, it wouldn't pass async: their
            # draft (decided 2026-12-10)
            to = Proposal.DRAFT
        if to == Proposal.DRAFT and (owner is None or not owner.is_active):
            # Nobody would see the draft (decided 2026-12-07), its copies
            # stay (decided 2026-12-09)
            to = Proposal.WITHDRAWN
            fields = {"keep_copies": True}
        if to == Proposal.IN_MEETING:
            # Waiting three months again for a meeting which gets to it
            # (decided 2026-12-09)
            fields["meeting"] = None
            fields["waiting_since"] = timezone.now()
            for field, value in fields.items():
                setattr(proposal, field, value)
            proposal.save(update_fields=list(fields))
        else:
            # Published again, it follows its roles moved to another circle
            # meanwhile or has its conflicts checked (transition())
            transition(proposal, to, from_={Proposal.IN_MEETING}, **fields)
            if proposal.status == Proposal.PUBLISHED and everybody_consented(proposal):
                # Like the requests for a meeting taken back: adopted at once,
                # not by the hourly task (decided 2026-12-10)
                try_adopting(proposal)
        if to in {Proposal.DRAFT, Proposal.IN_MEETING}:
            # Its roles moved to another circle meanwhile, it follows them
            follow(proposal)
    item.delete()
    return redirect(item.meeting)


@require_POST
def agenda_order(request, pk):
    """The secretary drags the agenda's items into an order (the agenda's
    drag handles, frontend/sortable.js): their IDs in the new order, missing
    ones keep their order after them"""
    meeting = runnable_meeting(request, pk)
    items = {item.pk: item for item in meeting.agenda_items.all()}
    ids = [
        int(value)
        for value in request.POST.getlist("ids")
        if value.isdigit() and int(value) in items
    ]
    order = [*dict.fromkeys(ids), *(pk for pk in items if pk not in ids)]
    for position, item_pk in enumerate(order, 1):
        if items[item_pk].position != position:
            items[item_pk].position = position
            items[item_pk].save(update_fields=["position"])
    return redirect(meeting)


@require_POST
def agenda_move(request, pk):
    """Moves an agenda item up or down"""
    item = get_object_or_404(
        AgendaItem.objects.select_related("meeting__circle"), pk=pk
    )
    meeting = item.meeting
    if not meeting.is_running or not can_run(request.user, meeting):
        raise PermissionDenied
    items = list(meeting.agenda_items.all())
    index = items.index(item)
    other = index + (-1 if request.POST.get("direction") == "up" else 1)
    if 0 <= other < len(items):
        items[index], items[other] = items[other], items[index]
        for position, agenda_item in enumerate(items, 1):
            if agenda_item.position != position:
                agenda_item.position = position
                agenda_item.save(update_fields=["position"])
    return redirect(meeting)
