import datetime as dt

from django.db import migrations
from django.db.models import Max, Q


def forwards(apps, schema_editor):
    """Proposals taken back to their draft and brought into a meeting before
    0017: waiting, never published again, with consents or requests of the
    earlier round (only a published round has them). Their round starts
    after the last of those, comments made since stay."""
    Proposal = apps.get_model("proposals", "Proposal")
    waiting = Proposal.objects.filter(
        status="in_meeting", published_at=None, responses_since=None
    ).annotate(
        last=Max(
            "responses__created_at",
            filter=Q(responses__kind__in=["consent", "meeting", "objection"]),
        )
    )
    for proposal in waiting.exclude(last=None):
        Proposal.objects.filter(pk=proposal.pk).update(
            responses_since=proposal.last + dt.timedelta(microseconds=1)
        )


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0020_closed_by_copy"),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
