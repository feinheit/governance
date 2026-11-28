from django.db import migrations, models


def domain_texts(apps, schema_editor):
    """The texts of the domains removed before, from the audit log: the last
    domain a policy regulated, the domain's last text"""
    Policy = apps.get_model("roles", "Policy")
    LoggedAction = apps.get_model("audit", "LoggedAction")
    for policy in Policy.objects.filter(domain=None, domain_text=""):
        text = ""
        for row in LoggedAction.objects.filter(
            table_name="roles_policy", row_data__id=str(policy.pk)
        ).order_by("-event_id"):
            # The backfill's rows have the text (history/backfill.py)
            if text := row.row_data.get("domain_text") or "":
                break
            if domain_id := row.row_data.get("domain_id"):
                domain = (
                    LoggedAction.objects
                    .filter(table_name="roles_domain", row_data__id=domain_id)
                    .order_by("-event_id")
                    .first()
                )
                if domain:
                    text = (domain.changed_fields or {}).get("text") or (
                        domain.row_data.get("text") or ""
                    )
                break
        if text:
            policy.domain_text = text
            policy.save(update_fields=["domain_text"])


class Migration(migrations.Migration):
    dependencies = [
        ("audit", "0001_initial"),
        ("roles", "0007_item_whole_circle"),
    ]

    operations = [
        migrations.AddField(
            model_name="policy",
            name="domain_text",
            field=models.TextField(blank=True, verbose_name="domain text"),
        ),
        migrations.RunPython(domain_texts, migrations.RunPython.noop),
    ]
