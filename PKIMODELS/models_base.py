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


class ScheduledTask(models.Model):

    SCHEDULE_CHOICES = [
        ("ONCE", "One Time"),
        ("INTERVAL", "Interval"),
        ("DAILY", "Daily"),
        ("WEEKLY", "Weekly"),
        ("MONTHLY", "Monthly"),
    ]

    REPEAT_UNIT = [
        ("MINUTE", "Minute"),
        ("HOUR", "Hour"),
    ]


    name = models.CharField(
        max_length=100,
        unique=True,
    )

    cmd = models.CharField(
        max_length=50,
        db_index=True,
    )

    enabled = models.BooleanField(
        default=True,
        db_index=True,
    )
    # 每天执行时间
    # hour = models.PositiveSmallIntegerField(
    #     default=0,
    # )
    #
    # minute = models.PositiveSmallIntegerField(
    #     default=0,
    # )

    # 间隔执行（分钟）
    # interval = models.PositiveIntegerField(
    #     default=0,
    # )
    # 调度类型
    schedule_type = models.CharField(
        max_length=20,
        choices=SCHEDULE_CHOICES,
        default="DAILY",
    )

    # 第一次开始执行日期
    start_date = models.DateField(
        null=True,
        blank=True,
    )
    end_date = models.DateField(
        null=True,
        blank=True,
    )

    # 每天开始时间
    start_time = models.TimeField(
        null=True,
        blank=True,
    )
    end_time = models.TimeField(
        null=True,
        blank=True,
    )

    # 重复执行
    repeat_every = models.PositiveIntegerField(
        default=0,
    )

    repeat_unit = models.CharField(
        max_length=10,
        choices=REPEAT_UNIT,
        default="MINUTE",
    )

    # 持续几小时(Windows 的 "持续时间")
    # repeat_duration = models.PositiveIntegerField(
    #     default=0,
    # )

    # 星期(1~7，可存 "1,3,5")
    weekdays = models.CharField(
        max_length=20,
        blank=True,
    )

    # 每月几号(可存 "1,15,30")
    monthdays = models.CharField(
        max_length=50,
        blank=True,
    )

    # Worker 启动立即执行
    run_on_start = models.BooleanField(
        default=False,
    )
    catch_up = models.BooleanField(
        default=False,
    )
    priority = models.PositiveSmallIntegerField(
        default=5,
    )

    allow_parallel = models.BooleanField(
        default=False,
    )

    timeout = models.PositiveIntegerField(
        default=0,
    )

    # TaskService.create() 参数
    data = models.JSONField(
        default=dict,
        blank=True,
    )

    # 调度状态
    next_run = models.DateTimeField(
        null=True,
        blank=True,
    )

    last_run = models.DateTimeField(
        null=True,
        blank=True,
    )

    remark = models.CharField(
        max_length=200,
        blank=True,
    )

    created_at = models.DateTimeField(
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        auto_now=True,
    )

    ordering = [
        "-enabled",
        "-priority",
        "next_run",
        "name",
    ]

    def clean(self):
        super().clean()
        if self.schedule_type == "WEEKLY":
            if not self.weekdays:
                raise ValidationError({
                    "weekdays": "Weekdays cannot be empty for WEEKLY schedule."
                })

            try:
                days = [
                    int(x.strip())
                    for x in self.weekdays.split(",")
                    if x.strip()
                ]
            except ValueError:
                raise ValidationError({
                    "weekdays": "Weekdays must be comma-separated integers (0-6)."
                })

            invalid = [d for d in days if d not in range(7)]
            if invalid:
                raise ValidationError({
                    "weekdays": f"Invalid weekday(s): {invalid}. Valid values are 0-6 (Monday=0, Sunday=6)."
                })
    def __str__(self):
        return self.name

class TaskProgress(models.Model):
    STATUS_CHOICES = [
        ("PENDING", "Pending"),
        ("RUNNING", "Running"),
        ("SUCCESS", "Success"),
        ("FAILED", "Failed"),
        ("CANCELLED", "Cancelled"),
    ]

    task = models.CharField(max_length=120, db_index=True)
    module = models.CharField(max_length=50, blank=True, db_index=True)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
    )

    status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        default="RUNNING",
        db_index=True,
    )

    current = models.PositiveIntegerField(default=0)
    total = models.PositiveIntegerField(default=0)

    percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=0,
    )

    message = models.CharField(
        max_length=255,
        blank=True,
    )

    started_at = models.DateTimeField(auto_now_add=True)
    picked_at = models.DateTimeField(
        null=True,
        blank=True,
    )
    finished_at = models.DateTimeField(
        null=True,
        blank=True,
    )

    # 任务类型
    cmd = models.CharField(
        max_length=50,
        blank=True,
        default="",
        db_index=True,
    )

    # 执行参数
    data = models.JSONField(
        default=dict,
        blank=True,
    )

    # 优先级
    priority = models.PositiveSmallIntegerField(
        default=5,
        db_index=True,
    )
    error = models.TextField(
        blank=True,
        default="",
    )
    # 计划执行时间（为空表示立即执行）
    schedule_time = models.DateTimeField(
        null=True,
        blank=True,
        db_index=True,
    )

    # 执行此任务的 Worker
    worker = models.CharField(
        max_length=100,
        blank=True,
        default="",
    )
    retry_count = models.PositiveSmallIntegerField(
        default=0,
    )

    max_retry = models.PositiveSmallIntegerField(
        default=3,
    )
    # 建立者（Admin、API、Scheduler）
    class Meta:
        ordering = ["-started_at"]

    def __str__(self):
        return f"{self.task} ({self.status})"
