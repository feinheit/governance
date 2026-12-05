"""The whole current governance as one Markdown document"""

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
