from django.db import migrations, models
import django.db.models.deletion


def populate_similar_text(apps, schema_editor):
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    for row in ProductionLineStyle.objects.select_related("style").all().iterator():
        if not row.Similar_text and row.style_id:
            row.Similar_text = row.style.Similar_text or row.style.style_text or ""
            row.save(update_fields=["Similar_text"])


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0006_rename_style_text_to_similar_text"),
    ]

    operations = [
        migrations.AddField(
            model_name="styleschedulingsetting",
            name="sort_order",
            field=models.PositiveIntegerField(db_index=True, default=0, verbose_name="顯示順序"),
        ),
        migrations.AddField(
            model_name="productionlinestyle",
            name="Similar_text",
            field=models.CharField(blank=True, db_index=True, default="", max_length=50, verbose_name="同款"),
        ),
        migrations.AlterField(
            model_name="productionlinestyle",
            name="style",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="production_line_styles",
                to="pki.style_fty",
                verbose_name="款號",
            ),
        ),
        migrations.RunPython(populate_similar_text, migrations.RunPython.noop),
        migrations.AlterModelOptions(
            name="styleschedulingsetting",
            options={
                "ordering": ["sort_order", "Similar_text"],
                "verbose_name": "款號排程設定",
                "verbose_name_plural": "款號排程設定",
            },
        ),
        migrations.AlterModelOptions(
            name="productionlinestyle",
            options={
                "ordering": ["LINE_PRIORITY", "line_name", "id"],
                "verbose_name": "生產線款式產能設定",
                "verbose_name_plural": "生產線款式產能設定",
            },
        ),
    ]