class TaskLog(models.Model):

    LEVEL_CHOICES = [
        ("INFO", "INFO"),
        ("WARNING", "WARNING"),
        ("ERROR", "ERROR"),
    ]

    task = models.ForeignKey(
        TaskProgress,
        on_delete=models.CASCADE,
        related_name="logs",
    )

    level = models.CharField(
        max_length=100,
        choices=LEVEL_CHOICES,
        default="INFO",
    )

    message = models.TextField()

    created_at = models.DateTimeField(
        auto_now_add=True,
    )
    step = models.IntegerField(default=0)
    class Meta:
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.level} {self.message[:40]}"
class FileSequence(models.Model):
    # 用於區分不同業務，如 'barcode_cutting', 'order_export', 'rack_status'
    business_type = models.CharField(max_length=50, db_index=True)
    # 部門或分類
    category = models.CharField(max_length=20, db_index=True)
    # 日期
    date = models.DateField(default=timezone.now, db_index=True)
    # 當前已生成的最後一個序號
    last_seq = models.IntegerField(default=0)
    # 最後更新時間（可選，用於排查）
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        # 確保同一個業務、同一個部門、同一天只有一條計數記錄
        unique_together = ('business_type', 'category', 'date')

    def __str__(self):
        return f"{self.business_type}-{self.category}-{self.date}: {self.last_seq}"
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


class Tag(models.Model):
    """
    标签的数据模型
    """
    name = models.CharField(max_length=20, unique=True)
    used_count = models.IntegerField(default=1)
    # created_at = models.DateTimeField(default=datetime.datetime.now())
    created_at = models.DateTimeField(auto_now_add=True)

    def __unicode__(self):
        return self.name
    def __str__(self):
        return self.name

    class Meta:
        verbose_name = u'1.1 TAG'
        verbose_name_plural = verbose_name
        ordering = ["id"]

class KANBAN(models.Model):
    """
    标签的数据模型
    """
    name = models.CharField(max_length=30, unique=True)
    memo = models.CharField(max_length=30, blank=True,unique=False)

    def __unicode__(self):
        return self.name
    def __str__(self):
        return self.name
    class Meta:
        verbose_name = u'1.2 KANBAN'
        verbose_name_plural = verbose_name

#看板大段
class SECTION(models.Model):
    secid_text = models.CharField(max_length=2, default='',unique=True,  verbose_name='SEC_ID')
    secnum_int = models.IntegerField(default=0, verbose_name='工區')
    secname_text = models.CharField(max_length=30, default='', verbose_name='SEC_NM')
    dept_text = models.CharField(max_length=30, default='', verbose_name='DEPARTMENT')
    deptname_text = models.CharField(max_length=30, default='',blank=True, verbose_name='DEPARTMENT_NAME')

    class Meta:
        app_label = 'pki'
        verbose_name = u'2.3 工區'
        verbose_name_plural = verbose_name


    def __str__(self):
        return self.secname_text


