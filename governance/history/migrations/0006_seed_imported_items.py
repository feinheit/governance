from django.db import migrations


def seed(apps, schema_editor):
    """Audit rows for the items imported from GlassFrog, the changes after
    the import again"""
    from governance.history.backfill import seed_items
    from governance.history.update import update_changes

    if day := seed_items():
        update_changes(since=day)


class Migration(migrations.Migration):
    dependencies = [
        ("history", "0005_assigned_with_new_roles"),
        # update_changes() reads all of these
        ("audit", "0001_initial"),
        ("accounts", "0001_initial"),
        ("meetings", "0011_longer_tension_titles"),
        ("proposals", "0021_responses_since_waiting"),
        ("roles", "0009_roles_without_strategy"),
    ]

    operations = [migrations.RunPython(seed, migrations.RunPython.noop)]
