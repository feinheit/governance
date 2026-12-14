"""Who may do what outside the governance process, see section 3 of SPEC.md

Circle Leads assign people to the roles of their circle (and the Circle
Lead of a sub-circle). Admins may do it everywhere, e.g. assign the anchor
circle's Circle Lead. Everything else changes through governance, also
spelling.

The checks return why somebody may do something, empty when they may not:
``ALLOWED`` (through their roles, the constitution or the app's own rules),
``AS_SECRETARY`` (the Secretary standing in for the Circle Leads, which the
constitution doesn't do) or ``AS_ADMIN``. The pages mark the latter two
(``generic/_right.html``, the ``elevated`` filter).
"""

from collections import UserList

from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext as _

from governance.roles.constitution import FACILITATOR, LEAD, REP, SECRETARY
from governance.roles.models import Assignment, Role


NOT_ALLOWED = ""
ALLOWED = "allowed"
AS_SECRETARY = "secretary"
AS_ADMIN = "admin"


def as_admin(user):
    return AS_ADMIN if user.is_admin else NOT_ALLOWED


def circle_leads(circle):
    """The circle's Circle Leads: the Role Leads of its Circle Lead role, while
    nobody holds it those of the super-circle (1.4.2: its Circle Leads lead
    the unfilled role, and so its inner circle), recursively. The anchor
    circle has none unless assigned (1.4). A role's inner circle is led by
    those filling the role (1.4). Archived circles have none."""
    from governance.accounts.models import User

    if circle is not None and circle.archived_on:
        return User.objects.none()
    if circle is not None and not circle.is_circle:
        return role_leads(circle)
    while circle is not None:
        leads = User.objects.active().filter(
            pk__in=Assignment.objects
            .current()
            .of_core_role(LEAD, circle)
            .values("user")
        )
        if circle.circle_id is None or leads.exists():
            return leads
        circle = circle.circle
    return User.objects.none()


# An unfilled Secretary or Facilitator: the other one stands in (5.3.6)
OTHER_ELECTED = {SECRETARY: [FACILITATOR], FACILITATOR: [SECRETARY]}


def role_leads(role):
    """Who fills a role: its Role Leads, while nobody holds it its circle's
    Circle Leads (1.4.2), a circle's role also those leading it from above
    next to its Circle Rep, for the Secretary and the Facilitator the other
    one first (5.3.6), except an unfilled Circle Rep, which is nobody's;
    archived roles have none"""
    from governance.accounts.models import User

    if role.archived_on:
        return User.objects.none()
    role_leads = User.objects.active().filter(
        pk__in=Assignment.objects.current().filter(role=role).values("user")
    )
    if role.is_circle and role.circle_id:
        # Its Circle Leads and Reps (``sync_circle_role_leads()``), while
        # nobody leads it the Circle Leads above, also next to a Rep
        return User.objects.active().filter(
            Q(pk__in=role_leads.values("pk"))
            | Q(pk__in=circle_leads(role).values("pk"))
        )
    if role_leads.exists() or role.circle is None or role.core_role == REP:
        return role_leads
    return stand_ins(role.circle, OTHER_ELECTED.get(role.core_role, []))


def filling(roles):
    """The IDs of the users filling the roles, assigned or not
    (``role_leads()``)"""
    return {
        pk for role in roles for pk in role_leads(role).values_list("pk", flat=True)
    }


class FilledBy(UserList):
    """The users filling a role without anybody assigned, ``label`` says as
    what ("As Circle Lead")"""

    def __init__(self, users=(), core_role=LEAD):
        from governance.roles.constitution import CORE_ROLES

        super().__init__(users)
        self.core_role = core_role
        self.label = _("As %(role)s") % {"role": CORE_ROLES[core_role].name}