def cover_directory_path(instance, filename):
    ext = filename.split('.').pop()
    filename = '{0}.{1}'.format(uuid.uuid4().hex[:10], ext)
    print(filename,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    return os.path.join('cover',filename)  # 系统路径分隔符差异，增强代码重用性,每個文件建立一個文件夾



class Video(models.Model):
    STATUS_CHOICES = (
        ('0', 'SEWING'),
        ('1', 'DOSO'),
    )
    title = models.CharField(max_length=100, blank=False, null=True)
    desc = models.CharField(max_length=255, blank=False, null=True)
    memo_text = models.TextField(blank=True, help_text='', verbose_name='操作說明')
    tags = models.ManyToManyField(Tag)
    # classification = models.ForeignKey(Classification, on_delete=models.CASCADE, null=True)
    file = models.FileField(upload_to='video/', max_length=255, verbose_name='視頻')
    cover = models.ImageField(upload_to='cover/', blank=True, null=True,
                              default='cover/cover.jpg')  # ' + getauuid() + + getauuid()[:10] +
    status = models.CharField(max_length=1, choices=STATUS_CHOICES, blank=True, null=True)
    create_time = models.DateTimeField(auto_now_add=True, blank=True, max_length=20)
    used_bool = models.BooleanField(default=True, verbose_name='激活')

    def save(self, *args, **kwargs):
        super(Video, self).save(*args, **kwargs)
        ext = self.file.path.split('.').pop()
        temp_img = cap1stframe(self.file.path, self.cover.path, self.title, self.desc)
        super(Video, self).save(*args, **kwargs)

        #coverfile = self.file.path.replace('video', 'cover').replace(ext, 'jpg')
        #print(self.cover.path,'aaaaaaaaaaaaaaaaaaa')

        # #temp_img.seek(0)
        # self.cover.save('ddddddddd.jpg', ContentFile(temp_img), save=False)
        #
        # videofilename = os.path.join(settings.MEDIA_ROOT, self.myfile.name)
        # coverfilename = os.path.join(settings.MEDIA_ROOT, self.myfile.name).replace('video/','cover/')
        #
        # self.cover.path =self.file.path+'.jpg'
        # self.file.path=self.file.path.replace('.jpg',str(self.id)+'.jpg')
        # #文件必須存在，可以先生產一個空白的
        # image = NewJPG()
        # filename=os.path.join(settings.MEDIA_ROOT, 'cover/'+ str(self.id) + '.jpg')
        # image.save(filename)
        # self.cover.path = filename
        # cap1stframe(self.file.path,self.cover.path,self.title,self.desc)
        #
        # super(Video, self).save(*args, **kwargs)
        # myimg = picAddText(self.cover.path)
        # cv2.save(myimg)
        #
        # super(Video, self).save(*args, **kwargs)
        # img.save(self.cover.path)

    class Meta:
        verbose_name = u'1.8 視頻'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.title or ""

    #
    # import cv2
    # video_path = "33.mp4"  # 视频文件路径
    # save_path = "your_save_path.jpg"  # 保存路径及文件名

    # # 打开视频文件
    # cap = cv2.VideoCapture(video_path)
    # if nto cap.isOpened():
    #     print("無法打開視頻文件")
    #     exit()
    # # 获取第一帧
    # ret, frame = cap.read()
    # # 保存第一帧为图片
    # cv2.imwrite(save_path, frame)
    # # 释放资源
    # cap.release()

    # 圖片上加文字
    # import cv2

    # 加载背景图片
    # bk_img = cv2.imread("background.jpg")
    # # 在图片上添加文字信息
    # cv2.putText(bk_img, "Hello World", (100, 300), cv2.FONT_HERSHEY_SIMPLEX,
    #             0.7, (255, 255, 255), 1, cv2.LINE_AA)
    # # 显示图片
    # cv2.imshow("add_text", bk_img)
    # cv2.waitKey()
    # # 保存图片
    # cv2.imwrite("add_text.jpg", bk_img)

    # 視頻上添加文字
    # import cv2
    # # 原始文件名
    # video = "demo.mp4"
    # # 运行后保存的文件名
    # result_video = "demo-result.mp4"
    # # 读取视频
    # cap = cv2.VideoCapture(video)
    # # 获取视频帧率
    # fps_video = cap.get(cv2.CAP_PROP_FPS)
    # # 设置写入视频的编码格式
    # fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    # # 获取视频宽度
    # frame_width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    # # 获取视频高度
    # frame_height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    # ####重要
    # videoWriter = cv2.VideoWriter(result_video, fourcc, fps_video, (frame_width, frame_height))
    #
    # #####可以做其他更改
    # frame_id = 0
    # while (cap.isOpened()):
    #     ret, frame = cap.read()
    #     if ret == True:
    #         frame_id += 1
    #         left_x_up = int(frame_width / frame_id)
    #         left_y_up = int(frame_height / frame_id)
    #         right_x_down = int(left_x_up + frame_width / 10)
    #         right_y_down = int(left_y_up + frame_height / 10)
    #         # 文字坐标
    #         word_x = left_x_up + 5
    #         word_y = left_y_up + 25
    #         cv2.rectangle(frame, (left_x_up, left_y_up), (right_x_down, right_y_down), (55, 255, 155), 5)
    #         cv2.putText(frame, 'frame_%s' % frame_id, (word_x, word_y), cv2.FONT_HERSHEY_SIMPLEX, 1, (55, 255, 155), 2)
    #
    #         # ****写入视频
    #         videoWriter.write(frame)
    #     else:
    #         videoWriter.release()
    #         break
    # VideoIndex = models.ManyToManyField(Video)
    # def save(self, *args, **kwargs):
    #     i = 0
    #     tag_list = set([t.strip() for t in self.tags if t.strip() != ''])
    #     for t in tag_list:
    #         i += 1  # 序号计数
    #
    #         # 统计标签
    #         try:
    #             tt = Tag.objects.get(name=t)
    #         except Tag.DoesNotExist:
    #             tt = Tag(name=t)  # 该标签首次出现，创建
    #         else:
    #             tt.used_count += 1  # 该标签已存在，增加使用计数
    #
    #         tt.save()
    #         self.tags.add(tt)  # 为照片添加标签，tags为多对多关系
    #     super(Video, self).save(*args, **kwargs)

from django.dispatch import receiver
from django.db.models.signals import post_save
@receiver(post_save, sender=Video)
def update_cover_Video(sender, instance, created, **kwargs):
    if created:
        # ext = instance.cover.path.split('.').pop()
        # filename=instance.cover.path.split('.').pop(0)
        filename = uuid.uuid4().hex[:10]+'.jpg'
        shutil.copy2(instance.cover.path,os.path.join(settings.MEDIA_ROOT, 'cover', filename))
        # os.rename(instance.cover.path, filename.replace('cover',''))
        instance.cover=os.path.join('cover', filename)
        instance.save()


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

class major_section(models.Model):
    major_section_code = models.CharField(
        max_length=10,
        verbose_name='大段',
        help_text='大段代號'
    )
    major_section_name = models.CharField(
        max_length=100,
        verbose_name='大段名稱',
        help_text='例如：輔料加工 Proses accessories'
    )
    used_bool = models.BooleanField(default=False, verbose_name='激活')

    class Meta:
        verbose_name = u'1.3.2 大段'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.major_section_name

class Group(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='班',
                            unique=True)
    dept_text = models.CharField(max_length=10, blank=True, help_text='', verbose_name='部門')
    worker_int = models.IntegerField(default=0, verbose_name='出勤')
    catolog_text = models.CharField(max_length=10, blank=True, help_text='', verbose_name='類別')
    sunriseline_text = models.CharField(max_length=3, blank=True, help_text='', verbose_name='吊掛線')
    memo_text = models.TextField(blank=True, help_text='', verbose_name='備注')

    class Meta:
        verbose_name = u'1.4 班'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.name
class Group_plan(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='班',
                            unique=False)
    workers_int = models.IntegerField(default=0, verbose_name='人數')
    mon_text = models.CharField(max_length=6, blank=False, help_text='', verbose_name='月份')
    workday_int = models.IntegerField(default=0, verbose_name='工作天數')
    worktime_float = models.FloatField(default=0, verbose_name='工作小時')
    workdayover_int = models.IntegerField(default=0, verbose_name='加班天數')
    worktimeover_float = models.FloatField(default=0, verbose_name='加班小時')
    monworkhours_float = models.FloatField(default=0, verbose_name='總工作時總')

    def save(self, *args, **kwargs):
        self.monworkhours_float = (
                                              self.workday_int * self.worktime_float + self.workdayover_int * self.worktimeover_float) * self.workers_int
        super(Group_plan, self).save(*args, **kwargs)

    class Meta:
        verbose_name = u'1.41 工時計劃'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.mon_text + self.name


class Group_worktime(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='班',
                            unique=False)
    workers_int = models.IntegerField(default=0, verbose_name='人數')
    mon_text = models.CharField(max_length=6, blank=False, help_text='', verbose_name='月份')
    workday_int = models.IntegerField(default=0, verbose_name='工作天數')
    worktime_float = models.FloatField(default=0, verbose_name='工作小時')
    workdayover_int = models.IntegerField(default=0, verbose_name='加班天數')
    worktimeover_float = models.FloatField(default=0, verbose_name='加班小時')
    monworkhours_float = models.FloatField(default=0, verbose_name='總工作時總')

    class Meta:
        verbose_name = u'1.42 實際工時'
        verbose_name_plural = verbose_name
        unique_together = ["name", "mon_text"]

    def __str__(self):
        return self.mon_text + '/' + self.name


class Group_kpi(models.Model):
    name = models.CharField(max_length=8, blank=False, help_text='', verbose_name='班',
                            unique=False)
    mon_text = models.CharField(max_length=6, blank=False, help_text='', verbose_name='月份')
    kpi_float = models.FloatField(default=0, verbose_name='績效分')

    class Meta:
        verbose_name = u'1.43 實際績效分'
        verbose_name_plural = verbose_name
        unique_together = ["name", "mon_text"]

    def __str__(self):
        return self.mon_text + self.name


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

class Basedata(models.Model):
    myname = models.CharField(u'类别', max_length=10, blank=True, help_text='类别',
                              unique=False)
    mydesc = models.CharField(u'代号', max_length=200, blank=True, help_text='名称',
                              unique=True)
    para1=models.CharField(u'参数1', max_length=60, blank=True, help_text='参数1',
                              unique=False)
    para2=models.CharField(u'参数2', max_length=30, blank=True, help_text='参数2',
                              unique=False)
    used_bool = models.BooleanField(default=False, verbose_name='使用')

    class Meta:
        ordering = ["myname"]
        verbose_name = u'0.2 基础数据'
        verbose_name_plural = verbose_name

    def __unicode__(self):  # __str__ on Python 3
        return self.mydesc

    def __str__(self):
        return self.mydesc


class UploadFile(models.Model):
    myname = models.CharField(u'类别', max_length=10, blank=True, help_text='类别',
                              unique=False)
    myfile = models.FileField(verbose_name='文件名', upload_to='files', blank=True,
                              null=True)

    def __str__(self):
        return self.myname


class LOG_File(models.Model):  # 用於存取各種結果文件給下載
    CATALOG_CHOICES = (
        ('0', 'TEMPLATE EXCEL'),
        ('1', 'FCS DIFF EXCEL'),
    )
    # catalog_text = models.CharField(u'分類', max_length=10, blank=True, help_text='类别',
    #                                 unique=False)
    catalog_text = models.CharField(verbose_name='文件分類',max_length=2, choices=CATALOG_CHOICES, blank=False, null=False)
    log_date = models.DateTimeField(auto_now=True)
    memo_text = models.CharField(u'KEY', max_length=60, blank=False, unique=False)
    F_file = models.FileField(verbose_name='文件名', upload_to='logfile', blank=True,
                              null=True)
    para1=models.CharField(u'参数1', max_length=200, blank=True, help_text='参数1',
                              unique=False)
    para2=models.CharField(u'参数2', max_length=40, blank=True, help_text='参数2',
                              unique=False)
    para3=models.CharField(u'参数3', max_length=40, blank=True, help_text='参数3',
                              unique=False)
    para4=models.CharField(u'参数4', max_length=40, blank=True, help_text='参数4',
                              unique=False)
    menu_text = models.TextField(blank=True, help_text='', verbose_name='使用說明')

    class Meta:
        verbose_name = u'0.3 LOG 文件分廠'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.catalog_text

class APS_File(models.Model):  # 用於存取各種結果文件給下載
    plan_text = models.CharField(max_length=20, unique=False,verbose_name='名稱')
    F_file = models.FileField(verbose_name='文件名', upload_to='logfile', blank=True,
                              null=True)
    only_style_text = models.CharField(
        max_length=1000,
        blank=True,
        default="",
        verbose_name="ONLY STYLE",
        help_text="多個 Similar_text 用逗號分隔；留空代表全部款式。",
    )
    fty_text=models.CharField(max_length=30, blank=False, help_text='一次一個',verbose_name='工廠')

    updatepo_bool = models.BooleanField(default=False, verbose_name='更新訂單或清除FCS_APS')
    updateplan_bool = models.BooleanField(default=False, help_text='排好的款號，直接拉入，不再重排，需手動清空',verbose_name='使用FCS_APS')
    minqty_int = models.IntegerField(default=False, verbose_name='訂單最小量')
    season_text=models.CharField(max_length=30, blank=False, help_text='逗号分隔',verbose_name='季節')
    pocrd_last_date= models.DateField(null=True, help_text='訂單范圍',verbose_name='訂單最晚貨期')
    buydate_last_date= models.DateField(null=True, help_text='訂單范圍',verbose_name='最晚下單日期')
    planstart_date= models.DateField(null=True, help_text='不能是假期',verbose_name='開始排單日期')
    planend_date= models.DateField(null=True, help_text='不能是假期',verbose_name='結束排單日期')

    hours_per_day_int=models.IntegerField(default=9, help_text='平均每天時數',verbose_name='工作時數')
    pre_leadtime_int=models.IntegerField(default=7, help_text='材料到上線',verbose_name='上線前置天數')
    priority_crd_int=models.IntegerField(default=30, help_text='開始N天內貨期優先',verbose_name='優先排入')


    ascending_int  = models.IntegerField(choices=((1,'最早上線'),(0,'最晚上線')),default=1, help_text='在材料緊張期按最上，避免停工', verbose_name='生產順序')
    material_priority_int=models.IntegerField(choices=((1,'材料'),(0,'貨期')),default=1, help_text='材料緊張期，按訂單材料正序,貨期緊張期，按訂單貨期正序', verbose_name='訂單排序')
    lineselect_int  = models.IntegerField(choices=((1,'款序優先'),(0,'最早可上線')),default=1, help_text='分多條線，輔助線結合設定開始上線期', verbose_name='生產線選擇')

    optimize_bool = models.BooleanField(default=False, verbose_name='優化生產線')

    memo_text = models.TextField(blank=True, help_text='', verbose_name='備注')
    class Meta:
        verbose_name = u'0.4 APS 排程'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.plan_text

class UploadFileForm(ModelForm):
    class Meta:
        model = UploadFile
        # fields = '__all__'
        fields = ('myfile',)
        labels = {
            'myname': _('備注'),
        }
        help_texts = {
            'myname': _('只是給自已備注一下.'),
        }
        # widgets = {
        #     'myname': Textarea(attrs={'cols': 80, 'rows': 3}),
        # }
        # fields = ['myname', 'myfile']


# def get_choices2(s):
#     c = Basedata.objects.filter(myname=s)
#     if c.exists():
#         choices = [(x.mydesc, x.mydesc) for x in c]
#     else:
#         choices = (
#             ('找管理员', '找管理员'),
#         )
#     return choices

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


class parts(models.Model):  #部位
    name_text = models.CharField(max_length=30, blank=False, unique=True,verbose_name='部位')
    class Meta:
        app_label = 'pki'
        verbose_name = u'1.51 部位'
        verbose_name_plural = verbose_name
    def __str__(self):
        return self.name_text
class sizes(models.Model):
    catalog_text= models.CharField(max_length=30, default='NIK',blank=False, verbose_name='種類')
    name_text = models.CharField(max_length=30, blank=False, verbose_name='尺碼')
    basesize_bool = models.BooleanField(default=False, verbose_name='基本碼')
    sn_int = models.IntegerField(default=0, verbose_name='序號')
    class Meta:
        app_label = 'pki'
        verbose_name = u'1.52 尺碼序'
        verbose_name_plural = verbose_name
        unique_together = ["catalog_text", "name_text"]
    def __str__(self):
        return self.name_text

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
    styledesc_text = models.CharField(max_length=100, blank=True, default='',verbose_name='中文品名')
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

class ITEM_type(models.Model):
    name = models.CharField(max_length=50, blank=False, help_text='', verbose_name='类型',
                            unique=True)
    used_bool = models.BooleanField(default=True, verbose_name='激活')

    class Meta:
        verbose_name = u'ITEM.1 類型'
        verbose_name_plural = verbose_name
        ordering = ["name"]

    def __str__(self):
        return self.name

class ITEM_PIC(models.Model):
    itemtype_text = models.ForeignKey(ITEM_type, on_delete = models.CASCADE, related_name = 'ITEM_PIC', verbose_name='類型')
    item_text = models.CharField(u'料號', max_length=30, blank=False,unique=True)
    photo = models.ImageField(upload_to='items/', blank=True, null=True,)
                              #default='cover/cover.jpg')
    desc_text = models.TextField(blank=True, null=True, verbose_name='DESC')

    class Meta:
        # 一定要加上app_label 才能其它app 引用
        app_label = 'pki'
        ordering = ["item_text",]
        verbose_name = u'ITEM.2 ITEM圖'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.item_text

    def image_tag(self):
        if (self.photo) and (self.photo.url is not None):
            return mark_safe('<img src="{}" height="60"/>'.format(self.photo.url))
        else:
            return ""


@receiver(post_save, sender=Style_fty)
def update_cover_Video(sender, instance, created, **kwargs):
    if created:
        ext = instance.photo.path.split('.').pop()
        filename = '{0}.{1}'.format(instance.style_text, ext)
        instance.photo=os.path.join(filename)
        instance.save()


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

class BUY_fty(models.Model):
    season_text = models.ForeignKey(Season, db_column='season_text', to_field='name',
                                    related_name='BUY_fty_season_text',
                                    blank=True, null=True, on_delete=models.PROTECT, verbose_name='季度')

    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    BUY_text = models.CharField(max_length=20, default='', blank=True, verbose_name='BUY')
    factoryname_text = models.ForeignKey(Factory, db_column='factoryname_text', to_field='name',
                                         related_name='BUY_fty_factoryname_text',
                                         blank=True, null=True, on_delete=models.PROTECT, verbose_name='廠')

    class Meta:
        # 一定要加上app_label 才能其它app 引用
        # app_label = 'pki'
        # ordering = ["season_text", 'style_text']
        verbose_name = u'2.1.1 BUY廠區'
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


class MAYRAP_IE(models.Model):
    # 款號	部位	IE(秒）	機器速度	機器秒數	人工秒數	機臺	鐳射	寬度

    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    rap_text = models.CharField(max_length=60, blank=False, unique=False, verbose_name='模版部位')
    machine_text = models.CharField(max_length=30, blank=False, unique=False, verbose_name='機器類型')
    machinelaser_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='鐳射')
    machinewidth_float = models.FloatField(default=0, verbose_name='機器寬度')
    ie_float = models.FloatField(default=0, verbose_name='IE')
    machineie_float = models.FloatField(default=0, verbose_name='機器IE')
    machinespeed_float = models.FloatField(default=0, verbose_name='機器速度')
    workerie_float = models.FloatField(default=0, verbose_name='人工IE')

    class Meta:
        verbose_name = u'2.8 RAP IE'
        verbose_name_plural = verbose_name
        unique_together = ["style_text", "rap_text"]

    def __str__(self):
        return self.style_text


