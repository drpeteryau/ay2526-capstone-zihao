from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("core", "0007_projectshare_can_run"),
    ]

    operations = [
        migrations.AddField(
            model_name="project",
            name="notify_on_run",
            field=models.BooleanField(default=True),
        ),
    ]
