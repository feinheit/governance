"""When running meetings were last active, and ending the inactive ones

Changes to the meeting, its attendees, agenda and elections
and to the proposals processed in it are activity; following it on the
screen isn't. Nobody has to remember to end a meeting: hourly_tasks ends
those inactive for hours, starting a meeting in the circle too.
"""

import datetime as dt
from functools import partial

from django.db import transaction
from django.db.models import Q
from django.db.models.functions import Coalesce
from django.db.models.signals import m2m_changed, post_delete, post_save
from django.utils import timezone

from governance.locking import lock_structure
from governance.meetings.models import AgendaItem, Election, Meeting
from governance.notifications import mails
from governance.proposals.models import Proposal


INACTIVITY = dt.timedelta(hours=3)


def touch(meetings):
    meetings.running().update(active_at=timezone.now())


def meeting_changed(sender, instance, **kwargs):
    touch(Meeting.objects.filter(pk=instance.pk))


def part_changed(sender, instance, **kwargs):
    touch(Meeting.objects.filter(pk=instance.meeting_id))


def proposal_changed(sender, instance, **kwargs):
    touch(
        Meeting.objects.filter(
            Q(pk=instance.meeting_id) | Q(agenda_items__proposal=instance)
        )
    )


def connect():
    post_save.connect(meeting_changed, sender=Meeting)
    m2m_changed.connect(meeting_changed, sender=Meeting.attendees.through)
    for model in [AgendaItem, Election]:
        post_save.connect(part_changed, sender=model)
        post_delete.connect(part_changed, sender=model)
    post_save.connect(proposal_changed, sender=Proposal)


@transaction.atomic
def end_meeting(meeting, at=None, *, closed_by=None, inactive_before=None):
    """Ends the meeting, its outputs go out by mail; a circle which lost its
    last roles in it turns back into a role now. Once: ending it twice at
    the same moment (two people, somebody and the hourly task) waits for
    the first, adopting in it too; returns whether it ended it.
    ``closed_by``: the proposal removing its circle or turning it back into
    a role, which the outputs name; ``inactive_before``: only when inactive
    since, checked under the lock (the hourly task)"""
    from governance.meetings.elections import announce_elections
    from governance.meetings.tensions import return_to_inbox
    from governance.proposals.instructions import revert_after_meeting
    from governance.proposals.process import follow, given_back, withdraw_copies

    lock_structure()
    ended_at, active_at = (
        Meeting.objects
        .select_for_update()
        .values_list("ended_at", Coalesce("active_at", "started_at"))
        .get(pk=meeting.pk)
    )
    if ended_at:
        meeting.ended_at = ended_at
        return False
    if inactive_before and active_at >= inactive_before:
        # Active while the hourly task waited for the lock, e.g. an adoption
        return False
    meeting.ended_at = at or timezone.now()
    meeting.current_item = None
    meeting.save(update_fields=["ended_at", "current_item"])
    # Those left waiting for the next meeting wait from now on
    meeting.proposals.filter(status=Proposal.IN_MEETING).update(
        waiting_since=meeting.ended_at
    )
    # Items with an outcome or a link are processed, also without "Done":
    # in the outputs, not back in the inbox (decided 2026-12-13)
    meeting.agenda_items.filter(is_completed=False).exclude(outcome="", link="").update(
        is_completed=True
    )
    # Unprocessed tensions go (back) into the circle's inbox
    return_to_inbox(meeting, closed_by)
    # Copies left on the agenda whose original was decided while it ran
    # are withdrawn now, like those waiting (decided 2026-12-02); not when
    # the housekeeping withdrew it, the copy carries it on (decided
    # 2026-12-09)
    for copy in meeting.proposals.filter(
        status=Proposal.IN_MEETING,
        copied_from__status__in=[Proposal.ADOPTED, Proposal.WITHDRAWN],
        copied_from__orphaned=False,
    ).select_related("copied_from"):
        withdraw_copies(copy.copied_from)
    # Those somebody took on go back to who proposed them, like removed
    # from the agenda (decided 2026-12-09)
    for proposal in meeting.proposals.filter(
        status=Proposal.IN_MEETING, taken_on_from__isnull=False
    ).select_related("taken_on_from"):
        fields = given_back(proposal)
        for field, value in fields.items():
            setattr(proposal, field, value)
        proposal.save(update_fields=list(fields))
    # Those left on the agenda follow their roles moved to another circle
    # while it ran, like removed from it; before the circle turns back
    # into a role, which withdraws those left in it
    for proposal in meeting.proposals.filter(status=Proposal.IN_MEETING).select_related(
        "circle", "proposer", "meeting"
    ):
        follow(proposal)
    # Not the elections of core roles archived by turning back
    revert_after_meeting(meeting)
    announce_elections(meeting)
    transaction.on_commit(partial(mails.meeting_ended, meeting, closed_by))
    return True


def end_inactive_meetings(meetings=None):
    """Ends the meetings inactive for hours with their last activity"""
    cutoff = timezone.now() - INACTIVITY
    if meetings is None:
        meetings = Meeting.objects.all()
    inactive = meetings.running().filter(
        Q(active_at__lt=cutoff) | Q(active_at=None, started_at__lt=cutoff)
    )
    count = 0
    for meeting in inactive:
        count += end_meeting(
            meeting, meeting.active_at or meeting.started_at, inactive_before=cutoff
        )
    return count
