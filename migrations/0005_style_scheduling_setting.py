from decimal import Decimal

from django.db import migrations, models


def copy_style_settings(apps, schema_editor):
    ProductionLineStyle = apps.get_model("ai_production", "ProductionLineStyle")
    StyleSchedulingSetting = apps.get_model(
        "ai_production",
        "StyleSchedulingSetting",
    )
    db_alias = schema_editor.connection.alias

    seen = {}
    for row in (
        ProductionLineStyle.objects.using(db_alias)
        .select_related("style")
        .order_by("id")
    ):
        style_text = (row.style.style_text or "").strip()
        if not style_text:
            continue

        values = {
            "IE": row.IE,
            "STYLE_IMPORTANCE": row.STYLE_IMPORTANCE,
            "IS_CAPACITY_PRIORITY": row.IS_CAPACITY_PRIORITY,
            "IS_ASCENDING": row.IS_ASCENDING,
            "grace_period": row.grace_period,
        }

        if style_text in seen and seen[style_text] != values:
            raise RuntimeError(
                "同一款號跨季節的款號層級設定不一致，請先整理資料再執行 migration："
                f"{style_text}"
            )

        seen[style_text] = values

    for style_text, values in seen.items():
        StyleSchedulingSetting.objects.using(db_alias).create(
            style_text=style_text,
            **values,
        )


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0004_alter_pounplan_materialpo_date"),
    ]

    operations = [
        migrations.CreateModel(
            name="StyleSchedulingSetting",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                (
                    "style_text",
                    models.CharField(max_length=30, unique=True, verbose_name="款號"),
                ),
                (
                    "IE",
                    models.DecimalField(
                        blank=True,
                        decimal_places=2,
                        max_digits=8,
                        null=True,
                        verbose_name="IE",
                    ),
                ),
                (
                    "STYLE_IMPORTANCE",
                    models.IntegerField(default=0, verbose_name="款式重要性級別"),
                ),
                (
                    "IS_CAPACITY_PRIORITY",
                    models.BooleanField(default=False, verbose_name="最早有產能優先"),
                ),
                (
                    "IS_ASCENDING",
                    models.BooleanField(default=False, verbose_name="是否正序排產"),
                ),
                (
                    "grace_period",
                    models.IntegerField(default=0, verbose_name="寬限期"),
                ),
                (
                    "created_at",
                    models.DateTimeField(auto_now_add=True, verbose_name="建立時間"),
                ),
                (
                    "updated_at",
                    models.DateTimeField(auto_now=True, verbose_name="更新時間"),
                ),
            ],
            options={
                "verbose_name": "款號排程設定",
                "verbose_name_plural": "款號排程設定",
                "db_table": "ai_production_style_scheduling_setting",
                "ordering": ["style_text"],
            },
        ),
        migrations.RunPython(copy_style_settings, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="productionlinestyle",
            name="IE",
        ),
        migrations.RemoveField(
            model_name="productionlinestyle",
            name="STYLE_IMPORTANCE",
        ),
        migrations.RemoveField(
            model_name="productionlinestyle",
            name="IS_CAPACITY_PRIORITY",
        ),
        migrations.RemoveField(
            model_name="productionlinestyle",
            name="IS_ASCENDING",
        ),
        migrations.RemoveField(
            model_name="productionlinestyle",
            name="grace_period",
        ),
    ]
