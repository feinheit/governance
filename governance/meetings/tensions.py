"""The circles' tension inboxes: tensions noted before a meeting, put on its
agenda by their owners or the meeting's secretary

The circle's members see the inbox and add to it, private tensions only
their owners. A tension on an agenda
leaves the inbox; removing the item or ending the meeting without
processing it puts it back (``return_to_inbox()``), also items typed in
the meeting.
"""

import datetime as dt

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.text import Truncator
from django.utils.translation import gettext, gettext_lazy as _

from governance.accounts.models import User
from governance.forms import ModelForm, next_url
from governance.locking import lock_structure
from governance.meetings.access import can_add_items, can_run
from governance.meetings.models import AgendaItem, Meeting, Tension
from governance.roles.models import Assignment, Role
from governance.roles.permissions import (
    ALLOWED,
    acting_secretaries,
    as_admin,
    is_member,
    members,
)


# Tensions in the inbox longer are collapsed
OLDER = dt.timedelta(days=91)


def can_use_inbox(user, circle):
    """The circle's members see its inbox and add to it"""
    if circle is None or not circle.is_circle or circle.archived_on:
        return ""
    if is_member(user, circle):
        return ALLOWED
    return as_admin(user)


def locked(request, tensions):
    """Changed or deleted: waits for a request adding it to an agenda or
    drafting it at the same moment and sees the result, instead of putting
    it back into the inbox (ATOMIC_REQUESTS holds the lock until the request
    ends)"""
    tensions = tensions.select_related("circle", "owner")
    if request.method in {"POST", "PATCH", "DELETE"}:
        # The structure first, an adoption may move them (``lock_structure()``)
        lock_structure()
        tensions = tensions.select_for_update(of=("self",))
    return tensions


def left(tension):
    """Its owner isn't a member of the circle anymore (or it has none,
    ``return_to_inbox()``): nobody else would use it"""
    return tension.owner is None or not is_member(tension.owner, tension.circle)


def can_change(user, tension):
    """Its owner changes or deletes it while it's in the inbox (not admins,
    like drafts), the circle's members and acting Secretary those left
    (not private ones, decided 2026-12-10)"""
    if tension.agenda_item_id is not None or tension.proposal_id is not None:
        return ""
    if tension.owner_id == user.pk:
        return ALLOWED
    if not tension.is_private and left(tension):
        circle = tension.circle
        if (
            is_member(user, circle)
            or acting_secretaries(circle).filter(pk=user.pk).exists()
        ):
            return ALLOWED
    return ""


# The same people
can_delete = can_change


def circles_for(tension):
    """The circles whose inboxes the tension goes into, or moves to while
    it's in one: those of its owner (members, not admins: they'd get all),
    in the organization's order, and its own; only its own once its owner
    left"""
    only_own = tension.circle_id and left(tension)
    return [
        circle
        for circle in Role.objects.depth_first()
        if circle.pk == tension.circle_id
        or (
            not only_own
            and tension.owner is not None
            and is_member(tension.owner, circle)
        )
    ]


def split_older(tensions):
    """The inbox's tensions, newest first, and those older than three
    months (collapsed)"""
    cutoff = timezone.now() - OLDER
    tensions = sorted(tensions, key=lambda t: t.created_at, reverse=True)
    return (
        [t for t in tensions if t.created_at >= cutoff],
        [t for t in tensions if t.created_at < cutoff],
    )


def inbox(user, meeting):
    """The tensions of the circle's inbox the user puts on the meeting's
    agenda: their own, the secretary's those of the attendees (who were
    invited rather than who is there), grouped by owner. The agenda is
    built in the meeting by its participants (constitution 3.x, 5.4.4):
    the inbox only notes tensions, the secretary adds a person's when they
    name them"""
    if not meeting.circle or not can_add_items(user, meeting):
        return Tension.objects.none()
    tensions = (
        meeting.circle.tensions
        .open()
        .select_related("owner")
        .order_by("owner__full_name", "owner__email", "created_at")
    )
    if can_run(user, meeting):
        # Private ones only their owners, those without owner the
        # secretary's (``return_to_inbox()``), like those whose owner left
        # (``left()``, decided 2026-12-10)
        return tensions.filter(
            Q(owner=user)
            | Q(owner__in=meeting.attendees.all(), is_private=False)
            | Q(owner=None)
            | (~Q(owner__in=members(meeting.circle).values("pk")) & Q(is_private=False))
        )
    return tensions.filter(owner=user)


def members_until_today(circle):
    """The circle's members; removed while its meeting ran (the meeting ends
    after the removal ended the assignments), those who held its roles
    until today"""
    if not circle.archived_on:
        return members(circle)
    day = timezone.localdate()
    return User.objects.active().filter(
        pk__in=Assignment.objects.filter(
            Q(starts_on__isnull=True) | Q(starts_on__lte=day),
            Q(ends_on__isnull=True) | Q(ends_on__gte=day),
            role__circle=circle,
        ).values("user")
    )


