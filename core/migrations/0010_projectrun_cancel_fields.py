from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0009_projectrun_pipeline_mode"),
    ]

    operations = [
        migrations.AddField(
            model_name="projectrun",
            name="celery_task_id",
            field=models.CharField(blank=True, max_length=255),
        ),
        migrations.AddField(
            model_name="projectrun",
            name="cancel_requested",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="projectrun",
            name="canceled_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
