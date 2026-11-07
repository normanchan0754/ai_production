from __future__ import unicode_literals

from django.utils.translation import gettext_lazy as _
from django.db import models
from django.forms import ModelForm, Textarea
import os, datetime
from django.core.files.storage import FileSystemStorage
# from ..myunit import *
from ..MYFUN import *
from django.db.models import Sum, Max,Q
from django.core.files import File
from django.core.files.base import ContentFile
from django.apps import apps
# YourModel = apps.get_model('your_app_name', 'YourModel')
import shutil
from django.utils.safestring import mark_safe
from django.utils import timezone
from django.conf import settings
from django.core.exceptions import ValidationError
from django.contrib.auth import get_user_model
from decimal import Decimal
User = get_user_model()







# 删除原文件
class OverwriteStorage(FileSystemStorage):
    def get_available_name(self, name, max_length=None):
        # If the filename already exists, remove it as if it was a true file system
        if self.exists(name):
            os.remove(os.path.join(settings.MEDIA_ROOT, name))
        return name


# 改变文件名
class MyStorage(FileSystemStorage):
    def _save(self, name, content):
        def find_last(string, str):
            last_position = -1
            while True:
                position = string.find(str, last_position + 1)
                if position == -1:
                    return last_position
                last_position = position

        # 延续原方法的写法
        # filename = name.replace('\\', '/')
        # 文件扩展名
        ext = os.path.splitext(name)[1]
        # 文件目录
        d = os.path.dirname(name)
        # 定义文件名，源文件名，避开系统定义的随机字符串追加，所以避开不用name字段
        end = find_last(str(content), ".")
        filename = ""
        if end != -1:
            filename = str(content)[:end]
        # 定义文件名，年月日时分秒随机数
        fn = datetime.datetime.now().strftime("%Y%m%d%H%M%S")
        name = os.path.join(d, filename + '_' + fn + ext)
        # 调用父类方法
        return super(MyStorage, self)._save(name, content)


class Season(models.Model):
    name = models.CharField(max_length=10, blank=False, help_text='', verbose_name='季節',
                            unique=True)
    used_bool = models.BooleanField(default=False, verbose_name='激活')

    class Meta:
        verbose_name = u'1.1 季節'
        verbose_name_plural = verbose_name
        ordering = ["name"]

    def __str__(self):
        return self.name or ""


