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
