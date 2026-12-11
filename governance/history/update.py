"""The changes from day to day, from the audit log (``history.audit``)

``Change`` is a cache of them for the history pages: what changed on which
day, also without a proposal (in GlassFrog outside governance) and who held
which role when.
"""

import datetime as dt
from collections import defaultdict

from django.db import connection, transaction
from django.utils import timezone

from governance.history.audit import TABLES, day_end, rows_on, structure
from governance.history.changes import diff_items, diff_policies, diff_roles
from governance.history.models import Change
from governance.locking import lock_history
from governance.roles.models import Assignment, Policy, Role


def _audit_rows(since):
    """The audit rows' states in their order, from ``since`` on"""
    after = "AND created_at >= %s" if since else ""
    params = [list(TABLES)] + ([day_end(since - dt.timedelta(days=1))] if since else [])
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT
                table_name,
                action,
                CASE WHEN action = 'U' THEN row_data || changed_fields
                    ELSE row_data END,
                created_at
            FROM audit_logged_actions
            WHERE table_name = ANY(%s) AND row_data IS NOT NULL {after}
            ORDER BY created_at, event_id
            """,
            params,
        )
        yield from cursor


class RoleLeads:
    """Who held which role on a day, from all assignments in memory"""

    def __init__(self):
        self.assignments = list(
            Assignment.objects.order_by("user_id").values_list(
                "role_id", "user_id", "starts_on", "ends_on", "elected_until"
            )
        )

    def days(self):
        return {
            day
            for _role, _user, starts_on, ends_on, _elected in self.assignments
            for day in (starts_on, ends_on)
            if day
        }

    def on(self, day):
        role_leads = defaultdict(list)
        for role, user, starts_on, ends_on, elected in self.assignments:
            if (not starts_on or starts_on <= day) and (not ends_on or ends_on > day):
                role_leads[role].append({
                    "user": user,
                    "elected_until": elected.isoformat() if elected else None,
                })
        return role_leads


@transaction.atomic
def update_changes(*, since=None):
    """Recomputes the changes (from ``since`` on) by replaying the audit log
    and comparing the structure from day to day"""
    lock_history()
    changes = Change.objects.all()
    if since:
        changes = changes.filter(date__gte=since)
    changes.delete()

    role_leads = RoleLeads()
    by_day = defaultdict(list)
    for table, action, data, created_at in _audit_rows(since):
        by_day[timezone.localdate(created_at)].append((TABLES[table], action, data))
    days = sorted(
        set(by_day) | {day for day in role_leads.days() if not since or day >= since}
    )
    if since:
        previous_day = since - dt.timedelta(days=1)
        rows = rows_on(previous_day)
        previous = structure(rows, role_leads.on(previous_day), previous_day)
    else:
        rows, previous = defaultdict(dict), None

    roles = set(Role.objects.values_list("pk", flat=True))
    policies = set(Policy.objects.values_list("pk", flat=True))
    new = []
    for day in days:
        for kind, action, data in by_day.get(day, []):
            if action == "D":
                rows[kind].pop(int(data["id"]), None)
            else:
                rows[kind][int(data["id"])] = data
        current = structure(rows, role_leads.on(day), day)
        if previous is not None:
            for diff in [diff_roles, diff_items]:
                for role, subject, action, old, value in diff(previous, current):
                    if role in roles:
                        new.append(
                            Change(
                                date=day,
                                role_id=role,
                                subject=subject,
                                action=action,
                                old=old,
                                new=value,
                            )
                        )
            for policy, role, action, old, value in diff_policies(previous, current):
                if policy in policies:
                    new.append(
                        Change(
                            date=day,
                            policy_id=policy,
                            role_id=role if role in roles else None,
                            subject="policy",
                            action=action,
                            old=old,
                            new=value,
                        )
                    )
        previous = current
    new.extend(reelections(role_leads, since))
    new.extend(focus_changes(since, roles))
    Change.objects.bulk_create(new, batch_size=1000)
    return len(new)


def reelections(role_leads, since):
    """Elections of the person holding the role for a new term: the Role Leads
    don't change, the term does (the assignment keeps only the last one)"""
    from governance.meetings.models import Election

    for election in Election.objects.order_by("pk"):
        # The day it was recorded, like the assignments, not the meeting's
        # start (a meeting running past midnight)
        day = timezone.localdate(election.created_at)
        if since and day < since:
            continue
        before = role_leads.on(day - dt.timedelta(days=1)).get(election.role_id, [])
        # Still holding it at the day's end: removed the same day, the
        # removal is the day's net change
        after = role_leads.on(day).get(election.role_id, [])
        if any(r["user"] == election.user_id for r in before) and any(
            r["user"] == election.user_id for r in after
        ):
            yield Change(
                date=day,
                role_id=election.role_id,
                action="reelected",
                old=election.user_id,
                new=election.term_ends_on.isoformat(),
            )


def focus_changes(since, roles):
    """A Role Lead's focus changing: per assignment and day the first focus and
    the last (from the audit log, the assignment keeps only the last), not on
    the day of assigning, except when assigning the same person again with
    another focus"""
    after = "AND created_at >= %s" if since else ""
    params = [day_end(since - dt.timedelta(days=1))] if since else []
    with connection.cursor() as cursor:
        cursor.execute(
            f"""
            SELECT row_data, changed_fields -> 'focus', created_at
            FROM audit_logged_actions
            WHERE table_name = 'roles_assignment' AND action = 'U'
                AND changed_fields ? 'focus' {after}
            ORDER BY created_at, event_id
            """,
            params,
        )
        days = {}
        for row, focus, created_at in cursor:
            key = (timezone.localdate(created_at), int(row["id"]))
            if key not in days:
                days[key] = [row, row["focus"] or ""]
            days[key].append(focus or "")
    for (day, _pk), (row, first, *_steps, last) in days.items():
        if (
            first == last
            or row["starts_on"] == day.isoformat()
            or int(row["role_id"]) not in roles
        ):
            continue
        user = int(row["user_id"])
        yield Change(
            date=day,
            role_id=int(row["role_id"]),
            action="focus",
            old={"user": user, "focus": first},
            new={"user": user, "focus": last},
        )
    # Removed and assigned again the same day, a new assignment: the ended
    # one's focus against the new one's at the day's end (the first focus
    # changed on a later day, else its current one)
    ended = Assignment.objects.filter(role__in=roles, ends_on__isnull=False)
    if since:
        ended = ended.filter(ends_on__gte=since)
    ended = {(a.role_id, a.user_id, a.ends_on): a.focus for a in ended}
    again = Assignment.objects.filter(
        role__in=roles, starts_on__in={day for _role, _user, day in ended}
    )
    for assignment in again:
        key = (assignment.role_id, assignment.user_id, assignment.starts_on)
        if key not in ended:
            continue
        later = sorted(
            (day, first)
            for (day, pk), (_row, first, *_rest) in days.items()
            if pk == assignment.pk and day > assignment.starts_on
        )
        focus = later[0][1] if later else assignment.focus
        if focus != ended[key]:
            user = assignment.user_id
            yield Change(
                date=assignment.starts_on,
                role_id=assignment.role_id,
                action="focus",
                old={"user": user, "focus": ended[key]},
                new={"user": user, "focus": focus},
            )


def update_today(*, since=None):
    """For changes outside ``adopt()`` (assignments, elections, domain
    policies): today's changes after the transaction, not only nightly
    (``since`` an earlier day they changed too)"""
    day = min(since or timezone.localdate(), timezone.localdate())
    transaction.on_commit(lambda: update_changes(since=day))
