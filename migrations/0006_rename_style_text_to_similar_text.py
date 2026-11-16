from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0005_style_scheduling_setting"),
    ]

    operations = [
        migrations.RenameField(
            model_name="styleschedulingsetting",
            old_name="style_text",
            new_name="Similar_text",
        ),
        migrations.AlterField(
            model_name="styleschedulingsetting",
            name="Similar_text",
            field=models.CharField(max_length=50, unique=True, verbose_name="同款"),
        ),
        migrations.AlterModelOptions(
            name="styleschedulingsetting",
            options={
                "ordering": ["Similar_text"],
                "verbose_name": "款號排程設定",
                "verbose_name_plural": "款號排程設定",
            },
        ),
    ]