def return_to_inbox(meeting):
    """The agenda's items left unprocessed when the meeting ends go into the
    circle's inbox, those of proposals wait for the next meeting anyway,
    elections are added again while they're due"""
    items = meeting.agenda_items.filter(
        is_completed=False, proposal=None, is_election=False
    )
    # Typed in the meeting (ad hoc tactical meetings have no inbox)
    typed = (
        list(items.filter(tension=None).exclude(owner=None).exclude(label=""))
        if meeting.circle
        else []
    )
    # Those captured into proposals stay out of the inbox with them, not
    # tied to the item: releasing the proposal later (deleting its draft,
    # withdrawing it) puts them back
    Tension.objects.filter(
        Q(agenda_item__is_completed=False) | ~Q(proposal=None),
        agenda_item__meeting=meeting,
    ).update(agenda_item=None)
    circle_members = set(members_until_today(meeting.circle)) if typed else set()
    for item in typed:
        # Guests' and those deactivated meanwhile couldn't use them: the
        # secretary's (decided 2026-12-04)
        Tension.objects.create(
            circle=meeting.circle,
            owner=item.owner if item.owner in circle_members else None,
            title=item.label,
        )


class TensionForm(ModelForm):
    class Meta:
        model = Tension
        fields = ["circle", "title", "description", "is_private"]

    def __init__(self, *args, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        if user and self.instance.owner_id != user.pk:
            # The members changing a former member's: private, nobody would
            # see it anymore (decided 2026-12-10)
            del self.fields["is_private"]
        # Also into the right circle's inbox instead of deleting and adding
        # it again (in the inbox, nothing hangs on it)
        circles = circles_for(self.instance)
        field = self.fields["circle"]
        field.queryset = Role.objects.filter(pk__in=[c.pk for c in circles])
        empty = [] if self.instance.circle_id else [("", "---------")]
        field.choices = empty + [(c.pk, f"{'– ' * c.depth}{c}") for c in circles]


def _done(request, circle):
    # Without a fragment: in a modal on the circle's page only changing the
    # fragment wouldn't reload the page (HX-Redirect), the modal stayed open
    return redirect(next_url(request) or circle)


def tension_form(request, pk=None, circle_pk=None):
    if pk:
        tension = get_object_or_404(locked(request, Tension.objects), pk=pk)
        circle = tension.circle
        right = can_change(request.user, tension)
    elif circle_pk:
        circle = get_object_or_404(Role, pk=circle_pk)
        tension = Tension(circle=circle, owner=request.user)
        right = can_use_inbox(request.user, circle)
    else:
        # From one's own page, into one of one's circles
        circle = None
        tension = Tension(owner=request.user)
        right = ALLOWED if circles_for(tension) else ""
    if not right:
        raise PermissionDenied
    form = TensionForm(request.POST or None, instance=tension, user=request.user)
    if form.is_valid():
        tension = form.save()
        return _done(request, tension.circle)
    return render(
        request,
        "generic/object_form.html",
        {
            "title": gettext("Tension for %(circle)s") % {"circle": circle}
            if circle
            else gettext("New tension"),
            "help": gettext(
                "In the circle's inbox, its members see it. You or the"
                " secretary put it on the agenda of a meeting, or you draft a"
                " proposal from it, private until published."
            ),
            "form": form,
            "right": right,
            "cancel_url": next_url(request)
            or (circle or request.user).get_absolute_url(),
        },
    )


def tension_delete(request, pk):
    tension = get_object_or_404(locked(request, Tension.objects), pk=pk)
    if not (right := can_delete(request.user, tension)):
        raise PermissionDenied
    if request.method == "POST":
        tension.delete()
        return _done(request, tension.circle)
    return render(
        request,
        "generic/confirm.html",
        {
            "question": gettext("Delete this tension?"),
            "help": tension.circle,
            "text": tension,
            "submit_label": gettext("Delete"),
            "right": right,
            "cancel_url": next_url(request) or tension.circle.get_absolute_url(),
        },
    )


def agenda_tensions(request, pk):
    """Putting tensions of the circle's inbox on the agenda (a modal with
    checkboxes)"""
    meeting = get_object_or_404(Meeting.objects.select_related("circle"), pk=pk)
    if not can_add_items(request.user, meeting) or not meeting.circle:
        raise PermissionDenied
    tensions = inbox(request.user, meeting)
    if request.method == "POST":
        with transaction.atomic():
            # Locked: added at the same time by somebody else (its owner and
            # the secretary), they aren't in the inbox anymore when the lock
            # is released; the structure first (``lock_structure()``)
            lock_structure()
            # Checked again: ended meanwhile (it takes the same lock), the
            # items would land on its agenda and the tensions never come back
            meeting = Meeting.objects.select_related("circle").get(pk=meeting.pk)
            if not can_add_items(request.user, meeting):
                raise PermissionDenied
            selected = tensions.filter(
                pk__in=[v for v in request.POST.getlist("tensions") if v.isdigit()]
            ).select_for_update(of=("self",))
            last = max(
                (item.position for item in meeting.agenda_items.all()), default=0
            )
            for position, tension in enumerate(selected, last + 1):
                tension.agenda_item = AgendaItem.objects.create(
                    meeting=meeting,
                    position=position,
                    owner=tension.owner,
                    label=Truncator(tension.title).chars(500),
                )
                tension.save(update_fields=["agenda_item"])
        return redirect(meeting)
    return render(
        request,
        "meetings/agenda_tensions.html",
        {
            "meeting": meeting,
            "tensions": tensions,
            "title": _("From the inbox"),
        },
    )
