from django.db import models


class CMTMaintenance(models.Model):
    season_text = models.CharField(max_length=12, verbose_name="季別")
    factory_style = models.CharField(max_length=60, verbose_name="工廠款號")
    cmt_float = models.FloatField(default=0, verbose_name="CMT")
    uph_float = models.FloatField(null=True, blank=True, default=None, verbose_name="UPH")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新時間")

    class Meta:
        db_table = "ai_production_cmt_maintenance"
        verbose_name = "CMT/UPH維護"
        verbose_name_plural = verbose_name
        unique_together = (("season_text", "factory_style"),)
        ordering = ["season_text", "factory_style"]

    def __str__(self):
        return f"{self.season_text} - {self.factory_style}: CMT {self.cmt_float}, UPH {self.uph_float}"


from decimal import Decimal, ROUND_HALF_UP


class StyleSchedulingSetting(models.Model):
    fty_text = models.CharField(max_length=20, verbose_name="工廠")
    Similar_text = models.CharField(max_length=50, verbose_name="同款")
    IE = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        null=True,
        blank=True,
        verbose_name="IE",
    )
    STYLE_IMPORTANCE = models.IntegerField(default=0, verbose_name="款式重要性級別")
    IS_CAPACITY_PRIORITY = models.BooleanField(
        default=False,
        verbose_name="最早有產能優先",
    )
    IS_ASCENDING = models.BooleanField(
        default=False,
        verbose_name="是否正序排產",
    )
    locked_bool = models.BooleanField(default=False, verbose_name="LINE_STYLE LOCK")
    grace_period = models.IntegerField(default=0, verbose_name="寬限期")
    sort_order = models.PositiveIntegerField(default=0, db_index=True, verbose_name="顯示順序")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="建立時間")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新時間")

    class Meta:
        db_table = "ai_production_style_scheduling_setting"
        verbose_name = "款號排程設定"
        verbose_name_plural = verbose_name
        ordering = ["fty_text", "sort_order", "Similar_text"]
        constraints = [models.UniqueConstraint(fields=["fty_text", "Similar_text"], name="uniq_style_setting_factory_similar")]

    def __str__(self):
        return self.Similar_text


class ProductionLineStyle(models.Model):
    fty_text = models.CharField(max_length=20, verbose_name="工廠")
    line_name = models.CharField(
        max_length=20,
        verbose_name="生產線",
    )
    workers = models.IntegerField(default=0, verbose_name="工人人數")
    style = models.ForeignKey(
        "pki.Style_fty",
        on_delete=models.PROTECT,
        related_name="production_line_styles",
        null=True,
        blank=True,
        verbose_name="款號",
    )
    Similar_text = models.CharField(max_length=50, blank=True, default="", db_index=True, verbose_name="同款")
    style_available_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="款式可生產日期",
    )
    capacity_per_hour = models.DecimalField(
        max_digits=6,
        decimal_places=1,
        default=Decimal("9.9"),
        verbose_name="每小時產能",
    )
    capacity_per_day = models.IntegerField(
        default=0,
        editable=False,
        verbose_name="每日產能",
    )
    capacity_per_dayOT = models.IntegerField(
        default=0,
        editable=False,
        verbose_name="加班後每日產能",
    )
    ie_rate = models.DecimalField(
        max_digits=6,
        decimal_places=2,
        default=Decimal("0.00"),
        verbose_name="IE Rate (%)",
        help_text="以百分比數值儲存，例如 85.50 代表 85.50%。",
    )
    switch_time = models.IntegerField(default=350, verbose_name="轉款系數")
    LINE_PRIORITY = models.IntegerField(default=0, verbose_name="生產優先級")
    optimize = models.BooleanField(default=False, verbose_name="是否參與優化")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="建立時間")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新時間")

    def save(self, *args, **kwargs):
        self.capacity_per_day = int(
            (Decimal(self.capacity_per_hour) * Decimal("8")).quantize(
                Decimal("1"), rounding=ROUND_HALF_UP
            )
        )
        self.capacity_per_dayOT = int(
            (Decimal(self.capacity_per_hour) * Decimal("9.5")).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )

        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = set(update_fields) | {
                "capacity_per_day",
                "capacity_per_dayOT",
                "updated_at",
            }

        super().save(*args, **kwargs)

    class Meta:
        db_table = "ai_production_line_style"
        verbose_name = "生產線款式產能設定"
        verbose_name_plural = verbose_name
        ordering = ["LINE_PRIORITY", "line_name", "id"]

    def __str__(self):
        return f"{self.line_name} - {self.Similar_text or (self.style.style_text if self.style_id else '')}"

class POUNPLAN(models.Model):
    style_text = models.CharField(max_length=30, verbose_name="款號")
    buy_text = models.CharField(max_length=20, verbose_name="BUY")
    customer_text = models.CharField(max_length=8, blank=True, verbose_name="客戶")
    season_text = models.CharField(max_length=12, verbose_name="季別")
    crdmon_text = models.CharField(max_length=8, blank=True, verbose_name="交期年月")
    pocrd_date = models.DateField(null=True, blank=True, verbose_name="最新交期")
    unplanqty_int = models.IntegerField(default=0, verbose_name="未排件數")
    dailyqty_int = models.IntegerField(default=0, verbose_name="目標數")
    lt_text = models.CharField(max_length=100, blank=True, null=True, verbose_name="天數")
    ierate_float = models.FloatField(default=0, null=True, blank=True, verbose_name="效率")
    poqty_int = models.IntegerField(default=0, verbose_name="件數")
    planqty_int = models.IntegerField(default=0, verbose_name="已排數量")
    fty_text = models.CharField(max_length=20, blank=True, verbose_name="工廠")
    mpo_text = models.CharField(max_length=20, blank=True, verbose_name="MPO")
    Similar_text = models.CharField(max_length=50, blank=True, verbose_name="同款")
    Material_date = models.DateField(null=True, blank=True, verbose_name="標准到廠期")
    MaterialPO_date = models.CharField(max_length=30, null=True, blank=True, verbose_name="預計到廠期")
    upplanamt_float = models.FloatField(default=0, verbose_name="未排FOB")
    fobamt_float = models.FloatField(default=0, verbose_name="訂單FOB")
    fob_float = models.FloatField(default=0, null=True, blank=True, verbose_name="FOBUNIT")
    buy_date = models.DateField(null=True, blank=True, verbose_name="下單日")
    group_text = models.CharField(max_length=100, blank=True, verbose_name="已排班組")
    fcs_planqty_int = models.IntegerField(default=0, verbose_name="FCS已排數量")
    fcs_unplanqty_int = models.IntegerField(default=0, verbose_name="FCS未排件數")
    fcs_group_text = models.CharField(max_length=100, blank=True, verbose_name="FCS已排班組")

    class Meta:
        db_table = "ai_production_pounplan"
        verbose_name = "PO UNPLAN"
        verbose_name_plural = verbose_name
        ordering = ["fty_text", "pocrd_date", "style_text", "buy_text", "mpo_text"]

    def __str__(self):
        return f"{self.fty_text} - {self.mpo_text} - {self.style_text} ({self.unplanqty_int})"

