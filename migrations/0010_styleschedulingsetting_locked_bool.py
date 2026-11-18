from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0009_factory_scoped_style_settings"),
    ]

    operations = [
        migrations.AddField(
            model_name="styleschedulingsetting",
            name="locked_bool",
            field=models.BooleanField(default=False, verbose_name="LINE_STYLE LOCK"),
        ),
    ]