class DOWNPORT(models.Model):
    # 款號	部位	IE(秒）	機器速度	機器秒數	人工秒數	機臺	鐳射	寬度
    season_text = models.CharField(max_length=4, default='TBA', blank=False, null=False, verbose_name='季節')
    style_text = models.CharField(max_length=30, blank=False, null=False, verbose_name='款號')
    col_text = models.CharField(max_length=8, blank=False, null=False, verbose_name='色組')
    item_text = models.CharField(max_length=30, blank=False, null=False, verbose_name='ITEM')
    isdown_bool = models.BooleanField(default=True, verbose_name='絨')
    itemcol_text = models.CharField(max_length=30, blank=False, null=False, verbose_name='ITEM COL')
    vendor_text = models.CharField(max_length=10, blank=False, null=False, verbose_name='VENDOR')
    downport_float = models.FloatField(default=0, verbose_name='充絨口數')

    class Meta:
        verbose_name = u'2.9 DOWN PORT'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "style_text", "col_text", "item_text", ]
        indexes = [ models.Index(fields=["season_text", "style_text", "col_text", "item_text", ])]

    def __str__(self):
        return self.style_text


class Style_lt(models.Model):
    season_text = models.ForeignKey(Season, db_column='season_text', to_field='name',
                                    related_name='Style_lt_season_text',
                                    blank=True, null=True, on_delete=models.PROTECT, verbose_name='季度')
    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    LongestFabric_int = models.IntegerField(default=0, verbose_name='布天數')
    TransitTime_int = models.IntegerField(default=0, verbose_name='運輸天數')
    Lt_int = models.IntegerField(default=0, verbose_name='到廠天數')
    Longvendor_itext = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='最晚廠商')
    Longitem_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='最晚ITEM')
    Mainvendor_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布廠商')
    Mainitem_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布ITEM')

    class Meta:
        verbose_name = u'2.8 款號lt'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "style_text"]
        indexes = [ models.Index(fields=["season_text", "style_text"])]

    def __str__(self):
        return self.style_text


