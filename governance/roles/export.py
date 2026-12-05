"""The whole current governance as one Markdown document, or as data"""

from django.http import HttpResponse
from django.template.loader import render_to_string
from django.utils import timezone

from governance.roles.mentions import MENTION
from governance.roles.models import Assignment, Role
from governance.roles.permissions import filled_by


def plain_mentions(text):
    from governance.roles.models import Role

    roles = Role.objects.in_bulk({int(m[2]) for m in MENTION.finditer(text or "")})
    return MENTION.sub(
        lambda m: f"@{roles[int(m[2])].name}" if int(m[2]) in roles else f"@{m[1]}",
        text or "",
    )


def governance_markdown(*, with_people=False):
    """Who holds the roles only when asked for: personal data. No date: the
    download's file name has it"""
    circles = Role.objects.depth_first()
    role_leads = {}
    leads = {}
    if with_people:
        for assignment in (
            Assignment.objects.current().for_display().select_related("user")
        ):
            role_leads.setdefault(assignment.role_id, []).append(assignment)
    for circle in circles:
        circle.heading = "#" * min(circle.depth + 2, 5)
        circle.subheading = "#" * min(circle.depth + 3, 6)
        # The core roles first, like the circle's page
        circle.export_roles = sorted(
            circle.roles
            .active()
            .filter(is_circle=False)
            .prefetch_related(
                "accountabilities",
                "domains",
                "metrics",
                "checklistitems",
                "links",
                "notes",
            )
            .order_by("position", "name", "pk"),
            key=lambda role: not role.core_role,
        )
        circle.export_policies = list(circle.policies.active().select_related("domain"))
        for role in [circle, *circle.export_roles]:
            role.export_role_leads = role_leads.get(role.pk, [])
            # The Circle Leads filling it without anybody assigned (1.4.2)
            # A sub-circle's Circle Leads above also next to its Rep
            role.export_filled_by = (
                filled_by(role, leads)
                if with_people and (role.is_circle or not role.export_role_leads)
                else []
            )
            role.export_role_policies = (
                list(role.policies.active().select_related("domain"))
                if role is not circle
                else []
            )
    text = render_to_string(
        "roles/governance.txt",
        {
            "circles": circles,
            "with_people": with_people,
        },
    )
    return plain_mentions(text)


def export_markdown(request):
    response = HttpResponse(
        governance_markdown(with_people=request.GET.get("people") == "1"),
        content_type="text/markdown; charset=utf-8",
    )
    response["Content-Disposition"] = (
        f'attachment; filename="governance-{timezone.localdate():%Y-%m-%d}.md"'
    )
    return response


def governance_data(*, with_people=False):
    """The Markdown export's content as data (``gov export --json``): a tree
    from the anchor circle down, a circle's roles under ``roles``, the core
    roles first, with the fields of the API's roles (texts keep their
    mentions, ``mentions`` has the current names); the Role Leads only when
    asked for. Not complete like the backup was: the current governance only
    (decided 2026-12-05)"""
    from collections import defaultdict

    from django.db.models import Prefetch

    from governance.roles.api import absolute
    from governance.roles.mentions import mentioned_names
    from governance.roles.models import Policy

    def policy(p):
        return {
            "id": p.pk,
            "title": p.title,
            "body": p.body,
            "role_id": p.role_id,
            "domain_id": p.domain_id,
            "url": absolute(p),
        }

    def item(i):
        circle = i.reported_in
        return {
            "id": i.pk,
            "role_id": i.role_id,
            "whole_circle": i.whole_circle,
            "reported_in_id": circle.pk if circle else None,
            "description": i.description,
            "frequency": i.frequency,
            "link": i.link,
        }

    def constitutional(core, kind):
        return [{"id": None, "text": str(text)} for text in getattr(core, kind)]

    assignments = defaultdict(list)
    if with_people:
        for assignment in Assignment.objects.current().select_related("user"):
            assignments[assignment.role_id].append(assignment)
    leads = {}

    def role_leads(role):
        assigned = [
            {
                "user_id": a.user_id,
                "name": str(a.user),
                "focus": a.focus,
                "elected_until": a.elected_until.isoformat()
                if a.elected_until
                else None,
                "url": absolute(a.user),
            }
            for a in assignments[role.pk]
        ]
        if assigned and not role.is_circle:
            return assigned
        filled = filled_by(role, leads)
        return assigned + [
            {
                "user_id": user.pk,
                "name": str(user),
                "focus": "",
                "elected_until": None,
                "filled_as": filled.core_role,
                "url": absolute(user),
            }
            for user in filled
        ]

    texts = []
    entries, children = [], defaultdict(list)
    for role in sorted(
        Role.objects
        .active()
        .select_related("circle")
        .order_by("position", "name", "pk")
        .prefetch_related(
            "accountabilities",
            "domains",
            Prefetch("policies", queryset=Policy.objects.active()),
            "metrics__role__circle",
            "checklistitems__role__circle",
            "links",
            "notes",
        ),
        # The core roles first, like the circle's page
        key=lambda role: not role.core_role,
    ):
        core = role.core
        entry = {
            "id": role.pk,
            "name": role.name,
            "circle_id": role.circle_id,
            "is_circle": role.is_circle,
            "core_role": role.core_role,
            "purpose": str(role.display_purpose),
            "strategy": role.strategy,
            "short_name": role.short_name,
            "accountabilities": (
                constitutional(core, "accountabilities") if core else []
            )
            + [{"id": a.pk, "text": a.text} for a in role.accountabilities.all()],
            "domains": (constitutional(core, "domains") if core else [])
            + [{"id": d.pk, "text": d.text} for d in role.domains.all()],
            "policies": [policy(p) for p in role.policies.all()],
            "links": [
                {
                    "id": link.pk,
                    "role_id": link.role_id,
                    "title": link.title,
                    "url": link.url,
                    "description": link.description,
                }
                for link in role.links.all()
            ],
            "notes": [
                {
                    "id": note.pk,
                    "role_id": note.role_id,
                    "title": note.title,
                    "body": note.body,
                    "url": f"{absolute(role)}#note-{note.pk}",
                }
                for note in role.notes.all()
            ],
            # Its own: each role is in the tree
            "metrics": [item(i) for i in role.metrics.all()],
            "checklist_items": [item(i) for i in role.checklistitems.all()],
            "url": absolute(role),
        }
        if with_people:
            entry["role_leads"] = role_leads(role)
        if role.is_circle:
            entry["roles"] = children[role.pk]
        texts += [
            entry["purpose"],
            entry["strategy"],
            *(t["text"] for t in entry["accountabilities"] + entry["domains"]),
            *(p["body"] for p in entry["policies"]),
            *(link["description"] for link in entry["links"]),
            *(note["body"] for note in entry["notes"]),
            *(i["description"] for i in entry["metrics"] + entry["checklist_items"]),
        ]
        entries.append((role, entry))
    active = {role.pk for role, _entry in entries}
    roots = []
    for role, entry in entries:
        if role.circle_id in active:
            children[role.circle_id].append(entry)
        else:
            roots.append(entry)
    return {
        "date": timezone.localdate().isoformat(),
        "roles": roots,
        # The current names of the roles the texts mention, by ID
        "mentions": mentioned_names(*texts),
    }