def cover_directory_path(instance, filename):
    ext = filename.split('.').pop()
    filename = '{0}.{1}'.format(uuid.uuid4().hex[:10], ext)
    print(filename,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    return os.path.join('cover',filename)  # 系统路径分隔符差异，增强代码重用性,每個文件建立一個文件夾

class Customer(models.Model):
    name = models.CharField(max_length=3, blank=False, help_text='', verbose_name='客戶',
                            unique=True)
    used_bool = models.BooleanField(default=False, verbose_name='激活')

    class Meta:
        verbose_name = u'1.2 客戶'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name or ""

class Factory(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='工廠',
                            unique=True)
    belong_text = models.CharField(max_length=8, blank=True, verbose_name='大工廠',
                                   unique=False)
    level_int = models.IntegerField(default=0, verbose_name='level')
    used_bool = models.BooleanField(default=False, verbose_name='激活')

    class Meta:
        verbose_name = u'1.3 工廠'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name or ""

class work_area(models.Model):
    # ------------------ 工區與流程定位 ------------------
    work_area_code = models.CharField(
        max_length=10,
        verbose_name='工區',
        help_text='工區代號'
    )
    work_area_name = models.CharField(
        max_length=100,
        verbose_name='工區名稱',
        help_text='例如：輔料超市 Accessories'
    )
    used_bool = models.BooleanField(default=False, verbose_name='激活')

    class Meta:
        verbose_name = u'1.3.1 工區'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.work_area_name

class Group(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='班',
                            unique=True)
    dept_text = models.CharField(max_length=10, blank=True, help_text='', verbose_name='部門')
    catolog_text = models.CharField(max_length=10, blank=True, help_text='', verbose_name='類別')
    sunriseline_text = models.CharField(max_length=3, blank=True, help_text='', verbose_name='吊掛線')
    memo_text = models.TextField(blank=True, help_text='', verbose_name='備注')

    class Meta:
        verbose_name = u'1.4 班'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name

class Styletype(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='款式',
                            unique=True)

    class Meta:
        verbose_name = u'1.5 款式'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name or ""

class Holiday(models.Model):
    hdate_date = models.DateField(verbose_name='日期')
    hname_text = models.CharField(max_length=20, blank=True, help_text='', verbose_name='假日名稱',
                                  unique=False)

    class Meta:
        ordering = ["-hdate_date"]
        verbose_name = u'1.6 工廠假期'
        verbose_name_plural = verbose_name

    def __str__(self):
        return '(%s) %s' % (self.hdate_date.__str__(), self.hname_text)

class FactoryCalendar(models.Model):
    factory_text = models.CharField(
        max_length=50,
        default='PKI',
        db_index=True,
    )

    work_date = models.DateField(
        db_index=True,
    )

    work_hours = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        default=Decimal('8.0'),
    )

    ot_hours = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        default=Decimal('0.0'),
    )

    is_workday = models.BooleanField(
        default=True,
    )

    remark = models.CharField(
        max_length=200,
        blank=True,
        default='',
    )

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = u'Daily - Factory Calendar'
        verbose_name_plural = verbose_name
        db_table = 'factory_calendar'
        ordering = ['work_date']
        constraints = [
            models.UniqueConstraint(
                fields=['factory_text', 'work_date'],
                name='uq_factory_calendar_date',
            ),
            models.CheckConstraint(
                condition=Q(work_hours__gte=0),
                name='ck_factory_work_hours',
            ),
            models.CheckConstraint(
                condition=Q(ot_hours__gte=0),
                name='ck_factory_ot_hours',
            ),
        ]

    @property
    def total_hours(self):
        if not self.is_workday:
            return Decimal('0.0')

        return self.work_hours + self.ot_hours

    @classmethod
    def default_for_date(cls, work_date):
        is_workday = work_date.weekday() != 6

        return {
            'is_workday': is_workday,
            'work_hours': Decimal('8.0') if is_workday else Decimal('0.0'),
            'ot_hours': Decimal('0.0'),
        }

    def __str__(self):
        return f'{self.factory_text} | {self.work_date}'

def user_directory_path(instance, filename):
    ext = filename.split('.').pop()
    filename = '{0}.{1}'.format(instance.style_text, ext)
    return os.path.join(filename)  # 系统路径分隔符差异，增强代码重用性,每個文件建立一個文件夾

def user_directory_path_large(instance, filename):
    ext = filename.split('.').pop()
    filename = '{0}_large.{1}'.format(instance.style_text, ext)
    return os.path.join(filename)  # 系统路径分隔符差异，增强代码重用性,每個文件建立一個文件夾

class Style_ftyManager(models.Manager):
    def obj_activated(self):
        return self.all().filter(season_text__used_bool=True)

