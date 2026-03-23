from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("core", "0002_script"),
    ]

    operations = [
        migrations.AddField(
            model_name="script",
            name="original_name",
            field=models.CharField(default="", max_length=255),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="script",
            name="script_type",
            field=models.CharField(
                choices=[("ansible", "Ansible"), ("terraform", "Terraform"), ("other", "Other")],
                default="other",
                max_length=20,
            ),
        ),
    ]
