import django.db.models.deletion
from django.db import migrations, models
from django.utils import timezone


def election_roles(apps, schema_editor):
    """The role of the election items stored before, from their label in
    the language of whoever started the meeting ("Election: Secretary",
    "Wahl: Secretary"), among the roles of the meeting's circle then (not
    archived before it started, corrected in 0013); the label stays where
    no role has that name (renamed since)"""
    AgendaItem = apps.get_model("meetings", "AgendaItem")
    Role = apps.get_model("roles", "Role")
    for item in AgendaItem.objects.filter(
        is_election=True,
        role=None,
        meeting__circle__isnull=False,
        meeting__started_at__isnull=False,
    ).select_related("meeting"):
        for prefix in ("Election: ", "Wahl: "):
            if item.label.startswith(prefix):
                role = (
                    Role.objects
                    .filter(
                        circle=item.meeting.circle_id,
                        name=item.label.removeprefix(prefix),
                    )
                    .exclude(
                        archived_on__lt=timezone.localdate(item.meeting.started_at)
                    )
                    .order_by("archived_on", "-pk")
                    .first()
                )
                if role:
                    item.role = role
                    item.save(update_fields=["role"])
                break


class Migration(migrations.Migration):
    dependencies = [
        ("meetings", "0011_longer_tension_titles"),
        ("roles", "0009_roles_without_strategy"),
    ]

    operations = [
        migrations.AddField(
            model_name="agendaitem",
            name="role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                related_name="+",
                to="roles.role",
                verbose_name="role",
            ),
        ),
        migrations.RunPython(election_roles, migrations.RunPython.noop),
    ]
