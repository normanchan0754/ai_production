# Generated for decimal hourly capacity.
from decimal import Decimal
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('ai_production', '0003_productionlinestyle'),
    ]

    operations = [
        migrations.AlterField(
            model_name='productionlinestyle',
            name='capacity_per_hour',
            field=models.DecimalField(decimal_places=1, default=Decimal('9.9'), max_digits=6, verbose_name='每小時產能'),
        ),
        migrations.AlterField(
            model_name='productionlinestyle',
            name='switch_time',
            field=models.IntegerField(default=350, verbose_name='轉款系數'),
        ),
    ]
