# Generated for the isolated AI Production CMT maintenance model.
from django.db import migrations, models


class Migration(migrations.Migration):

    initial = True

    dependencies = []

    operations = [
        migrations.CreateModel(
            name="CMTMaintenance",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("season_text", models.CharField(max_length=12, verbose_name="季別")),
                ("factory_style", models.CharField(max_length=60, verbose_name="工廠款號")),
                ("cmt_float", models.FloatField(default=0, verbose_name="CMT")),
                ("updated_at", models.DateTimeField(auto_now=True, verbose_name="更新時間")),
            ],
            options={
                "verbose_name": "CMT維護",
                "verbose_name_plural": "CMT維護",
                "db_table": "ai_production_cmt_maintenance",
                "ordering": ["season_text", "factory_style"],
                "unique_together": {("season_text", "factory_style")},
            },
        ),
    ]