class Style_fty(models.Model):
    objects = Style_ftyManager()
    season_text = models.ForeignKey(Season, db_column='season_text', to_field='name',
                                    related_name='Style_fty_season_text',
                                    blank=True, null=True, on_delete=models.PROTECT, verbose_name='季度')
    factoryname_text = models.ForeignKey(Factory, db_column='factoryname_text', to_field='name',
                                         related_name='Style_fty_factoryname_text',
                                         blank=True, null=True, on_delete=models.PROTECT, verbose_name='廠')
    customer_text = models.ForeignKey(Customer, db_column='customer_text', to_field='name',
                                      related_name='Style_fty_customer_text',
                                      blank=True, null=True, on_delete=models.PROTECT, verbose_name='客戶')
    style_type_text = models.ForeignKey(Styletype, db_column='style_type_text', to_field='name',
                                        related_name='Style_fty_style_type_text',
                                        blank=True, null=True, on_delete=models.PROTECT, verbose_name='款式')
    style_text = models.CharField(u'款號', max_length=30, blank=False,null=True, unique=False)
    basestyle_text = models.CharField(u'BASE', max_length=20, blank=True, default='', unique=False)
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)
    series_text = models.CharField(u'系列', max_length=8, blank=True, unique=False, )
    proctype_text = models.CharField(max_length=10, blank=True, null=True, unique=False, verbose_name='加工類型')
    fabric_int = models.IntegerField(default=0, verbose_name='松布天數')
    schcode_text = models.CharField(max_length=10, default='', blank=True, verbose_name='前置編號')
    isnewstyle_bool = models.BooleanField(default=True, verbose_name='新款')

    photo = models.ImageField(verbose_name='款式圖', upload_to=user_directory_path, storage=OverwriteStorage(), blank=True,
                              null=True, max_length=50, default='user.jpg')  # upload_to 可直接寫路徑
    photolarge = models.ImageField(verbose_name='款式大圖', upload_to=user_directory_path_large, storage=OverwriteStorage(),
                                   blank=True,
                                   null=True, max_length=50, default='user.jpg')  # upload_to 可直接寫路徑
    VideoTitle = models.ManyToManyField(Video, blank=True)
    Specfiles_text = models.TextField(blank=True, null=True, verbose_name='SPEC')
    # 新增的欄位，用來儲存狀態 (default=0)
    # has_image_file = models.IntegerField(default=0, editable=False)  # editable=False 避免手動修改

    def save(self, *args, **kwargs):
        # # 2025.12.9 很多是bulkcreate 用不到
        # # 1. 在保存之前，先計算圖片文件狀態
        # new_status = 0
        # if self.photo:
        #     # 只有當 image 字段有值，才檢查文件路徑
        #     if os.path.exists(self.photo.path):
        #         new_status = 1
        #     # 注意：這裡的檢查是在檔案上傳/Model實例創建/修改時運行。
        #     # 如果檔案是在外部被手動刪除，這個值不會自動更新，除非再次保存 Model 實例。
        # # 2. 更新狀態欄位
        # self.has_image_file = new_status

        if len(self.Similar_text) == 0:
            self.Similar_text = self.style_text

        # SAVE TO POLIST circle import
        # Polist.objects.filter(style_text__in=self.style_text, season_text__in=self.season_text).update(
        # planfty_text = self.factoryname_text)

        # 2024.7.30  不更改FCS 的厂区了
        # 当更改的厂区是PKI, 刚给修改，比对改前和改后
        from ..myunit import get_faclist
        FAC_ALL = get_faclist('PKI')
        polist = apps.get_model('pki', 'Polist')
        # # polist.objects.filter(style_text=self.style_text, sea_text=self.season_text,bulk_text='FCS').update(
        # # planfty_text = self.factoryname_text_id)
        polist.objects.filter(style_text=self.style_text, sea_text=self.season_text,bulk_text='FCS',planfty_text__in=FAC_ALL).update(
        planfty_text = self.factoryname_text_id)
        # # print(self.factoryname_text_id,'after..................................')
        super(Style_fty, self).save(*args, **kwargs)

    # @property
    # def is_image_file_exists(self):
    #     """
    #     動態檢查 ImageField 對應的文件是否在文件系統中存在。
    #     回傳 1 (存在) 或 0 (不存在)。
    #     """
    #     if self.photo:
    #         # 只有當 image 字段非空時，才檢查文件路徑
    #         if os.path.exists(self.photo.path):
    #             return 1  # 存在
    #         else:
    #             return 0  # 字段有記錄，但文件丟失
    #     return 0  # 字段為空 (未上傳)
    # def photo_url(self):   #無文件時會出錯
    #     #if self.photo and hasattr(self.photo, 'url'):
    #     if self.photo and os.path.exists(self.photo.path):
    #         return self.photo.url
    #     else:
    #         return '/upload/user.jpg'

    # def SeasonStyle(self): # 计算字段要显示在修改页面中只能定义在只读字段中(否则不显示):readonly_fields = ('sc',)
    #     return '%s%s' % (self.season_text,self.style_text)

    class Meta:
        # 一定要加上app_label 才能其它app 引用
        app_label = 'pki'
        ordering = ["season_text", 'customer_text', 'factoryname_text']
        verbose_name = u'2.1 款號廠區'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "style_text"]
        indexes = [ models.Index(fields=["season_text", "style_text"])]

    def __str__(self):
        return self.style_text or f"Style_{self.pk}"

    def image_tag(self):
        if (self.photo) and (self.photo.url is not None):
            return mark_safe('<img src="{}" height="60"/>'.format(self.photo.url))
        else:
            return ""
    def image_tag2(self):
        if (self.photo) and (self.photo.url is not None):
            return mark_safe('<img src="{}" height="160"/>'.format(self.photo.url))
        else:
            return ""

