from django.db import migrations


def clear(apps, schema_editor):
    """Circles turned back into roles kept their strategy (and some roles
    from GlassFrog had one): roles have none"""
    Role = apps.get_model("roles", "Role")
    Role.objects.filter(is_circle=False).exclude(strategy="").update(strategy="")


class Migration(migrations.Migration):
    dependencies = [("roles", "0008_policy_domain_text")]

    operations = [migrations.RunPython(clear, migrations.RunPython.noop)]
