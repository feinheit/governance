from django.db import migrations, models
from django.db.models import F
from django.utils import timezone


def forwards(apps, schema_editor):
    Proposal = apps.get_model("proposals", "Proposal")
    Proposal.objects.update(responses_since=F("published_at"))
    # Drafts with responses were taken back: the circle starts over
    Proposal.objects.filter(
        status="draft", published_at=None, responses__isnull=False
    ).update(responses_since=timezone.now())


class Migration(migrations.Migration):
    dependencies = [
        ("proposals", "0016_taken_on_from"),
    ]

    operations = [
        migrations.AddField(
            model_name="proposal",
            name="responses_since",
            field=models.DateTimeField(
                blank=True, null=True, verbose_name="responses since"
            ),
        ),
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
