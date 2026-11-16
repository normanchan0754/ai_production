from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0002_pounplan"),
    ]

    operations = [
        migrations.AlterField(
            model_name="pounplan",
            name="materialpo_date",
            field=models.CharField(
                blank=True,
                max_length=30,
                null=True,
                verbose_name="預計到廠期",
            ),
        ),
    ]