class Material_lt(models.Model):
    customer_text = models.CharField(max_length=3, blank=True, null=True, verbose_name='客戶')
    season_text = models.CharField(max_length=4, blank=True, null=True, verbose_name='季節')
    style_text = models.CharField(u'款號', max_length=30, blank=False, null=True, unique=False)
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    mpo_text = models.CharField(u'MPO', max_length=20, null=True, blank=True, unique=False)
    buy_date = models.DateField(null=True, verbose_name='下單日期')
    fty_text = models.CharField(max_length=8, blank=True, null=True, verbose_name='厂')
    group_text = models.CharField(max_length=4, blank=True, null=True, verbose_name='最早班別')
    poqty_int = models.IntegerField(default=0, null=True, verbose_name='加裁數')
    predays_int = models.IntegerField(default=0, null=True, verbose_name='配套天數')
    prod_date = models.DateField(blank=True, null=True, verbose_name='上線日期')
    Material_date = models.DateField(blank=True, null=True, verbose_name='標准到廠期')
    MaterialPO_date = models.DateField(blank=True, null=True, verbose_name='預計到廠期')
    delayday_int = models.IntegerField(default=0, null=True, verbose_name='DELAY天數')
    MaterialF_date = models.DateField(blank=True, null=True, verbose_name='主料最晚交期')
    Lt_int = models.IntegerField(default=0, null=True, verbose_name='到廠天數')
    TransitTime_int = models.IntegerField(default=25, null=True, verbose_name='運輸天數')

    Material_text = models.CharField(max_length=200, blank=True, null=True, verbose_name='備注')
    Longvendor_itext = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='最晚廠商')
    Longitem_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='最晚ITEM')
    Mainvendor_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布廠商')
    Mainitem_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布ITEM')
    MaterialA_date = models.DateField(blank=True, null=True, verbose_name='副料到廠期')

    def save(self, *args, **kwargs):
        self.Material_date = datetime.timedelta(days=self.Lt_int) + self.buy_date
        if (not self.TransitTime_int is None) and (not self.MaterialF_date is None):
            self.MaterialPO_date = datetime.timedelta(days=self.TransitTime_int) + self.MaterialF_date
        if self.prod_date != None:
            self.predays_int = (self.prod_date - self.Material_date).days
        if self.MaterialPO_date != None:
            self.delayday_int = (self.Material_date - self.MaterialPO_date).days

        super(Material_lt, self).save(*args, **kwargs)

    class Meta:
        verbose_name = u'2.9 配套期'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "mpo_text"]
        indexes = [ models.Index(fields=["season_text", "mpo_text"])]

    def __str__(self):
        return self.style_text


