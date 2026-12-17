"""Mails about changing Role Leads: the people about the roles they get and
lose, the circles' Secretaries about people joining and leaving; see section
5 of SPEC.md"""

from contextlib import contextmanager
from functools import partial

from django.db import transaction
from django.db.models import Q

from governance.notifications import mails
from governance.roles.models import Assignment, Role
from governance.roles.permissions import members


@contextmanager
def announce(circles, by=None):
    """Mails about the assignments changing inside the block (like
    GlassFrog): the people about the roles they get and lose, the circles'
    Secretaries about people joining and leaving, naming ``by`` who changed
    them. A circle's role in the super-circle follows its Circle Leads and
    Rep, it isn't announced, also when the block turns a role into a circle
    or back: its Role Leads keep it, the core roles of the new circle are
    announced."""
    circles = {circle for circle in circles if circle is not None}
    before = role_leads_and_members(circles)
    were_circles = list(
        Role.objects.filter(circle__in=circles, is_circle=True).values_list(
            "pk", flat=True
        )
    )
    # Nothing to announce when the block fails
    yield  # noqa: RUF075
    made = Role.objects.filter(circle__in=circles, is_circle=True).exclude(
        pk__in=were_circles
    )
    announce_changes(circles, before, role_leads_and_members(circles, made), by)


def role_leads_and_members(circles, made=()):
    """``(role_leads, members)``: the Role Leads of the roles of the circles
    (and of the circles ``made``) as ``(user, role)``, the circles' roles
    included, and the circles' members"""
    role_leads = set(
        Assignment.objects
        .current()
        .filter(Q(role__circle__in=circles) | Q(role__circle__in=made))
        .values_list("user", "role")
    )
    # Also people deactivated meanwhile, members() only has active ones
    joined = {
        circle: set(members(circle).values_list("pk", flat=True))
        | set(
            Assignment.objects
            .current()
            .filter(role__circle=circle)
            .values_list("user", flat=True)
        )
        for circle in circles
    }
    return role_leads, joined


def announce_changes(circles, before, after, by=None):
    """Mails the differences of two ``role_leads_and_members()``, after
    committing"""
    (role_leads, joined), (now_role_leads, now_joined) = before, after
    # Circles' roles follow their core roles
    circle_roles = set(
        Role.objects
        .filter(pk__in={role for _user, role in role_leads | now_role_leads})
        .filter(is_circle=True)
        .values_list("pk", flat=True)
    )
    role_leads = {pair for pair in role_leads if pair[1] not in circle_roles}
    now_role_leads = {pair for pair in now_role_leads if pair[1] not in circle_roles}
    started, ended = now_role_leads - role_leads, role_leads - now_role_leads
    changes = [
        (
            circle,
            now_joined[circle] - joined[circle],
            joined[circle] - now_joined[circle],
        )
        for circle in circles
        if now_joined[circle] != joined[circle]
    ]
    if started or ended:
        transaction.on_commit(partial(mails.roles_changed, started, ended, by))
    for circle, new, gone in changes:
        transaction.on_commit(partial(mails.members_changed, circle, new, gone, by))
