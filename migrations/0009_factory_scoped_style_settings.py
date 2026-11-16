from django.db import migrations, models


def split_settings_by_factory(apps, schema_editor):
    POUNPLAN = apps.get_model("ai_production", "POUNPLAN")
    Setting = apps.get_model("ai_production", "StyleSchedulingSetting")
    Line = apps.get_model("ai_production", "ProductionLineStyle")
    db = schema_editor.connection.alias

    factory_map = {}
    for similar, factory in POUNPLAN.objects.using(db).exclude(
        Similar_text__isnull=True
    ).exclude(Similar_text="").exclude(fty_text="").values_list(
        "Similar_text", "fty_text"
    ).distinct():
        factory_map.setdefault(similar, []).append(factory)

    # 舊版 STYLE 設定以 Similar_text 全域唯一；轉換成每工廠一筆。
    for row in list(Setting.objects.using(db).filter(fty_text="").order_by("pk")):
        factories = sorted(set(factory_map.get(row.Similar_text, [])))
        if not factories:
            continue
        row.fty_text = factories[0]
        row.save(using=db, update_fields=["fty_text"])
        for factory in factories[1:]:
            Setting.objects.using(db).get_or_create(
                fty_text=factory,
                Similar_text=row.Similar_text,
                defaults={
                    "IE": row.IE,
                    "STYLE_IMPORTANCE": row.STYLE_IMPORTANCE,
                    "IS_CAPACITY_PRIORITY": row.IS_CAPACITY_PRIORITY,
                    "IS_ASCENDING": row.IS_ASCENDING,
                    "grace_period": row.grace_period,
                    "sort_order": row.sort_order,
                    "created_at": row.created_at,
                    "updated_at": row.updated_at,
                },
            )

    # 舊版產線資料同樣按 POUNPLAN 工廠拆分，避免同款跨廠共用。
    for row in list(Line.objects.using(db).filter(fty_text="").order_by("pk")):
        factories = sorted(set(factory_map.get(row.Similar_text, [])))
        if not factories and row.style_id:
            style = row.style
            factory_id = getattr(style, "factoryname_text_id", "") if style else ""
            if factory_id:
                factories = [str(factory_id)]
        if not factories:
            continue
        row.fty_text = factories[0]
        row.save(using=db, update_fields=["fty_text"])
        field_names = [
            field.attname for field in Line._meta.concrete_fields
            if field.name != "id" and field.name != "fty_text"
        ]
        values = {name: getattr(row, name) for name in field_names}
        for factory in factories[1:]:
            Line.objects.using(db).create(fty_text=factory, **values)


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0008_merge"),
    ]

    operations = [
        migrations.AddField(
            model_name="styleschedulingsetting",
            name="fty_text",
            field=models.CharField(default="", max_length=20, verbose_name="工廠"),
            preserve_default=False,
        ),
        migrations.AddField(
            model_name="productionlinestyle",
            name="fty_text",
            field=models.CharField(default="", max_length=20, verbose_name="工廠"),
            preserve_default=False,
        ),
        migrations.AlterField(
            model_name="styleschedulingsetting",
            name="Similar_text",
            field=models.CharField(max_length=50, verbose_name="同款"),
        ),
        migrations.RunPython(split_settings_by_factory, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="styleschedulingsetting",
            constraint=models.UniqueConstraint(
                fields=("fty_text", "Similar_text"),
                name="uniq_style_setting_factory_similar",
            ),
        ),
        migrations.AlterModelOptions(
            name="styleschedulingsetting",
            options={
                "ordering": ["fty_text", "sort_order", "Similar_text"],
                "verbose_name": "款號排程設定",
                "verbose_name_plural": "款號排程設定",
            },
        ),
    ]