def filled_by(role, cache):
    """Who fills a role without anybody assigned (``role_leads()``): the
    Circle Leads (1.4.2), the super-circle's for a Circle Lead
    (``circle_leads()``), for the Secretary and the Facilitator the other
    one first (5.3.6); nobody for the Circle Rep and archived roles. A
    circle's role: the Circle Leads leading it from above while it has no
    Circle Lead of its own, also next to its Circle Rep (assigned; decided
    2026-12-04). ``cache`` (a dict) keeps them per circle for lists of
    roles."""
    if role.archived_on or role.core_role == REP:
        return FilledBy()
    if role.is_circle:
        if role.circle_id is None:
            return FilledBy()
        return FilledBy(
            circle_leads(role)
            .exclude(
                pk__in=Assignment.objects.current().filter(role=role).values("user")
            )
            .order_by("full_name", "email")
        )
    if role.circle_id is None:
        return FilledBy()
    others = OTHER_ELECTED.get(role.core_role, [])
    key = (role.circle_id, *others)
    if key not in cache:
        core_role, users = standing_in(role.circle, others)
        cache[key] = FilledBy(users.order_by("full_name", "email"), core_role)
    return cache[key]


def filling_unassigned(role):
    """``filled_by()`` for one role (its role page, the API)"""
    return filled_by(role, {})


def held_as_circle_lead(user):
    """The active roles without anybody assigned, which the user fills as
    one of their circle's Circle Leads (1.4.2), also those of sub-circles without Circle
    Lead (``circle_leads()`` is recursive), or as the Secretary or the
    Facilitator standing in for the other one (5.3.6, ``filled_by()``); not
    the Circle Rep, nor circles (their Circle Lead role is in the list)"""
    return held_as_circle_leads([user])[user.pk]


def held_as_circle_leads(users):
    """``held_as_circle_lead()`` of several people at once, by their IDs:
    the roles are the same for all (the search finds many)"""
    roles = (
        Role.objects
        .active()
        .filter(circle__isnull=False, is_circle=False)
        .exclude(core_role=REP)
        .exclude(
            pk__in=Assignment.objects
            .current()
            .filter(user__is_active=True)
            .values("role")
        )
        .select_related("circle")
    )
    cache = {}
    held = {user.pk: [] for user in users}
    for role in roles:
        role.filled_by = filled_by(role, cache)
        for user in role.filled_by:
            if user.pk in held:
                held[user.pk].append(role)
    return held


def stand_ins(circle, core_roles, *, day=None):
    """The Role Leads of the first of the circle's core roles somebody holds,
    else its Circle Leads: who stands in for unfilled roles, in the order
    given (constitution 5.3.6)"""
    return standing_in(circle, core_roles, day=day)[1]


def standing_in(circle, core_roles, *, day=None):
    """``(core_role, users)``: ``stand_ins()`` with the core role they hold,
    ``LEAD`` for the Circle Leads"""
    from governance.accounts.models import User

    for core_role in core_roles:
        users = User.objects.active().filter(
            pk__in=Assignment.objects
            .current(on=day)
            .of_core_role(core_role, circle)
            .values("user")
        )
        if users.exists():
            return core_role, users
    return LEAD, circle_leads(circle)


def acting_secretaries(circle):
    """Who acts as the circle's Secretary: its Secretary, else its
    Facilitator, else its Circle Leads (constitution 5.3.6)"""
    return stand_ins(circle, [SECRETARY, FACILITATOR])


def is_circle_lead(user, circle):
    return circle is not None and circle_leads(circle).filter(pk=user.pk).exists()


def can_lead(user, circle):
    """What the circle's Circle Leads may do in the app

    The Secretary stands in, although the constitution doesn't give them
    these rights.
    """
    if circle is None:
        return NOT_ALLOWED
    if is_circle_lead(user, circle):
        return ALLOWED
    # Also whoever fills an unfilled Secretary (5.3.6)
    if acting_secretaries(circle).filter(pk=user.pk).exists():
        return AS_SECRETARY
    return as_admin(user)


def can_end_assignment(user, role):
    """Circle Leads end assignments of their circle's roles, also of elected
    roles: their Role Leads resign through them (1.4.1). The super-circle's
    Circle Leads do it for a sub-circle's Circle Lead."""
    if role.archived_on or role.is_circle or not role.circle:
        return NOT_ALLOWED
    circle = role.circle.circle if role.core_role == LEAD else role.circle
    return can_lead(user, circle) or as_admin(user)


def can_assign(user, role):
    """Those who end assignments also assign, except to elected roles"""
    if role.is_elected:
        return NOT_ALLOWED
    return can_end_assignment(user, role)


