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
    (PUBLISHED, DRAFT): (
        "taken back, a conflict, followed its roles, its copy adopted amended"
    ),
    (PUBLISHED, WAITING): (
        "a meeting requested, a failed async adoption, brought into a"
        " meeting by its proposer"
    ),
    (PUBLISHED, ADOPTED): "everybody consented, the deadline",
    (PUBLISHED, WITHDRAWN): (
        "withdrawn, with its circle or role, its copy adopted unchanged, a"
        " conflict or its copy adopted amended without a proposer signing in"
    ),
    (WAITING, DRAFT): (
        "three months without a meeting, removed from the agenda (a draft,"
        " published and processed or given back without a role), its copy"
        " adopted amended"
    ),
    (WAITING, PUBLISHED): (
        "the requests taken back, removed from the agenda unprocessed"
    ),
    (WAITING, ADOPTED): "adopted in the meeting",
    (WAITING, WITHDRAWN): (
        "discarded in the meeting, withdrawn, with its circle, a copy whose"
        " original was decided, its copy adopted unchanged, three months,"
        " removed from the agenda or its copy adopted amended without a"
        " proposer signing in"
    ),
    (DRAFT, WITHDRAWN): "with its circle or role, its copy adopted unchanged",
    (DRAFT, ADOPTED): "adopt() directly: scripts and tests",
}
# Those the diagram of the help shows (the others aren't steps people take)
DRAWN = set(TRANSITIONS) - {(DRAFT, WITHDRAWN), (DRAFT, ADOPTED)}


def locked_status(proposal, *, skip_locked=False):
    """Locks the proposal's row and reads its status again: not one adopted
    or withdrawn since the page loaded it; ``None`` with ``skip_locked``
    when another transaction holds it; after the structure's lock, like
    everything locking proposals (``lock_structure()``)"""
    from governance.locking import lock_structure

    lock_structure()
    status = (
        Proposal.objects
        .select_for_update(skip_locked=skip_locked)
        .filter(pk=proposal.pk)
        .values_list("status", flat=True)
        .first()
    )
    if status is not None:
        proposal.status = status
    return status


@transaction.atomic
def transition(proposal, to, *, from_, skip_locked=False, keep_copies=False, **fields):
    """Changes the status to ``to`` if it's one of ``from_`` now (locked),
    with ``fields`` and the invariants; ``False`` when it isn't (changed by
    another request meanwhile), with ``skip_locked`` also when another
    transaction holds it (no waiting: e.g. a proposal locked after the
    structure, which an adoption of it locks the other way round);
    ``keep_copies``: withdrawn by the housekeeping because nobody would see
    the draft, its copies stay with their copiers (decided 2026-12-09)"""
    was = locked_status(proposal, skip_locked=skip_locked)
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
    if to == DRAFT and (was == PUBLISHED or proposal.published_at):
        # Published (or waiting after it was): a new round once published
        # again; a draft brought into a meeting never had a round, its
        # comments stay
        changes |= {"published_at": None, "deadline": None, "responses_since": now}
    if to in {ADOPTED, WITHDRAWN}:
        changes["decided_at"] = now
    if to == WITHDRAWN:
        changes["withdrawn_as_draft"] = was == DRAFT
        # Its copies on a running agenda carry it on when the meeting ends
        changes["orphaned"] = keep_copies
    if overridden := set(fields) & set(changes):
        # The invariants aren't the callers' to change
        raise RuntimeError(f"transition() sets {', '.join(sorted(overridden))}.")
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
    if to in {ADOPTED, WITHDRAWN} and not keep_copies:
        # Its copies waiting for a meeting go with it (decided 2026-12-02)
        from governance.proposals.process import withdraw_copies

        withdraw_copies(proposal)
    if to == WITHDRAWN and keep_copies:
        # Only the housekeeping's (expiring, conflicting, removed from an
        # agenda): discarded, closed by a copy or withdrawn with its circle,
        # its tension was dealt with or goes up (decided 2026-12-10)
        from governance.proposals.process import release_tension

        release_tension(proposal)
    if to == PUBLISHED and was != DRAFT:
        # Back in the async process: published proposals don't conflict
        from governance.proposals.process import follow, recheck_conflicts

        if not follow(proposal):
            recheck_conflicts(only=[proposal])
        # Followed or back to the draft: the caller sees it (True means
        # changed, check the status for where it ended)
        proposal.refresh_from_db()
    return True