class Style_fty_ERP(models.Model):   #這個才是有在用
    season_text = models.CharField(u'季度', max_length=30, blank=False, unique=False)
    factoryname_text = models.CharField(u'工厂', max_length=30, blank=True, null=True,unique=False)
    ftyarea_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='時控廠區', default='TBA',
                                    db_index=True)
    customer_text = models.CharField(u'客户', max_length=10, blank=False, unique=False)
    style_type_text = models.CharField(u'款式', max_length=10, blank=True, null=True,unique=False)

    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    ftystyle_text = models.CharField(u'工厂款號', max_length=30, blank=True,  null=True,unique=False)
    basestyle_text = models.CharField(u'BASE', max_length=20, blank=True, null=True, unique=False)
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, null=True,unique=False)

    proctype_text = models.CharField(max_length=10, blank=True, null=True, unique=False, verbose_name='加工類型')
    fabric_int = models.IntegerField(default=0, verbose_name='松布天數')
    schcode_text = models.CharField(max_length=10, default='', blank=True, null=True,verbose_name='前置編號')

    downport_int = models.IntegerField(default=0, verbose_name='充绒口数')
    dosoie_int = models.FloatField(default=0, verbose_name='单头机IE')


    class Meta:
        # 一定要加上app_label 才能其它app 引用
        app_label = 'pki'

        verbose_name = u'2.12 ERP 款號廠區'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.style_text

class Style_FOBIE(models.Model):
    # select sea_text,style_text,sum(amt_dec)/sum(poqty_int) as fob from pki_polist group by sea_text,style_text
    season_text = models.ForeignKey(Season, db_column='season_text', to_field='name',
                                    related_name='Stype_FOBIE_season_text',
                                    blank=True, null=True, on_delete=models.PROTECT, verbose_name='季度')
    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    ie_float = models.FloatField(default=0, verbose_name='車縫IE')
    fctie_float = models.FloatField(default=0, verbose_name='工廠IE')
    fob_float = models.FloatField(default=0, null=True, verbose_name='FOB')
    CuttingM_int = models.IntegerField(default=0, null=True, verbose_name='裁剪秒數')
    SpecialM_int = models.IntegerField(default=0, null=True, verbose_name='特機秒數')
    HT_int = models.IntegerField(default=0, null=True, verbose_name='轉印秒數')
    laser_int = models.IntegerField(default=0, null=True, verbose_name='鐳射秒數')
    EmbM_int = models.IntegerField(default=0, null=True, verbose_name='繡花秒數')
    BONDING_int = models.IntegerField(default=0, null=True, verbose_name='bonding秒數')
    trim_int = models.IntegerField(default=0, null=True, verbose_name='輔料加工秒數')
    DownM_int = models.IntegerField(default=0, null=True, verbose_name='充絨秒數')

    TemplateM_l_int = models.IntegerField(default=0, null=True, verbose_name='大單頭機秒數')
    TemplateM_s_int = models.IntegerField(default=0, null=True, verbose_name='小單頭機秒數')
    DG_int = models.IntegerField(default=0, null=True, verbose_name='包裝秒數')

    class Meta:
        verbose_name = u'2.7 FOB & IE'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "style_text"]

    def __str__(self):
        return self.style_text


