from django.db import migrations, models


def bump(apps, schema_editor):
    """The consent text changed (device location, Zoom, access to reported threads): everyone agrees again."""
    apps.get_model("pilot", "PilotConfiguration").objects.filter(consent_version="pilot-v1").update(consent_version="pilot-v2")


class Migration(migrations.Migration):
    dependencies = [("pilot", "0003_concernreport")]
    operations = [
        migrations.AlterField(model_name="pilotconfiguration", name="consent_version", field=models.CharField(default="pilot-v2", max_length=20)),
        migrations.RunPython(bump, migrations.RunPython.noop),
    ]
