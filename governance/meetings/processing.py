"""Processing the agenda of a governance meeting, see section 4 of SPEC.md

The facilitator and the secretary go through the steps of integrative
decision-making; the app guides them but doesn't enforce the steps. The
secretary amends the proposal (``drafting.can_edit``). Objections aren't
recorded: the facilitator tests them in the objection round, the meeting's
notes keep what matters.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import transaction
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.http import require_POST

from governance.locking import lock_structure
from governance.meetings.access import autosaving, can_run
from governance.meetings.elections import records_election
from governance.meetings.models import STEP_CHOICES, AgendaItem, Meeting, Tension
from governance.proposals.instructions import ProposalError, adopt, problems
from governance.proposals.models import Proposal
from governance.proposals.process import check_role, withdraw
from governance.roles.permissions import proposer_roles


STEPS = [key for key, _label in STEP_CHOICES]


def running_item(request, pk, *, governance=False, tactical=False):
    """An agenda item of a running meeting, for its facilitator or secretary
    (``governance``: proposals are only processed in governance meetings,
    ``tactical``: outcomes only in tactical meetings)"""
    # Checked under the structure's lock, which ending the meeting holds:
    # ended while this request waited, nothing changes after its outputs
    # went out (ATOMIC_REQUESTS holds it until the request ends)
    lock_structure()
    item = get_object_or_404(
        AgendaItem.objects.select_related("meeting__circle", "proposal"), pk=pk
    )
    meeting = item.meeting
    if not meeting.is_running or not can_run(request.user, meeting):
        raise PermissionDenied
    if governance and meeting.kind != Meeting.GOVERNANCE:
        raise PermissionDenied
    if tactical and meeting.kind != Meeting.TACTICAL:
        raise PermissionDenied
    return item


@require_POST
def item_process(request, pk):
    """Makes the item the current one, in the step processing the agenda"""
    item = running_item(request, pk)
    meeting = item.meeting
    meeting.current_item = item
    meeting.step = meeting.processing_step
    meeting.save(update_fields=["current_item", "step"])
    if item.proposal and not item.step:
        item.step = STEPS[0]
        item.save(update_fields=["step"])
    return redirect(item.meeting)


@require_POST
def item_step(request, pk):
    item = running_item(request, pk, governance=True)
    if (step := request.POST.get("step")) in STEPS:
        item.step = step
        item.save(update_fields=["step"])
    return redirect(item.meeting)


@require_POST
def item_reopen(request, pk):
    """A completed item becomes the current one again, e.g. to correct its
    outcome; only in tactical meetings: a governance meeting's decisions are
    applied, the next items start from them, elections are added again
    (decided 2026-12-13)"""
    item = running_item(request, pk, tactical=True)
    item.is_completed = False
    item.save(update_fields=["is_completed"])
    meeting = item.meeting
    meeting.current_item = item
    meeting.step = meeting.processing_step
    meeting.save(update_fields=["current_item", "step"])
    return redirect(item.meeting)


@require_POST
def item_complete(request, pk):
    item = running_item(request, pk)
    if not records_election(item.meeting, item):
        # An election is recorded, or skipped: removed from the agenda or
        # left open, the next item processed (decided 2026-12-08)
        item.complete()
    return redirect(item.meeting)


@require_POST
def item_to_proposal(request, pk):
    """An agenda item's tension becomes a proposal, amended by the secretary"""
    item = running_item(request, pk, governance=True)
    # Locked: sent twice at the same moment, the second one sees the first's
    # proposal (ATOMIC_REQUESTS holds the lock until the request ends); the
    # structure first, saving the proposal takes it (``lock_structure()``)
    lock_structure()
    item.proposal_id = (
        AgendaItem.objects
        .select_for_update()
        .values_list("proposal", flat=True)
        .get(pk=item.pk)
    )
    if item.proposal_id or item.is_election:
        # Elections are recorded beside the agenda (decided 2026-12-08)
        return redirect(item.meeting)
    tension = Tension.objects.filter(agenda_item=item).first()
    with transaction.atomic():
        proposer = item.owner or request.user
        item.proposal = Proposal.objects.create(
            circle=item.meeting.circle,
            proposer=proposer,
            # The secretary changes it in the tension form if needed
            role=proposer_roles(proposer, item.meeting.circle).first(),
            # With the description of a tension from the inbox
            tension="\n\n".join(
                filter(None, [item.label, getattr(tension, "description", "")])
            ),
            status=Proposal.IN_MEETING,
            meeting=item.meeting,
            created_at=timezone.now(),
        )
        item.step = STEPS[0]
        item.save(update_fields=["proposal", "step"])
        if tension:
            # Out of the inbox with its proposal, also when the item is
            # removed from the agenda and the proposal waits for a meeting
            tension.proposal = item.proposal
            tension.save(update_fields=["proposal"])
    # Amended right here, in the meeting
    return redirect(item.meeting)


def check_proposer(proposal):
    """Proposals come from roles, also those of guests (5.3.1); failing,
    with the conflicts the panel shows first: the role may be missing
    because of them, e.g. moved away (decided 2026-12-08)"""
    try:
        check_role(proposal)
    except ProposalError as exc:
        raise ProposalError([*problems(proposal), *exc.problems]) from None


@require_POST
def item_adopt(request, pk):
    item = running_item(request, pk, governance=True)
    proposal = item.proposal
    if proposal is None or proposal.status == Proposal.ADOPTED:
        raise PermissionDenied
    try:
        with transaction.atomic():
            check_proposer(proposal)
            proposal.meeting = item.meeting
            adopt(proposal)
            item.complete()
    except ProposalError as exc:
        for problem in exc.problems:
            messages.error(request, problem)
    else:
        messages.success(request, gettext("The proposal is adopted."))
    return redirect(item.meeting)


@require_POST
def item_discard(request, pk):
    """The meeting discards the item's proposal (5.3.1, 5.3.4): withdrawn,
    its proposer may draft it again"""
    item = running_item(request, pk, governance=True)
    proposal = item.proposal
    if proposal is None or proposal.status != Proposal.IN_MEETING:
        raise PermissionDenied
    with transaction.atomic():
        withdraw(proposal)
        item.complete()
    messages.success(request, gettext("The proposal has been withdrawn."))
    return redirect(item.meeting)


@require_POST
def item_outcome(request, pk):
    """The outcome of a tension in a tactical meeting; saved while typing
    (``autosaving()``, the others see it), "Save and done" completes it;
    not in governance meetings, where it would complete proposals and
    elections unprocessed"""
    item = running_item(request, pk, tactical=True)
    item.outcome = request.POST.get("outcome", "").strip()
    item.link = request.POST.get("link", "").strip()
    # A link or nothing: the model's URLField, also its length
    try:
        AgendaItem._meta.get_field("link").clean(item.link, item)
    except ValidationError:
        valid = False
    else:
        valid = not item.link or item.link.startswith(("https://", "http://"))
    if autosaving(request):
        item.save(update_fields=["outcome", "link"] if valid else ["outcome"])
        return HttpResponse(status=204)
    if not valid:
        messages.error(request, gettext("Enter a valid link starting with https://."))
        return redirect(item.meeting)
    item.save(update_fields=["outcome", "link"])
    item.complete()
    return redirect(item.meeting)