class Material_set(models.Model):  # 配套表
    customer_text = models.CharField(max_length=3, blank=True, null=True, verbose_name='客戶')
    season_text = models.CharField(max_length=4, blank=True, null=True, verbose_name='季別')
    style_text = models.CharField(u'STYLE', max_length=30, blank=False, null=True, unique=False)
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    mpo_text = models.CharField(u'MPO', max_length=20, null=True, blank=True, unique=False)
    buy_date = models.DateField(null=True, verbose_name='下單日')
    fty_text = models.CharField(max_length=8, blank=True, null=True, verbose_name='分廠')
    group_text = models.CharField(max_length=4, blank=True, null=True, verbose_name='最早班別')
    poqty_int = models.IntegerField(default=0, null=True, verbose_name='訂單數')
    prod_date = models.DateField(blank=True, null=True, verbose_name='最早上線日')
    FMaterial_sep = models.CharField(max_length=1, blank=True, null=True, verbose_name='分批')
    FMaterial_date = models.DateField(blank=True, null=True, verbose_name='F預計最晚到廠')
    FLongvendor_itext = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='F預計最晚廠商')
    FLongitem_text = models.CharField(max_length=60, blank=True, null=True, unique=False, verbose_name='F預計最晚料號')
    FMainvendor_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布廠商')
    FMainitem_text = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='主布料號')
    AMaterial_date = models.DateField(blank=True, null=True, verbose_name='A預計最晚到廠')
    ALongvendor_itext = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='A預計最晚廠商')
    ALongitem_text = models.CharField(max_length=60, blank=True, null=True, unique=False, verbose_name='A預計最晚料號')
    PMaterial_date = models.DateField(blank=True, null=True, verbose_name='P預計最晚到廠')
    PLongvendor_itext = models.CharField(max_length=30, blank=True, null=True, unique=False, verbose_name='P預計最晚廠商')
    PLongitem_text = models.CharField(max_length=60, blank=True, null=True, unique=False, verbose_name='P預計最晚料號')
    Fpredays_int = models.IntegerField(default=0, null=True, verbose_name='配套天數-主料')
    Apredays_int = models.IntegerField(default=0, null=True, verbose_name='配套天數-副料')
    Ppredays_int = models.IntegerField(default=0, null=True, verbose_name='配套天數-包裝')
    Material_text = models.CharField(max_length=200, blank=True, null=True, verbose_name='備注')

    class Meta:
        verbose_name = u'2.9.1 配套期'
        verbose_name_plural = verbose_name
        unique_together = ["season_text", "mpo_text"]
        indexes = [ models.Index(fields=["season_text", "mpo_text"])]

    def __str__(self):
        return self.style_text


