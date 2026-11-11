# Add UPH to the existing CMT maintenance record.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0001_initial"),
    ]

    operations = [
        migrations.AddField(
            model_name="cmtmaintenance",
            name="uph_float",
            field=models.FloatField(blank=True, default=None, null=True, verbose_name="UPH"),
        ),
        migrations.AlterModelOptions(
            name="cmtmaintenance",
            options={
                "ordering": ["season_text", "factory_style"],
                "verbose_name": "CMT/UPH維護",
                "verbose_name_plural": "CMT/UPH維護",
            },
        ),
    ]
