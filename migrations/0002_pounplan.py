# Generated manually for the POUNPLAN model.
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("ai_production", "0003_productionlinestyle"),
    ]

    operations = [
        migrations.CreateModel(
            name="POUNPLAN",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("style_text", models.CharField(max_length=30, verbose_name="款號")),
                ("buy_text", models.CharField(max_length=20, verbose_name="BUY")),
                ("customer_text", models.CharField(blank=True, max_length=8, verbose_name="客戶")),
                ("season_text", models.CharField(max_length=12, verbose_name="季別")),
                ("crdmon_text", models.CharField(blank=True, max_length=8, verbose_name="交期年月")),
                ("pocrd_date", models.DateField(blank=True, null=True, verbose_name="最新交期")),
                ("unplanqty_int", models.IntegerField(default=0, verbose_name="未排件數")),
                ("dailyqty_int", models.IntegerField(default=0, verbose_name="目標數")),
                ("lt_text", models.CharField(blank=True, max_length=100, null=True, verbose_name="天數")),
                ("ierate_float", models.FloatField(blank=True, default=0, null=True, verbose_name="效率")),
                ("poqty_int", models.IntegerField(default=0, verbose_name="件數")),
                ("planqty_int", models.IntegerField(default=0, verbose_name="已排數量")),
                ("fty_text", models.CharField(blank=True, max_length=20, verbose_name="工廠")),
                ("mpo_text", models.CharField(blank=True, max_length=20, verbose_name="MPO")),
                ("Similar_text", models.CharField(blank=True, max_length=50, verbose_name="同款")),
                ("Material_date", models.DateField(blank=True, null=True, verbose_name="標准到廠期")),
                ("MaterialPO_date", models.DateField(blank=True, null=True, verbose_name="預計到廠期")),
                ("upplanamt_float", models.FloatField(default=0, verbose_name="未排FOB")),
                ("fobamt_float", models.FloatField(default=0, verbose_name="訂單FOB")),
                ("fob_float", models.FloatField(blank=True, default=0, null=True, verbose_name="FOBUNIT")),
                ("buy_date", models.DateField(blank=True, null=True, verbose_name="下單日")),
                ("group_text", models.CharField(blank=True, max_length=100, verbose_name="已排班組")),
                ("fcs_planqty_int", models.IntegerField(default=0, verbose_name="FCS已排數量")),
                ("fcs_unplanqty_int", models.IntegerField(default=0, verbose_name="FCS未排件數")),
                ("fcs_group_text", models.CharField(blank=True, max_length=100, verbose_name="FCS已排班組")),
            ],
            options={
                "verbose_name": "PO UNPLAN",
                "verbose_name_plural": "PO UNPLAN",
                "db_table": "ai_production_pounplan",
                "ordering": ["fty_text", "pocrd_date", "style_text", "buy_text", "mpo_text"],
            },
        ),
    ]