def members(circle):
    """Members of a circle hold one of its roles (also of its sub-circles,
    whose Circle Leads and Circle Reps hold the sub-circle's role), and its
    Circle Leads (also those of the super-circle standing in)"""
    from governance.accounts.models import User

    if not circle.is_circle:
        # A role's inner circle, before it has roles (constitution 1.3.1):
        # its Role Leads, while nobody holds it its circle's Circle Leads (1.4.2)
        return role_leads(circle)
    return User.objects.active().filter(
        Q(
            pk__in=Assignment.objects
            .current()
            .filter(role__circle=circle, role__archived_on=None)
            .values("user")
        )
        | Q(pk__in=circle_leads(circle).values("pk"))
    )


def members_until_today(circle, closed_by=None):
    """The circle's members; removed while its meeting ran (the meeting ends
    after the removal ended the assignments), those who held its roles
    until today and the Role Leads the removal ended (``closed_by``, also
    those assigned today, whose assignments it deleted; decided
    2026-12-14)"""
    if not circle.archived_on:
        return members(circle)
    day = timezone.localdate()
    from governance.accounts.models import User

    held = Q(
        pk__in=Assignment.objects.filter(
            Q(starts_on__isnull=True) | Q(starts_on__lte=day),
            Q(ends_on__isnull=True) | Q(ends_on__gte=day),
            role__circle=circle,
        ).values("user")
    )
    if closed_by is not None:
        held |= Q(pk__in=closed_by.ended_role_leads.values("pk"))
    return User.objects.active().filter(held)


def is_member(user, circle):
    return members(circle).filter(pk=user.pk).exists()


def proposer_roles(user, circle):
    """The roles a person may propose from in a circle

    A proposal addresses a tension of one of the proposer's roles
    (constitution 5.3.1): the roles they hold in the circle (also the roles
    of sub-circles, held by their Circle Leads and Circle Reps), and as
    Circle Lead also the roles nobody holds (1.4.2), except the Circle Rep:
    the Circle Lead isn't eligible for it. An unfilled Secretary or
    Facilitator is the other one's first (5.3.6).
    """
    if not circle.is_circle:
        # Adding roles inside the role: its Role Leads (or Circle Leads), for
        # the role itself
        if not role_leads(circle).filter(pk=user.pk).exists():
            return Role.objects.none()
        return Role.objects.active().filter(pk=circle.pk)
    roles = Role.objects.active().filter(circle=circle)
    held = Assignment.objects.current().filter(user=user).values("role")
    pks = set(roles.filter(pk__in=held).values_list("pk", flat=True))
    is_lead = is_circle_lead(user, circle)
    cache = {}
    for role in (
        roles
        .exclude(pk__in=Assignment.objects.current().values("role"))
        .exclude(core_role=REP)
        .select_related("circle")
    ):
        # Sub-circles nobody leads are the Circle Leads', the other roles
        # whoever fills them (``filled_by()``)
        if is_lead if role.is_circle else user in filled_by(role, cache):
            pks.add(role.pk)
    return roles.filter(pk__in=pks).order_by("position", "name")


def can_start_meeting(user, circle):
    """Who starts and runs the circle's meetings

    Usually the Facilitator and the Secretary, but anybody may stand in for
    them: the other one of them, the Circle Lead, and finally the first
    circle member who declares to stand in (constitution 5.3.6). Not in
    archived circles.
    """
    if circle.archived_on:
        return NOT_ALLOWED
    if is_member(user, circle):
        return ALLOWED
    return as_admin(user)


def asks_before_starting(user, circle):
    """Starting a meeting asks first: in a role (its own governance, rarely
    what people want, 1.3.1), and in a circle for somebody who isn't its
    Secretary or standing in for them: the Secretary schedules them"""
    if not circle.is_circle:
        return True
    return not acting_secretaries(circle).filter(pk=user.pk).exists()


def can_change_settings(user, role):
    """The Secretary changes a circle's settings (acceptance period) and
    whether a policy makes a role of the circle elected"""
    if role.archived_on or role.core_role:
        return NOT_ALLOWED
    circle = role.governing_circle
    if circle and acting_secretaries(circle).filter(pk=user.pk).exists():
        return ALLOWED
    return as_admin(user)
