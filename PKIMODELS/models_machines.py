from django.db import models
from django.conf import settings
import pandas as pd
import numpy as np
import datetime
from django.db.models import JSONField,Sum
from ..models.models_base import Style_fty,Group
from ..models.models_weekplan import weekplan_master
from django.urls import path

class mc_model(models.Model):
    name_text = models.CharField(max_length=14, unique=True,blank=True, verbose_name='模具')
    class Meta:
        verbose_name = u'11.1 模具'
        verbose_name_plural = verbose_name
    def __str__(self):
        return self.name_text

class mc_list(models.Model):
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False, help_text='TYPE',
                                  verbose_name='設備')
    model_text = models.ManyToManyField(mc_model, blank=True)
    mc_name_text = models.CharField(max_length=10, default='', blank=False, verbose_name='機器名稱')
    is_active = models.BooleanField(default=True, db_index=True, verbose_name='是否使用', )
    class Meta:
        verbose_name = u'11.2 機器列表'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.mc_name_text

class mc_parts(models.Model):   #款式部件
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False, help_text='TYPE',
                                  verbose_name='設備')
    style_text = models.CharField(u'款號', max_length=30, blank=False,null=True, unique=False)
    ie_int=models.IntegerField(default=70, help_text='秒數',verbose_name='IE')
    part=models.CharField(max_length=50,default='19x13', help_text='部位',verbose_name='部位')
    pcs_int=models.IntegerField(default=1, help_text='每件部位數量',verbose_name='拉鏈數量')
    used_bool = models.BooleanField(default=False, verbose_name='使用')
    class Meta:
        verbose_name = u'11.3 款式部件'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f'{self.style_text}:{self.part}'

class mc_parts_detail(models.Model):
    part = models.ForeignKey(mc_parts, on_delete=models.CASCADE, related_name='mc_parts_details')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    length_text=models.CharField(max_length=20, blank=True, verbose_name='length')
    model_text = models.ForeignKey(mc_model, on_delete=models.CASCADE, related_name='mc_parts_details',null=True,
    blank=True)
    class Meta:
        verbose_name = u'11.4 款式部件明細'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"part for {self.model_text}: {self.size_text}"

class po_master(models.Model):
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False,help_text='TYPE',
                                  verbose_name='設備')
    group_text = models.ForeignKey(Group, on_delete=models.CASCADE, related_name='po_masters')
    style_text = models.ForeignKey(mc_parts, on_delete=models.CASCADE, related_name='po_masters')
    start_date = models.DateField(verbose_name='開始日期')
    end_date = models.DateField(verbose_name='結束日期',null=True, blank=True)
    poqty_int=models.IntegerField(default=0, help_text='加工數量',verbose_name='加工數量')
    daily_int=models.IntegerField(default=0, help_text='日需求',verbose_name='日需求')
    earlyday_int=models.IntegerField(default=0, help_text='提前生產天',verbose_name='提前')
    ie_int=models.IntegerField(default=70, help_text='秒數',verbose_name='IE')  #直接取自PART,不要另外設置
    closed_bool=models.BooleanField(default=False, verbose_name='關閉')
    class Meta:
        verbose_name = u'11.5 加工主表'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"part for {self.group_text}: {self.style_text}"

class po_detail(models.Model):
    po_master = models.ForeignKey(po_master, on_delete=models.CASCADE, related_name='po_details')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    priority_int=models.IntegerField(default=0, help_text='順序', verbose_name='順序')
    model_text = models.CharField(max_length=20, blank=True, verbose_name='模具')
    qty_int = models.IntegerField(default=0, help_text='數量', verbose_name='數量')

    class Meta:
        verbose_name = u'11.6 加工明細表'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"part for {self.po_master}"

# 2025.07.18 新的做法，從派工單
class mcpo_master(models.Model):
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False,help_text='TYPE',
                                  verbose_name='設備')
    mcpo_master = models.ForeignKey(weekplan_master, on_delete=models.CASCADE, related_name='mcweekplan_master')
    earlyday_int=models.IntegerField(default=0, help_text='提前生產天',verbose_name='提前')
    ie_int=models.IntegerField(default=70, help_text='秒數',verbose_name='IE')  #直接取自PART,不要另外設置
    closed_bool=models.BooleanField(default=False, verbose_name='關閉')
    class Meta:
        verbose_name = u'11.5 MC加工主表'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"part for {self.mcpo_master}"



class mcpo_detail(models.Model):
    mcpo_master = models.ForeignKey(mcpo_master, on_delete=models.CASCADE, related_name='mcpo_details')
    col_text = models.CharField(max_length=8, verbose_name='色組')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    priority_int=models.IntegerField(default=0, help_text='順序', verbose_name='順序')
    model_text = models.CharField(max_length=20, blank=True, verbose_name='模具')
    qty_int = models.IntegerField(default=0, help_text='數量', verbose_name='數量')
    prod_date = models.DateField(blank=True, null=True,verbose_name='目標日期')
    class Meta:
        verbose_name = u'11.6 MC加工明細表'
        verbose_name_plural = verbose_name
    def __str__(self):
        return f"part for {self.mcpo_master}"

