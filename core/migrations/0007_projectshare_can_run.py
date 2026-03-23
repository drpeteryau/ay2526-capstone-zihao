from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0006_project_allow_all_viewers_projectrun_run_type_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectshare",
            name="can_run",
            field=models.BooleanField(default=False),
        ),
    ]
