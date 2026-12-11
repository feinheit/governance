"""One change of the structure after the other"""

from functools import wraps

from django.db import connection


# pg_advisory_xact_lock()'s key of lock_structure(), any number of our own
STRUCTURE_LOCK = 20261107
# lock_history()'s
HISTORY_LOCK = 20261211


def lock_structure():
    """One change of the structure after the other, until the transaction
    ends: two proposals adopted at once (a meeting and the hourly task,
    two requests) check against each other's changes, e.g. one moving a role
    into a circle whose last role the other removes. Adopting is rare,
    waiting a moment doesn't matter.

    Always before locking rows an adoption changes (proposals, tensions,
    agenda items, meetings): an adoption holds it while it changes other
    proposals (following their roles, conflicting, closed with their
    circle), a request holding one of their rows and waiting for it
    would deadlock with it (``locked_status()``, ``Proposal.lock()``).
    Taken again in the same transaction, it's the same lock."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [STRUCTURE_LOCK])


def lock_history():
    """One update of the history's changes after the other, until the
    transaction ends: each deletes the days it recomputes and inserts them
    again, two at once (two requests' ``update_today()``, an adoption)
    inserted them twice. Its own lock: an adoption takes it while holding
    the structure's, the updates after a request only this one"""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [HISTORY_LOCK])


def locking_structure(view):
    """Views changing assignments, domain policies and elections around the
    process: their POSTs wait for adoptions running at the same moment and
    load everything afterwards (the lock holds until the request's
    transaction ends, ``ATOMIC_REQUESTS``), their checks see the result"""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.method == "POST":
            lock_structure()
        return view(request, *args, **kwargs)

    return wrapper