def po_master_data(request):
    # 獲取所有closed_bool=True的PO_MASTER數據
    masters = po_master.objects.filter(closed_bool=True).values(
        'id', 'group_text', 'style_text', 'start_date', 'end_date', 'poqty_int'
    )
    result = []
    for master in masters:
        # 按priority_int排序，獲取size_text並用/連接,这里要加上type_text
        sizes = PO_DETAIL.objects.filter(pomaster_id=master['id']).order_by('priority_int').values_list('size_text', flat=True)
        size_text = '/'.join(sizes)
        master_data = {
            'id': master['id'],
            'group_text': master['group_text'],
            'style_text': master['style_text'],
            'start_date': master['start_date'].strftime('%Y-%m-%d %H:%M:%S'),
            'end_date': master['end_date'].strftime('%Y-%m-%d %H:%M:%S'),
            'poqty_int': master['poqty_int'],
            'size_text': size_text
        }
        result.append(master_data)
    return JsonResponse(result, safe=False)


class mc_plan(models.Model):   #機器的排程
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False, help_text='TYPE',
                                  verbose_name='設備')
    pomaster_id=models.IntegerField(blank=True,null=True, verbose_name='parent_id')
    podetail_id=models.IntegerField(blank=True, null=True,verbose_name='parent_id')
    mc_text = models.CharField(max_length=10, blank=True, verbose_name='機器')
    prod_date = models.DateField(verbose_name='生產日期')
    task_id = models.CharField(max_length=30, blank=True, verbose_name='任務號')
    group_text = models.CharField(max_length=10, blank=True, verbose_name='group')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='style')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='SIZE')
    model_text = models.CharField(max_length=20, blank=True, verbose_name='model')
    qty_int=models.IntegerField(default=0, help_text='數量', verbose_name='數量')
    hours_float=models.FloatField(default=0, null=True, verbose_name='使用小時')
    idle_float=models.FloatField(default=0, null=True, verbose_name='空閉小時')
    class Meta:
        verbose_name = u'11.7 機器計劃'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"part for {self.mc_text}"

class po_plan(models.Model):  #待生產的排程
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False, help_text='TYPE',
                                  verbose_name='設備')
    pomaster_id=models.IntegerField(default=0,  verbose_name='parent_id')
    podetail_id=models.IntegerField(default=0,  verbose_name='parent_id')
    task_id = models.CharField(max_length=30, blank=True, verbose_name='任務號')
    group_text = models.CharField(max_length=10, blank=True, verbose_name='group')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='style')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='SIZE')
    model_text = models.CharField(max_length=20, blank=True, verbose_name='model')
    qty_int=models.IntegerField(default=0, help_text='數量', verbose_name='數量')
    prod_date = models.DateField(verbose_name='生產日期')
    mc_text = models.CharField(max_length=10, blank=True, verbose_name='機器')
    start_date = models.DateField(verbose_name='開始日期')
    end_date = models.DateField(verbose_name='結束日期')
    due_date = models.DateField(verbose_name='貨期日期')
    hours_float=models.FloatField(default=0, null=True, verbose_name='使用小時')
    class Meta:
        verbose_name = u'11.8 生產計劃'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"PLAN for {self.group_text} :{self.style_text}"


class mcpo_plan(models.Model):  #待生產的排程
    choice_list = (
        ('MAY TUI', 'MAY TUI'),
        ('MAY THEU', 'MAY THEU'),
        ('MAY DOSO', 'MAY DOSO')
    )
    type_text = models.CharField(max_length=20,choices=choice_list, blank=False, help_text='TYPE',
                                  verbose_name='設備')
    pomaster_id=models.IntegerField(default=0,  verbose_name='mcpo_master_id')
    podetail_id=models.IntegerField(default=0,  verbose_name='mcpo_detail_id')
    task_id = models.CharField(max_length=30, blank=True, verbose_name='任務號')
    group_text = models.CharField(max_length=10, blank=True, verbose_name='group')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='style')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='SIZE')
    model_text = models.CharField(max_length=20, blank=True, verbose_name='model')
    qty_int=models.IntegerField(default=0, help_text='數量', verbose_name='數量')
    prod_date = models.DateField(verbose_name='生產日期')
    mc_text = models.CharField(max_length=10, blank=True, verbose_name='機器')
    due_date = models.DateField(verbose_name='计划生产日期')
    hours_float=models.FloatField(default=0, null=True, verbose_name='使用小時')
    class Meta:
        verbose_name = u'11.8 MC生產計劃'
        verbose_name_plural = verbose_name

    def __str__(self):
        return f"PLAN for {self.group_text} :{self.style_text}"