class Material_trace(models.Model):
    used_bool = models.BooleanField(default=False, verbose_name='結案')
    trace_date = models.DateField(blank=True, null=True, verbose_name='跟蹤日期')
    customer_text = models.CharField(max_length=3, blank=True, null=True, verbose_name='客戶')
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(u'款號', max_length=30, blank=False, null=True, unique=False)
    mpo_text = models.CharField(u'MPO', max_length=20, null=True, blank=True, unique=False)
    buy_date = models.DateField(null=True, verbose_name='下單日期')
    fty_text = models.CharField(max_length=8, blank=True, null=True, verbose_name='厂')
    group_text = models.CharField(max_length=4, blank=True, null=True, verbose_name='最早班別')
    poqty_int = models.IntegerField(default=0, null=True, verbose_name='加裁數')
    predays_int = models.IntegerField(default=0, null=True, verbose_name='配套天數')
    prod_date = models.DateField(blank=True, null=True, verbose_name='上線日期')
    Material_date = models.DateField(blank=True, null=True, verbose_name='標准到廠期')
    MaterialPO_date = models.DateField(blank=True, null=True, verbose_name='預計到廠期')
    Material_text = models.TextField(blank=True, null=True, verbose_name='追蹤內容')

    class Meta:
        verbose_name = u'2.92 材料跟蹤'
        verbose_name_plural = verbose_name
        unique_together = ["style_text", "mpo_text"]
        indexes = [ models.Index(fields=["style_text", "mpo_text"])]

    def __str__(self):
        return self.style_text


class Notes_trace(models.Model):
    used_bool = models.BooleanField(default=False, verbose_name='結案')
    trace_date = models.DateField(blank=True, null=True, verbose_name='跟蹤日期')
    end_date = models.DateField(blank=True, null=True, verbose_name='結束日期')
    incharged_text = models.CharField(max_length=12, blank=True, null=True, verbose_name='負責人')
    subject_text = models.CharField(max_length=60, blank=True, null=True, verbose_name='主題')
    desc_text = models.TextField(blank=True, null=True, verbose_name='追蹤內容')
    result_text = models.TextField(blank=True, null=True, verbose_name='結果')

    class Meta:
        verbose_name = u'2.93 事件跟蹤'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.subject_text


class Material_status(models.Model):
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(u'款號', max_length=30, blank=False, null=True, unique=False)
    mpo_text = models.CharField(u'MPO', max_length=20, null=True, blank=True, unique=False)
    poqty_int = models.IntegerField(default=0, null=True, verbose_name='加裁數')
    lastpi_date = models.DateField(default='', blank=True, null=True, verbose_name='主料最晚交期')
    MaterialF_text = models.TextField(blank=True, null=True, verbose_name='主料')
    MaterialA_text = models.TextField(blank=True, null=True, verbose_name='副料')
    Material_ship = models.TextField(blank=True, null=True, verbose_name='在途')
    Material_fac = models.TextField(blank=True, null=True, verbose_name='到廠')

    class Meta:
        verbose_name = u'2.91 材料狀態'
        verbose_name_plural = verbose_name
        unique_together = ["style_text", "mpo_text"]
        indexes = [ models.Index(fields=["style_text", "mpo_text"])]

    def __str__(self):
        return self.style_text


class Notes_payable(models.Model):
    warein_date = models.CharField(max_length=20, blank=True, null=True, verbose_name='倉入到廠日期')
    delivery_date = models.DateField(default='', blank=True, null=True, verbose_name='收貨日期')
    ponum_text = models.CharField(max_length=30, blank=True, verbose_name='採購單號')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    buy_text = models.CharField(max_length=30, blank=True, verbose_name='BUY')
    mpo_text = models.CharField(max_length=20, blank=True, verbose_name='MPO')
    color_text = models.CharField(max_length=50, blank=True, verbose_name='色號')
    vendor_text = models.CharField(max_length=300, blank=True, verbose_name='廠商名稱')
    shipno_text = models.CharField(max_length=30, blank=True, verbose_name='船班代號')
    item_text = models.CharField(max_length=60, blank=True, verbose_name='料號')
    qty_int = models.IntegerField(default=0, null=True, verbose_name='本次驗收量')

    class Meta:
        verbose_name = u'2.93 應付評價'
        verbose_name_plural = verbose_name


