"""The status changes of proposals in one place (SPEC.md, "Transitions")

``transition()`` locks the proposal, changes its status only from the
expected ones and keeps the invariants; the callers keep the mails and
the reasons. ``TRANSITIONS`` is the table, ``DRAWN`` those the diagram of
the help shows (``scripts/proposal_states.py``, ``test_transitions.py``).
"""

from django.db import transaction
from django.utils import timezone

from governance.proposals.models import Proposal


DRAFT = Proposal.DRAFT
PUBLISHED = Proposal.PUBLISHED
WAITING = Proposal.IN_MEETING
ADOPTED = Proposal.ADOPTED
WITHDRAWN = Proposal.WITHDRAWN
OPEN = {DRAFT, PUBLISHED, WAITING}

TRANSITIONS = {
    (DRAFT, PUBLISHED): "published (async)",
    (DRAFT, WAITING): "brought into a meeting",
    (PUBLISHED, DRAFT): "taken back, a conflict, followed its roles",
    (PUBLISHED, WAITING): (
        "a meeting requested, a failed async adoption, brought into a"
        " meeting by its proposer"
    ),
    (PUBLISHED, ADOPTED): "everybody consented, the deadline",
    (PUBLISHED, WITHDRAWN): "withdrawn, with its circle or role",
    (WAITING, DRAFT): (
        "three months without a meeting, removed from the agenda (a draft,"
        " or published and processed)"
    ),
    (WAITING, PUBLISHED): (
        "the requests taken back, removed from the agenda unprocessed"
    ),
    (WAITING, ADOPTED): "adopted in the meeting",
    (WAITING, WITHDRAWN): "discarded in the meeting, withdrawn, with its circle",
    (DRAFT, WITHDRAWN): "with its circle or role",
    (DRAFT, ADOPTED): "adopt() directly: scripts and tests",
}
# Those the diagram of the help shows (the others aren't steps people take)
DRAWN = set(TRANSITIONS) - {(DRAFT, WITHDRAWN), (DRAFT, ADOPTED)}


def locked_status(proposal):
    """Locks the proposal's row and reads its status again: not one adopted
    or withdrawn since the page loaded it"""
    proposal.status = (
        Proposal.objects
        .select_for_update()
        .values_list("status", flat=True)
        .get(pk=proposal.pk)
    )
    return proposal.status


@transaction.atomic
def transition(proposal, to, *, from_, **fields):
    """Changes the status to ``to`` if it's one of ``from_`` now (locked),
    with ``fields`` and the invariants; ``False`` when it isn't (changed by
    another request meanwhile)"""
    was = locked_status(proposal)
    if was not in from_:
        return False
    if (was, to) not in TRANSITIONS:
        raise RuntimeError(f"Proposals don't go from {was} to {to}.")
    now = timezone.now()
    changes = {"status": to}
    if to == WAITING:
        changes["waiting_since"] = now
    else:
        changes["waiting_since"] = changes["async_paused_at"] = None
    if to in {DRAFT, PUBLISHED}:
        changes["meeting"] = None
    if to == DRAFT and was != DRAFT:
        # A new round once published again
        changes |= {"published_at": None, "deadline": None, "responses_since": now}
    if to in {ADOPTED, WITHDRAWN}:
        changes["decided_at"] = now
    if to == WITHDRAWN:
        changes["withdrawn_as_draft"] = was == DRAFT
    changes |= fields
    for field, value in changes.items():
        setattr(proposal, field, value)
    proposal.save(
        update_fields=[
            # The foreign keys' columns
            "meeting" if field == "meeting_id" else field
            for field in changes
        ]
    )
    if to == PUBLISHED and was != DRAFT:
        # Back in the async process: published proposals don't conflict
        from governance.proposals.process import follow, recheck_conflicts

        if not follow(proposal):
            recheck_conflicts(only=[proposal])
        locked_status(proposal)
    return True
