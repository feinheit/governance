from django.db import migrations
from django.utils import timezone


def election_roles_then(apps, schema_editor):
    """0012 took a role archived before the meeting started over the one
    with the same name which existed then (PostgreSQL sorts NULL last):
    the election items' role among those not archived before, else none
    (the label stays)"""
    AgendaItem = apps.get_model("meetings", "AgendaItem")
    Role = apps.get_model("roles", "Role")
    for item in AgendaItem.objects.filter(
        is_election=True,
        role__archived_on__isnull=False,
        meeting__started_at__isnull=False,
    ).select_related("meeting", "role"):
        day = timezone.localdate(item.meeting.started_at)
        if item.role.archived_on >= day:
            continue
        item.role = (
            Role.objects
            .filter(circle=item.role.circle_id, name=item.role.name)
            .exclude(archived_on__lt=day)
            .order_by("archived_on", "-pk")
            .first()
        )
        item.save(update_fields=["role"])


class Migration(migrations.Migration):
    dependencies = [
        ("meetings", "0012_election_items_role"),
    ]

    operations = [
        migrations.RunPython(election_roles_then, migrations.RunPython.noop),
    ]