# class Material_detail(models.Model):
#     shipstatus_text = models.CharField(max_length=10, null=True, blank=True, unique=False, verbose_name='狀態')
#     style_text = models.CharField(max_length=30, null=True, blank=True, unique=False, verbose_name='STYLE')
#     closed_int = models.IntegerField(default=0, null=True, verbose_name='結案')
#     shipstatusmemo_text = models.CharField(max_length=30, null=True, blank=True, unique=False, verbose_name='狀態說明')
#     buy_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='BUY')
#     mpo_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='MPO')
#     pcqty_int = models.IntegerField(default=0, null=True, verbose_name='採購量')
#     shipedqty_int = models.IntegerField(default=0, null=True, verbose_name='點收量')
#     wareqty_int = models.IntegerField(default=0, null=True, verbose_name='倉入量')
#     materialtype_text = models.CharField(max_length=2, null=True, blank=True, unique=False, verbose_name='料別')
#     customer_text = models.CharField(max_length=10, null=True, blank=True, unique=False, verbose_name='客戶')
#     season_text = models.CharField(max_length=10, null=True, blank=True, unique=False, verbose_name='季別')
#     verdor_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='廠商')
#     verdorname_text = models.CharField(max_length=60, null=True, blank=True, unique=False, verbose_name='廠商名稱')
#     pcpo_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='採購單號')
#     materialno_text = models.CharField(max_length=60, null=True, blank=True, unique=False, verbose_name='料號')
#     col_text = models.CharField(max_length=60, null=True, blank=True, unique=False, verbose_name='色號')
#     unit_text = models.CharField(max_length=10, null=True, blank=True, unique=False, verbose_name='單位')
#     pc_date = models.DateField(default='', blank=True, null=True, verbose_name='採購日期')
#     rq_date = models.DateField(default='', blank=True, null=True, verbose_name='需求日期')
#     pi_date = models.DateField(default='', blank=True, null=True, verbose_name='廠商確認交期')
#     delay_date = models.DateField(default='', blank=True, null=True, verbose_name='遲期交期 ')
#     reqestqty_int = models.IntegerField(default=0, null=True, verbose_name='最新需求')
#     pcmin_int = models.IntegerField(default=0, null=True, verbose_name='採購MIN')
#     pctotalqty_int = models.IntegerField(default=0, null=True, verbose_name='合計採購量')
#     balanceqty_int = models.IntegerField(default=0, null=True, verbose_name='點收欠數')
#     dq_pc_int = models.IntegerField(default=0, null=True, verbose_name='抵扣在途')
#     dq_ware_int = models.IntegerField(default=0, null=True, verbose_name='抵扣存倉')
#     shipno_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='船班')
#     planshipno_text = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='預計船班')
#     curshipqty_int = models.IntegerField(default=0, null=True, verbose_name='本次點收量')
#     free_int = models.IntegerField(default=0, null=True, verbose_name='免費')
#     warein_date = models.DateField(default='', blank=True, null=True, verbose_name='倉入日期')
#     cuwareinqty_int = models.IntegerField(default=0, null=True, verbose_name='本次倉入量')
#     shipport_int = models.CharField(max_length=20, null=True, blank=True, unique=False, verbose_name='港口')
#     planatc_date = models.DateField(default='', blank=True, null=True, verbose_name='計算到廠日')
#     etc_date = models.DateField(default='', blank=True, null=True, verbose_name='ETC')
#     actetc_date = models.DateField(default='', blank=True, null=True, verbose_name='異動ETC')
#     etc_date = models.DateField(default='', blank=True, null=True, verbose_name='ETD')
#     actetc_date = models.DateField(default='', blank=True, null=True, verbose_name='異動ETD')
#     eta_date = models.DateField(default='', blank=True, null=True, verbose_name='ETA')
#     acteta_date = models.DateField(default='', blank=True, null=True, verbose_name='異動ETA')
#     atc_date = models.DateField(default='', blank=True, null=True, verbose_name='ATC')
#     actatc_date = models.DateField(default='', blank=True, null=True, verbose_name='異動ATC')
#
#     class Meta:
#         verbose_name = u'2.94 物料狀態'
#         verbose_name_plural = verbose_name

class Vendor_area(models.Model):
    customer_text = models.CharField(max_length=6, blank=True, verbose_name='客戶')
    vendor_text = models.CharField(max_length=300, blank=True, verbose_name='廠商')
    vendorname_text = models.CharField(max_length=300, blank=True, verbose_name='廠商名稱')
    area_text = models.CharField(max_length=30, blank=True, verbose_name='區域')
    pidate2etc_int = models.IntegerField(default=0, null=True, verbose_name='結關天數')

    class Meta:
        verbose_name = u'1.7 廠商區域'
        verbose_name_plural = verbose_name


# class Area_shipment(models.Model):
#     area_text = models.CharField(max_length=30, blank=True, verbose_name='區域')
#     weekno2etc_int = models.IntegerField(default=2, null=True, verbose_name='結關周幾')
#     etc2eta_int = models.IntegerField(default=7, null=True, verbose_name='運輸天數')
#     atc_int = models.IntegerField(default=3, null=True, verbose_name='清關天數')
#
#     class Meta:
#         verbose_name = u'1.8 運輸期'
#         verbose_name_plural = verbose_name
#
#     def __str__(self):
#         return self.style_text


# 大促任务表，给日历用的
class Events(models.Model):  # 轉款事件表
    start_date = models.DateField(null=True, blank=True)  # 任务预计完成日期，默认持续时间是一整天，所以不需要end_date
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    factoryname_text = models.ForeignKey(Factory, db_column='factoryname_text', to_field='name',
                                         related_name='Events_factoryname_text',
                                         blank=True, null=True, on_delete=models.PROTECT, verbose_name='廠')
    group_text = models.CharField(max_length=8, blank=True, help_text='', verbose_name='班', unique=False)
    styleco_text = models.CharField(blank=False, choices=[('NEW', 'NEW'), ('CO', 'CO'), ('FCO', 'FCO')],
                                    help_text='TYPE',
                                    max_length=10, verbose_name='翻單')
    lean_text = models.CharField(max_length=20, blank=True, help_text='', verbose_name='负责人', unique=False)

    class Meta:
        verbose_name = u'1.7 转款计划'
        verbose_name_plural = verbose_name

# 以下為視頻項目
# class Classification(models.Model):
#     list_display = ("title",)
#     title = models.CharField(max_length=100,blank=True, null=True)
#     status = models.BooleanField(default=True)
#
#     class Meta:
#         db_table = "v_classification"
