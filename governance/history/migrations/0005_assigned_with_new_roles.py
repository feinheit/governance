from django.db import migrations


def update_changes(apps, schema_editor):
    """The changes again, now with the Role Leads of roles added the same
    day"""
    from governance.history.update import update_changes

    update_changes()


class Migration(migrations.Migration):
    dependencies = [
        # update_changes() of today reads all of these
        ("history", "0004_change_subject_action"),
        ("audit", "0001_initial"),
        ("accounts", "0001_initial"),
        ("meetings", "0011_longer_tension_titles"),
        ("proposals", "0021_responses_since_waiting"),
        ("roles", "0008_policy_domain_text"),
    ]

    operations = [migrations.RunPython(update_changes, migrations.RunPython.noop)]
