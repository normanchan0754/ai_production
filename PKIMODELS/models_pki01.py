from __future__ import unicode_literals
from django.db import models, transaction
from django.conf import settings
from django.core.files.storage import FileSystemStorage
from import_export.admin import ImportExportModelAdmin
from import_export import resources
from ..models.models_sch import *
from ..models.models_base import *
from ..myunit import *
# from ..mymodelunit import *
from ..connect_server import *
import pandas as pd
import numpy as np
import datetime
from django.db.models import F, Q, Avg, OuterRef, Subquery, Sum, Max, Min, Value, Min, ExpressionWrapper, FloatField
from django.db.models.functions import Round
# from dateutil.relativedelta import relativedeltashee
from decimal import Decimal
from django.shortcuts import render, redirect
from django.utils import timezone

# Create your models here.
class DialyFobManager(models.Manager):
    # datetime.date(2021, 6, 21)
    def get_lastday(self):
        # return list(self.all().aggregate(Max('prod_date')).values())[0]
        return self.aggregate(last_day=Max('prod_date'))['last_day']

    def get_lastday_lt(self, lt):
        # Customer.objects.filter(used_bool=True).values_list('id', flat=True).distinct()
        # last = list(self.all().values_list('prod_date').distinct().order_by('-prod_date'))[lt]
        # return last[0]
        dates = (
            self.values_list('prod_date', flat=True)
            .distinct()
            .order_by('-prod_date')
        )
        return dates[lt]

    def workhours_lastdays(self, lt):  # 还没有写完
        return self.filter(prod_date__gte=datetime.datetime.today() + datetime.timedelta(days=lt)).values('prod_date',
                                                                                                          'group_text').annotate(
            dayhour_float=Sum("wkhour_float") / Avg("sewingworker_int"))  # Sum('dayhour_float'))

    def get_Dialy_FAC(self, mon, fac, fobonly, showfac, showcst):  # 日結3每日明細
        df = pd.DataFrame.from_records(
            self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text__in=fac).values())
        df = dict_diangoChange(df, 'daily3', False)
        df['FOB'] = df['FOB總計']
        df.rename(columns={"組別": "班組", "分廠": "工廠", "QC數量": "數量"}, inplace=True)

        total = df.copy()
        total['季節'] = ''
        # total['客戶'] = total['MPO'].apply(lambda s: 'NIK' if (s[0:4] == 'MNIK') or (s[0:4] == 'MFAN') else s[1:4])

        if showfac == 'false':
            total['工廠'] = ''
        if showcst == 'false':
            total['客戶'] = ''

        # 沒有客戶，沒有季節
        if len(fac) > 1:  # 多個工廠
            total['季節'] = ''
            # total['客戶'] = ''
            indexfields = ['工廠', '季節', '客戶']
        else:
            total['季節'] = ''
            indexfields = ['工廠', '季節', '班組']

        total = pd.pivot_table(total, index=indexfields, columns=['生产月'], values=['數量', 'FOB'], aggfunc='sum',
                               fill_value=0, margins=True,
                               margins_name='匯總')
        total = total.stack(level=-2)  # trans fob amt
        total = total.stack(level=-1)  # trans po qty
        total = total.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
        total.rename(columns={"level_3": "項目"}, inplace=True)
        # total = build_formatters(total)

        if fobonly == 2:
            total = total[total['項目'] == 'FOB']
        return total

    def get_history_dailyPIC(self, mon, fac):  # FAB,QTY BY FAC  #月份的格式不一樣

        base_qs = self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text__in=fac)
        detail = pd.DataFrame()
        if len(base_qs) > 0:
            df = pd.DataFrame.from_records(base_qs.values())
            df = dict_diangoChange(df, 'daily3', False)
            detail = df.copy()

            # detail["STYLE"] = detail["STYLE"].apply(lambda s: style2cstyle(s))
            detail.rename(columns={"組別": "班組", "STYLE": "款號"}, inplace=True)
            detail['WEEK'] = detail['登數日期'].apply(lambda s: firstdayofweek(s))  # s.strftime("%y%V"))  # 將日期轉為周
            detail = detail.drop_duplicates(subset=["班組", "WEEK"], keep='last')  #
            detail.sort_values(['班組', 'WEEK', '款號'], inplace=True)
            detail['nonew'] = (detail['班組'] == detail['班組'].shift(1)) & (detail['款號'] == detail['款號'].shift(1))
            detail['款號'] = detail.apply(lambda s: '===' if s['nonew'] else s['款號'], axis=1)
            print(detail)
            detail = pd.pivot_table(detail, index=['班組'], columns=['WEEK'], values=['款號'], aggfunc=np.max,
                                    fill_value='')
            detail = droplevel(detail, '款號', '')
            detail['廠'] = detail['班組'].apply(lambda s: 'X' + s[:1])
        return detail

    def get_HISTORY_PIC(self, mon, fac):  # FAB,QTY BY FAC
        base_qs = self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text__in=fac)
        df = pd.DataFrame.from_records(base_qs.values())
        df = dict_diangoChange(df, 'daily3', False)
        detail = df.copy()
        detail['WEEK'] = detail['登數日期'].apply(lambda s: firstdayofweek(s))  # s.strftime("%y%V"))  # 將日期轉為周
        detail = detail.drop_duplicates(subset=["組別", "WEEK"], keep='last')  #
        detail['nonew'] = (detail['組別'] == detail['組別'].shift(1)) & (detail['STYLE'] == detail['STYLE'].shift(1))
        detail['STYLE'] = detail.apply(lambda s: '===' if s['nonew'] else s['STYLE'], axis=1)

        detail = pd.pivot_table(detail, index=['組別'], columns=['WEEK'], values=['STYLE'], aggfunc=np.max,
                                fill_value='')
        detail = droplevel(detail, 'STYLE', '')
        detail['廠'] = detail['組別'].apply(lambda s: 'X' + s[:1])
        # 再將周的第一天轉為日期
        # detail['WEEK']=detail['WEEK'].apply(lambda s:s.strptime("%y%V"))
        return detail

    def get_customer(self, fac, lt=7):  # FAB,QTY BY FAC
        # print('get_customer',fac, 'aaaaaaaaaaaaaaaaaaaaaaaaa')
        base_qs = self.filter(prod_date__gte=self.get_lastday() + datetime.timedelta(days=-lt),
                              fty_text__in=fac).exclude(mpo_text=0)
        detail = pd.DataFrame.from_records(base_qs.values())
        detail = dict_diangoChange(detail, 'daily3', False)
        detail['客戶'] = detail['MPO'].apply(lambda s: s[1:4])
        detail['DATE'] = detail['登數日期'].apply(lambda s: s.strftime('%m%d'))
        detail = detail.drop_duplicates(subset=['DATE', '組別'], keep='last')
        detail = pd.pivot_table(detail, index=['客戶', ], columns=['DATE'], values=['QC數量'], aggfunc=['count'],
                                fill_value='')

        detail.fillna(0, inplace=True)
        detail.reset_index(drop=False, inplace=True)
        detail.columns = [
            ' '.join(col).replace('count', '').replace('QC數量', '').strip() for col in detail.columns.values]
        return detail

    def get_groupot(self, fac, lt=7):  # FAB,QTY BY FAC
        base_qs = DialyFob.objects.filter(fty_text__in=fac,
                                          prod_date__gte=self.get_lastday() + datetime.timedelta(days=-lt), ).values(
            'group_text',
            'prod_date').annotate(
            WK=Avg("sewingworker_int"), WKHRS=Sum("wkhour_float"), )

        detail = pd.DataFrame.from_records(base_qs.values())
        # # 將 Excel 日期序列號轉換為可讀日期（可選）
        # # 45717 是 2025-03-01，Pandas 可以直接處理
        # df['date'] = pd.to_datetime(df['date'], origin='1899-12-30', unit='D')

        detail['DATE'] = detail['prod_date'].apply(lambda s: s.strftime('%m%d'))
        detail = pd.pivot_table(detail, index=['fty_text', 'group_text', 'WK', 'DATE'], values=['WKHRS'],
                                aggfunc=['sum'],
                                fill_value='')
        detail.reset_index(inplace=True)
        detail.columns = [
            ' '.join(col).replace('sum', '').strip() for col in detail.columns.values]

        detail['HRS'] = detail['WKHRS'] / detail['WK']
        detail = detail[detail['HRS'] > 8.5]

        # 先將工作小時分類為加班(>8)或不加班(<=8)
        detail['OT'] = detail['HRS'].apply(lambda x: 'OT' if x > 8 else 'NOT')

        # # 按工廠和加班狀態統計
        # detail = detail.groupby(['fty_text', 'OT'])['group_text'].count().unstack()

        # 方法2：也可以用 crosstab
        # detail = pd.crosstab(detail['fty_text'], detail['OT'])
        # 創建交叉表：FTY 為行，date 為列，統計加班和不加班數量
        # 這裡我們用 'GROUP' 計數每個日期下的生產線數量
        detail = pd.crosstab(index=detail['fty_text'],
                             columns=detail['DATE'],
                             values=detail['group_text'],
                             aggfunc='count')

        detail.reset_index(inplace=True)

        # 填充缺失值為 0
        detail = detail.fillna(0)
        # 添加行的匯總數（每個 FTY 的總計）
        # 添加行的匯總數（排除 fty_text 列）
        # numeric_columns = detail.columns.drop('fty_text')  # 獲取所有數值列
        # detail['總計'] = detail[numeric_columns].sum(axis=1)

        # 添加列的匯總數（最後一行）
        numeric_columns = detail.columns.drop('fty_text')  # 獲取所有數值列
        detail.loc['總計'] = detail[numeric_columns].sum(axis=0)

        # 修正 fty_text 列的最後一行值
        detail.loc['總計', 'fty_text'] = '總計'
        return detail

    def get_curr_style(self):
        df = pd.DataFrame.from_records(self.filter().values())
        last_styles_unique = df.self(['group_text']).apply(
            lambda x: x.loc[x[x['prod_date'] == x['prod_date'].max()]['QTY'].idxmax()]).reset_index(drop=True)
        return last_styles_unique[['group_text', 'ftystyle_text']]

    def get_queryset(self):
        return DialyFobQuerySet(self.model, using=self._db)

    def past_active_days(self, days_count=7):
        active_dates = (
            self.order_by('-prod_date')
            .values_list('prod_date', flat=True)
            .distinct()[:days_count]
        )

        return self.filter(
            prod_date__in=Subquery(active_dates)
        )
        # return self.get_queryset().past_active_days(days_count)

    def with_metrics(self):
        return self.get_queryset().with_metrics()

class DialyFob(models.Model):
    group_text = models.CharField(max_length=4, blank=True, verbose_name='班')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='厂')
    prod_date = models.DateField(default=0, verbose_name='日期', null=True)
    pmon_str = models.CharField(max_length=6, blank=True, verbose_name='月份')
    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    mpo_text = models.CharField(u'MPO', max_length=20, blank=True, unique=False)
    erpstyle_text = models.CharField(u'ERP款號', max_length=30, blank=True, unique=False)
    qty_int = models.IntegerField(default=0, verbose_name='數量')
    hour_int = models.IntegerField(default=0, verbose_name='工时')
    sewingworker_int = models.IntegerField(default=0, verbose_name='出勤')
    dayhour_float = models.FloatField(default=0, verbose_name='工作小時')
    fob_float = models.FloatField(default=0, verbose_name='FOB')
    cmt_float = models.FloatField(default=0, verbose_name='CMT')

    FOB_H = models.FloatField(default=0, verbose_name='FOB/H')
    CMT_H = models.FloatField(default=0, verbose_name='CMT/H')
    CSTNAME = models.CharField(u'客戶', max_length=6, blank=True, unique=False)

    wkierate_float = models.FloatField(default=0, verbose_name='車工IE達成率')
    wkie_float = models.FloatField(default=0, verbose_name='IE車工')  # 單件
    wkhour_float = models.FloatField(default=0, verbose_name='車工出勤人工時')

    ftystyle_text = models.CharField(max_length=12, blank=True, verbose_name='工廠款號')
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)

    class Meta:
        # ordering = ['prod_date', ] #会影响values 的group by
        # 名字要与admin中的一致，才能migrate
        app_label = 'pki'
        verbose_name = u'3.1 日產值'
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=['prod_date']),
            models.Index(fields=['fty_text']),
            models.Index(fields=['group_text']),
            models.Index(fields=['CSTNAME']),
            models.Index(fields=['prod_date', 'fty_text']),
            models.Index(fields=['prod_date', 'fty_text', 'group_text']),
        ]

    objects = DialyFobManager()

    # def CSTNAME(self):  # 計算欄位要顯示在修改頁面中只能定義在只讀欄位中(否則不顯示):readonly_fields = ('sc',) return '%s,%s' % (self.family_name, self.given_name)
    #     #CST = lambda s: 'NIK' if self.mpo_text[:3]=='MNIK' or self.mpo_text[:3]=='MFAN' else 'TNF'
    #     CST = 'NIK' if self.mpo_text[:4]=='MNIK' or self.mpo_text[:4]=='MFAN' else 'TNF'
    #     return '%s' % (CST)
    # CSTNAME.short_description = '客戶' # 用於顯示時的名字 , 沒有這個,欄位標題將顯示'name'

    def save(self, *args, **kwargs):  # creat bulf 不會激發SAVE
        self.CSTNAME = self.mpo_text[1:4]
        #        self.CSTNAME = 'NIK' if self.mpo_text != 0 and (
        #                self.mpo_text[:4] == 'MNIK' or self.mpo_text[:4] == 'MFAN') else self.mpo_text[1:4]
        super(DialyFob, self).save(*args, **kwargs)

    def __str__(self):
        return self.group_text

class FtyGroup(models.Model):
    # fty_text = models.CharField(max_length=5, blank=True, verbose_name='厂')
    # group_text = models.CharField(max_length=4, blank=True, verbose_name='班')
    fty_text = models.ForeignKey(Factory, db_column='fty_text', to_field='name', related_name='FtyGroup_fty_text',
                                 blank=True, null=True, on_delete=models.PROTECT, verbose_name='廠')
    group_text = models.ForeignKey(Group, db_column='group_text', to_field='name', related_name='FtyGroup_group_text',
                                   blank=True, null=True, on_delete=models.PROTECT, verbose_name='班')
    dept_text = models.CharField(max_length=4, db_column='dept_text', blank=True, verbose_name='组')
    type_text = models.ForeignKey(Styletype, db_column='type_text', to_field='name', related_name='FtyGroup_type_text',
                                  blank=True, null=True, on_delete=models.PROTECT, verbose_name='主款式')
    type2_text = models.ForeignKey(Styletype, db_column='type2_text', to_field='name',
                                   related_name='FtyGroup_type2_text',
                                   blank=True, null=True, on_delete=models.PROTECT, verbose_name='次款式')
    type3_text = models.ForeignKey(Styletype, db_column='type3_text', to_field='name',
                                   related_name='FtyGroup_type3_text',
                                   blank=True, null=True, on_delete=models.PROTECT, verbose_name='備選')

    Pocket_text = models.ManyToManyField(Employee, blank=True, verbose_name='開袋工')
    last_edit_timestamp = models.DateTimeField(auto_now=True, db_column='last_edit_timestamp', verbose_name='修改时间')

    class Meta:
        # ordering = ['fty_text', 'dept_text','group_text'] #会影响values 的group by
        # 名字要与admin中的一致，才能migrate
        verbose_name = u'2.2 组别技能'
        verbose_name_plural = verbose_name

    def __str__(self):
        return '%s廠 %s' % (self.fty_text, self.group_text)

class PO_erpManager(models.Manager):
    def get_season(self):  # 取今天以後貨期的season
        seasonlist = self.filter(pocrd_date__gt=datetime.datetime.today()).values_list('season_text',
                                                                                       flat=True).distinct()
        return seasonlist

    def get_MPO(self):  # 取今天以後貨期的season
        MPOlist = self.filter(pocrd_date__gt=datetime.datetime.today()).values_list('mpo_text',
                                                                                    flat=True).distinct()
        return MPOlist

    def get_po_erp(self, crdlt=1, MPO='ALL', SIZE='L'):  # 派工数多于加裁数

        # 不要銷樣！未派工的不要，下周出貨不會未派工,先加到自已，需要再展開,加數量不要加在SB
        # 要加上已OA的數量，取下周出現的MPO, MPO 派工數>加裁數
        print('get_po_erp', crdlt, MPO)
        crdlt = int(crdlt)
        if MPO != 'ALL':
            df_mpo = self.filter(mpo_text=MPO).values('mpo_text').distinct()
        else:
            df_mpo = self.filter(Q(poqty_int__gt=0), ~Q(mpo_text__endswith='S'), ~Q(mpo_text__endswith='Q'),
                                 ~Q(mpo_text__endswith='P'),
                                 Q(pocrd_date__gte=skip_monday(
                                     datetime.datetime.strftime(datetime.datetime.today(), "%Y%m%d"), crdlt)),
                                 Q(pocrd_date__lte=skip_sunday(
                                     datetime.datetime.strftime(datetime.datetime.today(), "%Y%m%d"),
                                     crdlt))).values('mpo_text').distinct()

        df_po = pd.DataFrame.from_records(
            self.filter(~Q(shipmode_text='SB'),
                        Q(mpo_text__in=df_mpo.values_list('mpo_text'))).values())
        # DF_PO 可能是空的

        df_po = df_po[[
            'buy_text',
            'style_text',
            'customer_text',
            'season_text',
            'mpo_text',
            'cpo_text',
            'col_text',
            'cty_text',
            'pono_text',
            'poitem_text',
            'poqty_int',
            'pcqty_int',
            'opoqty_int',
            'pocrd_date',
            'size_text',
            'ftyname_text',
        ]]

        # 有可能是空的
        df_oa_stock = pd.DataFrame.from_records(
            PO_OA.objects.filter(oa_mpo_text__in=df_mpo).values())

        if len(df_oa_stock) > 0:
            # df_all.rename(columns={
            #     'oa_mpo_text': 'mpo_text',
            #     'oa_cpo_text': 'cpo_text',
            #     'oa_cty_text': 'cty_text',
            #     'oa_pono_text': 'pono_text',
            #     'oa_poitem_text': 'poitem_text',
            #     'oa_opoqty_int': 'opoqty_int',
            #     'oa_poqty_int': 'poqty_int',
            #     'oa_size_text': 'size_text',
            #     'oa_pocrd_date': 'pocrd_date',
            # }, inplace=True)
            # 原始PO要減OA數量，補OA要加上OA數量
            # df_po = pd.merge(df_po, df_oa_stock[['cpo_text', 'col_text', 'size_text', 'adjust_qty_int']], how='left',
            #                  on=['cpo_text', 'col_text', 'size_text'])
            df_po = pd.merge(df_po, df_oa_stock[['oa_cpo_text', 'oa_col_text', 'oa_size_text', 'adjust_qty_int']],
                             left_on=['cpo_text', 'col_text', 'size_text'],
                             right_on=['oa_cpo_text', 'oa_col_text', 'oa_size_text'],
                             how='left', )
            df_po.fillna(0, inplace=True)
        else:
            df_po['adjust_qty_int'] = 0

        df_po['is_SIZE'] = df_po['size_text'].apply(lambda s: 1 if s == SIZE else 0)
        # 先按輔助列降序（1 表示以 'A' 開頭，0 表示其他），再按 'name' 排序
        df_po = df_po.sort_values(by=['mpo_text', 'cpo_text', 'is_SIZE', 'size_text'],
                                  ascending=[True, True, False, True])
        # 刪除輔助列（可選）
        df_po = df_po.drop(columns=['is_SIZE'])

        df_po['diff_qty_int'] = df_po['pcqty_int'] - df_po['poqty_int'] - df_po['adjust_qty_int']
        # 只能保留一筆
        # 每個SIZE的余數
        # df_po['SL_PC-SL_SHIP'] = df_po.groupby(['mpo_text', 'col_text', 'size_text'])['diff_qty_int'].transform('sum')

        # 步驟 1：按 SIZE 計算 SL_PC - SL_SHIP 的總和並更新 balance_size
        df_po['balance_size'] = df_po.groupby(['mpo_text', 'col_text', 'size_text'])['diff_qty_int'].transform('sum')

        # 步驟 2：按條件分配 balance_size 到 DIV_SIZE
        def allocate_div(group):
            balance = group['balance_size'].iloc[0]  # 該 SIZE 的 balance_size
            group['DIV_SIZE'] = 0  # 初始化 DIV

            if balance <= 0:
                return group  # 如果 balance_size <= 0，所有 DIV 保持 0

            # 找出滿足條件的行 (diff_qty_int > balance_size)
            priority_rows = group['diff_qty_int'] > 0  # 這裡改為 > 0，因為需要正值分配
            if not priority_rows.any():
                return group

            # 按 SL_PC - SL_SHIP 從大到小排序
            eligible_rows = group[priority_rows].sort_values('diff_qty_int', ascending=False)
            remaining_balance = balance

            # 循環分配
            for idx, row in eligible_rows.iterrows():
                if remaining_balance <= 0:
                    break
                # 分配 min(SL_PC - SL_SHIP, 剩餘 balance)
                allocation = min(row['diff_qty_int'], remaining_balance)
                group.loc[idx, 'DIV_SIZE'] = allocation
                remaining_balance -= allocation

            return group

        # 按 SIZE 分組並應用分配邏輯
        df_po = df_po.groupby(['mpo_text', 'col_text', 'size_text']).apply(allocate_div).reset_index(drop=True)

        df_po['MPO_PCQTY'] = df_po.groupby(['mpo_text', 'col_text'])['pcqty_int'].transform('sum')  # 已经日期排序
        df_po['MPO_POQTY'] = df_po.groupby(['mpo_text', 'col_text'])['poqty_int'].transform('sum')  # 已经日期排序
        # df_po['MPO_STOCK'] = df_po['MPO_PCQTY'] - df_po['MPO_POQTY']
        # MPO 不分SIZE的余數
        df_po['MPO_STOCK'] = df_po.groupby(['mpo_text', 'col_text', 'size_text'])['DIV_SIZE'].transform('sum')

        df_po['PO_OPOQTY'] = df_po.groupby(['pono_text', 'poitem_text', 'col_text'])['opoqty_int'].transform(
            'sum')
        df_po['PO_POQTY'] = df_po.groupby(['pono_text', 'poitem_text', 'col_text'])['poqty_int'].transform(
            'sum')
        df_po['PO_ADJQTY'] = df_po.groupby(['pono_text', 'poitem_text', 'col_text'])['adjust_qty_int'].transform(
            'sum')
        # df_po['PO_MORETRUE']=df_po['PO_POQTY']>df_po['PO_OPOQTY']
        # 要判斷是否可以加裁

        # df_po['PO_OPQTY_3%'] = df_po['PO_OPOQTY'].apply(lambda s: int(s * 1.03))

        df_po['PO_OPQTY_3%'] = df_po.apply(
            lambda s: int(s['PO_OPOQTY'] * 1.03 - s['PO_POQTY'] - s['PO_ADJQTY']) if (
                    s['PO_POQTY'] > s['PO_OPOQTY']) else 0, axis=1)
        # df_po['PO_OPQTY_3%'] = df_po.apply(lambda s: int(s['PO_OPOQTY']*1.03- s['PO_POQTY'])  )

        # 分配值：如果累積和 <= total，分配 Sales；否則分配剩餘部分或 0
        df_po['DIV'] = df_po[df_po['diff_qty_int'] > 0]['MPO_STOCK'].where(df_po['MPO_STOCK'] <= df_po['PO_OPQTY_3%'],
                                                                           (df_po['PO_OPQTY_3%'] - df_po[
                                                                               'MPO_STOCK'].shift(1,
                                                                                                  fill_value=0)).clip(
                                                                               lower=0))
        df_po['DIV'].fillna(0, inplace=True)

        # 步驟 2：按條件分配 balance_size 到 DIV
        def allocate_div(group):
            balance = group['balance_size'].iloc[0]  # 該 SIZE 的 balance_size
            group['DIV_SIZE'] = 0  # 初始化 DIV

            if balance <= 0:
                return group  # 如果 balance_size <= 0，所有 DIV 保持 0

            # 找出滿足條件的行 (diff_qty_int > balance_size)
            priority_rows = group['diff_qty_int'] > 0  # 這裡改為 > 0，因為需要正值分配
            if not priority_rows.any():
                return group

            # 按 SL_PC - SL_SHIP 從大到小排序
            eligible_rows = group[priority_rows].sort_values('diff_qty_int', ascending=False)
            remaining_balance = balance

            # 循環分配
            for idx, row in eligible_rows.iterrows():
                if remaining_balance <= 0:
                    break
                # 分配 min(SL_PC - SL_SHIP, 剩餘 balance)
                allocation = min(row['diff_qty_int'], remaining_balance)
                group.loc[idx, 'DIV_SIZE'] = allocation
                remaining_balance -= allocation

            return group

        df_po.rename(columns={
            'buy_text': 'BUY',
            'style_text': 'STYLE',
            'customer_text': '客戶',
            'season_text': '季別',
            'mpo_text': 'MPO',
            'cpo_text': 'CPO',
            'col_text': 'COL',
            'size_text': 'SIZE',
            'cty_text': 'CTY',
            'pono_text': 'PO',
            'poitem_text': 'ITEM',
            'poqty_int': 'SL_SHIP',
            'pcqty_int': 'SL_PC',
            'opoqty_int': 'SL_PO',
            'pocrd_date': 'CRD',
            'ftyname_text': 'FTY',
            'adjust_qty_int': 'ADJ',
            'diff_qty_int': 'EXTRA',
            'DIV': 'DIV',
        }, inplace=True)

        # df_po['PO_SN'] = df_po[df_po['MPO_STOCK']>df_po['PO_OPQTY_3%']].groupby(['mpo_text', 'col_text',]).cumcount() + 1
        # 可裁數
        # df_po['PO_POQTY'] = df_po.groupby(['pono_text','poitem_text','col_text'])['pcqty_int'].transform('sum')  # 已经日期排序
        # df_po['PO_SHIPMOREQTY'] = df_po['PO_OPQTY_3%'] - df_po['MPO_POQTY']
        # df_po['MPO_ADDQTY'] = df_po.groupby(['mpo_text', 'col_text'])['PO_ADDQTY'].transform('sum')  # 已经日期排序
        # df_po['STOCK'] = df_po['MPO_STOCK'] - df_po['MPO_ADDQTY']   #負數轉JSON 有問題
        # 派工數-調整數!=加裁數
        df_poleft = df_po[df_po['MPO_PCQTY'] > df_po['MPO_POQTY']]

        # df_poleft.drop(
        #     columns=['balance_size', 'MPO_PCQTY', 'MPO_POQTY', 'MPO_STOCK', 'PO_OPOQTY', 'PO_POQTY', 'PO_OPQTY_3%', ],
        #     inplace=True)

        df_poleft = df_poleft[['STYLE',
                               'MPO',
                               'CPO',
                               'COL',
                               'SIZE',
                               'SL_PO',
                               'SL_SHIP',
                               'SL_PC',
                               'EXTRA',
                               'ADJ',
                               'DIV',
                               'CRD',
                               'FTY',
                               'BUY',
                               '客戶',
                               '季別',
                               'CTY',
                               'PO',
                               'ITEM',
                               ]]

        # df_poleft.sort_values(by=['mpo_text','col_text','size_text', 'cpo_text', 'diff_qty_int',], inplace=True)

        # df_poleft = pd.merge(df_poleft, df_po[
        #     ['cpo_text', 'col_text', 'poitem_text', 'opoqty_int', 'size_text', 'poqty_int', 'pocrd_date',
        #      'cty_text', ]], how='left', on=['cpo_text', 'col_text', 'size_text'])
        # df_poleft = pd.merge(df_poleft, df_po[
        #     ['mpo_text','cpo_text', 'col_text', 'poitem_text', 'opoqty_int', 'size_text', 'poqty_int','pcqty_int', 'pocrd_date',
        #      'cty_text', ]], how='left', on=['cpo_text', 'col_text', 'size_text'])
        # 可被調整的數量，貨期必須大於一周
        # df_poleft.sort_values(by=['最新交期', 'STYLE'], inplace=True)

        ######################################################################
        # rolling FUNCTION 的使用
        # data['salary_rolling_sum_1'] = data['salary'].rolling(3, min_periods=1).sum()
        ######################################################################
        df_poleft = build_formatters(df_poleft, 0)
        return df_poleft

class PO_erp(models.Model):
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY', db_index=True)
    buy_date = models.DateField(blank=True, null=True, verbose_name='下單日')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE', db_index=True)
    customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶', db_index=True)
    season_text = models.CharField(max_length=4, blank=True, verbose_name='季別', db_index=True)
    prodtype_text = models.CharField(max_length=12, blank=True, null=True, verbose_name='产品大类')
    mpo_text = models.CharField(max_length=14, blank=True, verbose_name='MPO')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='C/PO#')
    col_text = models.CharField(max_length=20, blank=True, verbose_name='色組')
    cty_text = models.CharField(max_length=20, blank=True, verbose_name='出貨國別')
    pono_text = models.CharField(max_length=50, blank=True, verbose_name='客戶P.O.')
    poitem_text = models.CharField(max_length=60, blank=True, verbose_name='P.O. ITEM')
    poqty_int = models.IntegerField(default=0, verbose_name='加裁數')
    pcqty_int = models.IntegerField(default=0, verbose_name='派工數')
    export_date = models.DateField(default=0, blank=True, null=True, verbose_name='預計出口日')
    pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='最新交期')
    cpocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='CPO交期')
    cpocrdr_date = models.DateField(default=0, blank=True, null=True, verbose_name='異動貨期')
    crdmon_text = models.CharField(max_length=8, blank=True, verbose_name='交期年月')
    shipmode_text = models.CharField(max_length=8, blank=True, verbose_name='出貨方式')
    groupname_text = models.CharField(max_length=30, blank=True, verbose_name='GROUP NAME')
    crdmon_text = models.CharField(max_length=8, blank=True, verbose_name='綜合交期年月')
    buygroup_text = models.CharField(max_length=30, blank=True, verbose_name='Buy Group')
    purgroup_text = models.CharField(max_length=30, blank=True, verbose_name='Purchase Group')
    cur_text = models.CharField(max_length=3, blank=True, verbose_name='幣別')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    priority = models.IntegerField(default=0, blank=True, null=True, verbose_name='訂單優先級')
    opoqty_int = models.IntegerField(default=0, verbose_name='訂單數')
    market_date = models.DateField(default=0, blank=True, null=True, verbose_name='市場需求日期')
    fob_dec = models.DecimalField(default=0, max_digits=10, decimal_places=2, verbose_name='FOB')
    amt_dec = models.DecimalField(default=0, max_digits=9, decimal_places=2, verbose_name='訂單金額')
    ie_dec = models.DecimalField(default=0, max_digits=10, decimal_places=2, verbose_name='IE')

    ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='調控分廠', default='TBA',
                                    db_index=True)
    ftyarea_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='時控廠區', default='TBA',
                                    db_index=True)

    ftystyle_text = models.CharField(max_length=30, blank=True, verbose_name='工廠款號')
    basestyle_text = models.CharField(max_length=12, blank=True, verbose_name='基本款')
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)
    fabric_int = models.IntegerField(default=0, verbose_name='松布天數')
    proctype_text = models.CharField(max_length=10, blank=True, unique=False, verbose_name='加工類型', default='TBA')
    schcode_text = models.CharField(max_length=2, blank=True, verbose_name='前置編號', default='T4')
    podesc_text = models.CharField(max_length=100, blank=True, default='',verbose_name='訂單備注說明')
    objects = PO_erpManager()

    class Meta:
        verbose_name = u'3.4 訂單明細ERP'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.style_text

class PolistManager(models.Manager):

    def get_FOBQTY_FAC(self, mon, fac, fobonly, showfac,
                       showcst):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
        df = pd.DataFrame.from_records(
            self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], planfty_text__in=fac).values())
        # 如裏沒有記錄，馬上返回
        if len(df) > 0:
            df = dict_diangoChange(df, 'Polist', False)

            if showfac == 'false':
                df['工廠'] = ''
            if showcst == 'false':
                df['客戶'] = ''

            df['訂單金額'] = df['訂單金額'].astype(int)
            df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['CRD MON'],
                                values=['訂單金額', '订单数量'],
                                aggfunc='sum',
                                fill_value=0,
                                margins=True, margins_name='匯總')
            df = df.stack(level=-2)  # trans fob amt
            df = df.stack(level=-1)  # trans po qty
            df = df.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon

            df.rename(columns={"level_3": "項目"}, inplace=True)
            df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
            df = pd.concat([df, df.groupby(['工廠', '項目'], as_index=False).sum()]).sort_values(
                ['工廠', '客戶', '订单类型'])
            df.loc[df['客戶'].isnull(), '客戶'] = '合計'
            df = df.fillna('')

            # df = build_formatters(df)
            # filter 輸出結果
            if fobonly == 2:
                df = df[df['項目'] == '訂單金額']
        return df

    def get_pobuy(self, mon, fac, fobonly, showfac,
                  showcst):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
        buylist = self.filter(crdmon_text__gte=mon[0], planfty_text__in=fac).values_list('buy_text', flat=True)
        df = pd.DataFrame.from_records(
            self.filter(buy_text__in=buylist, planfty_text__in=fac).values())
        # 如裏沒有記錄，馬上返回
        if len(df) > 0:
            df = dict_diangoChange(df, 'Polist', False)

            if showfac == 'false':
                df['工廠'] = ''
            if showcst == 'false':
                df['客戶'] = ''

            df['訂單金額'] = df['訂單金額'].astype(int)
            df = pd.pivot_table(df, index=['BUY', '客戶', '订单类型', '工廠'], columns=['CRD MON'],
                                values=['訂單金額', '订单数量'],
                                aggfunc='sum',
                                fill_value=0,
                                margins=False, margins_name='匯總')
            df = df.stack(level=-2)  # trans fob amt
            df = df.stack(level=-1)  # trans po qty
            df = df.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon

            df.rename(columns={"level_4": "項目"}, inplace=True)
            df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
            df = pd.concat([df, df.groupby(['工廠', '項目'], as_index=False).sum()]).sort_values(
                ['工廠', '客戶', '订单类型'])
            condition = df['BUY'].str.len() > 20
            df = df[~condition]
            print(df)
            # df.loc[df['客戶'].isnull(), '客戶'] = '合計'
            df = df.fillna('')
            # df['工廠']=' '.join([str(s) for s in fac])
            # df['工廠'] =fac
            # df = build_formatters(df)

            # filter 輸出結果
            if fobonly == 2:
                df = df[df['項目'] == '訂單金額']

        return df

    def get_unplan_FORMAT(self, fcsonly, season_list):  # 變成erp的格式
        if 'ALL' in season_list:
            df = pd.DataFrame.from_records(self.filter(bulk_text=fcsonly).values())
        else:
            df = pd.DataFrame.from_records(self.filter(bulk_text=fcsonly, sea_text__in=season_list).values())
        # print(fcsonly,season_list)
        # print(df.head())
        # 可能找不到FCS,會出錯

        df = df[[
            'customer_text',
            'sea_text',
            'style_text',
            'buy_text',
            'crdmon_text',
            'poqty_int',
            'crd_date',
            'buy_date',
            'planfty_text',
        ]]
        df.rename(columns=
        {
            'customer_text': '客戶',
            'sea_text': '季別',
            'style_text': 'STYLE',
            'buy_text': 'BUY',
            'crdmon_text': '交期年月',
            'crd_date': '最新交期',
            'poqty_int': '件數',
            'buy_date': '下單日',
            'planfty_text': '調控分廠',
        }, inplace=True)

        return df

    # def get_Fcs_POLISTPIC(self, mon):  # FAB,QTY BY FAC
    #     # base_qs = self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1],bulk_text='FCS')
    #     base_qs = self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1])
    #     df = pd.DataFrame.from_records(base_qs.values())
    #     df = dict_diangoChange(df, 'Polist', False)
    #     detail = df.copy()
    #     df_fty = pd.DataFrame.from_records(Style_fty.objects.all().values())
    #     # detail = pd.merge(detail, df_fty[['season_text_id', 'style_text', 'Similar_text']],
    #     #                                 how='left', left_on=['季別', 'STYLE' ],
    #     #                                 right_on=['season_text_id', 'style_text'])
    #
    #     detail = get_factory(detail, '季別', 'STYLE', 'BUY', 'Similar_text', )
    #
    #     detail = pd.pivot_table(detail, index=['客戶', 'Similar_text', '订单类型','工廠'], columns=['CRD MON'], values=['订单数量'],
    #                             aggfunc={'订单数量':np.sum},fill_value=0,margins=True)
    #     detail.reset_index(drop=False, inplace=True)
    #
    #     detail = pd.merge(df_fty[['Similar_text', 'style_text']].drop_duplicates(subset=["Similar_text"], keep='last'),detail,
    #                                     how='right', left_on=['Similar_text' ],
    #                                     right_on=['Similar_text'])
    #
    #     detail.rename(columns={'style_text': 'STYLE'}, inplace=True)
    #
    #     # detail = pd.pivot_table(detail, index=['订单类型', '季別', '客戶', 'STYLE', '工廠'], columns=['CRD MON'], values=['订单数量'],
    #     #                         aggfunc=np.sum, fill_value=0)
    #
    #     detail.columns = [''.join(col).strip().replace('sum', '').replace('订单数量', '') for col in
    #                       detail.columns.values]
    #     return detail

    def get_Fcs_POLISTPIC2(self, mon, faclist):  # FAB,QTY BY FAC
        base_qs = self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], planfty_text__in=faclist)
        # print('get_Fcs_POLISTPIC2', base_qs)
        df = pd.DataFrame.from_records(base_qs.values())
        detail = df.copy()
        df_fty = pd.DataFrame.from_records(Style_fty.objects.all().values())
        detail = get_factory(detail, 'sea_text', 'style_text', 'buy_text', 'Similar_text', 'photo')
        # detail.info()
        detail.rename(
            columns={'customer_text': '客戶', 'styletype_text': '订单类型', 'factoryname_text': '工廠',
                     'poqty_int': '订单数量',
                     'crdmon_text': 'CRD MON', },
            inplace=True)
        detail = pd.pivot_table(detail, index=['客戶', 'Similar_text', '订单类型', '工廠'], columns=['CRD MON'],
                                values=['订单数量'],
                                aggfunc={'订单数量': np.sum}, fill_value=0, margins=True)
        detail.reset_index(drop=False, inplace=True)
        detail = pd.merge(detail,
                          df_fty[['Similar_text', 'style_text', 'photo']].drop_duplicates(subset=["Similar_text"],
                                                                                          keep='last'),

                          how='right', left_on=['Similar_text'],
                          right_on=['Similar_text'])
        detail.rename(columns={'style_text': 'STYLE'}, inplace=True)
        detail.columns = [''.join(col).strip().replace('sum', '').replace('订单数量', '') for col in
                          detail.columns.values]

        return detail

    def get_Fcs_POLISTPIC3(self, base_qs):  # FAB,QTY BY FAC
        print('get_Fcs_POLISTPIC3', )
        detail = pd.DataFrame.from_records(base_qs.values('sea_text', 'customer_text',
                                                          'style_text',
                                                          'buy_text',
                                                          'planfty_text',
                                                          'series_text',
                                                          'QTY',
                                                          ))
        detail = get_factory(detail, 'sea_text', 'style_text', 'buy_text', 'Similar_text', 'photo')
        # 這裏導致DOUBLE
        detail['Similar_text'].fillna('TBA', inplace=True)
        detail['series_text'].fillna('TBA', inplace=True)
        detail['customer_text'].fillna('TBA', inplace=True)
        detail['planfty_text'].fillna('TBA', inplace=True)

        detail = pd.pivot_table(detail, index=['customer_text', 'Similar_text', 'series_text', 'planfty_text'],
                                # columns=['buy_text'],
                                values=['QTY'],
                                aggfunc={'QTY': np.sum}, fill_value=0, margins=False)

        detail.reset_index(drop=False, inplace=True)
        detail.columns = [''.join(col).strip().replace('sum', '') for col in
                          detail.columns.values]
        # 以下要加FILTER, 可以提升速度
        df_fty = pd.DataFrame.from_records(Style_fty.objects.all().values())
        detail = pd.merge(
            df_fty[['Similar_text', 'style_text', 'photo', ]].drop_duplicates(subset=["Similar_text"], keep='last'),
            detail,
            how='right', on=['Similar_text'])

        detail.columns = [''.join(col).strip().replace('sum', '').replace('订单数量', '') for col in
                          detail.columns.values]
        return detail

class Polist(models.Model):
    bulk_text = models.CharField(max_length=8, verbose_name='订单类型')
    series_text = models.CharField(max_length=60, verbose_name='系列')
    planfty_text = models.CharField(max_length=20, verbose_name='工廠')
    customer_text = models.CharField(max_length=8, verbose_name='客戶')
    sea_text = models.CharField(max_length=8, verbose_name='季別')
    style_text = models.CharField(max_length=30, verbose_name='STYLE')
    basestyle_text = models.CharField(max_length=20, blank=True, null=True, verbose_name='基本款', default='')
    buy_text = models.CharField(max_length=20, verbose_name='BUY')
    buy_date = models.DateField(blank=True, null=True, verbose_name='下單日')
    styletype_text = models.CharField(max_length=12, verbose_name='產品加工') #放加工,原來的產品類別
    prodtype_text = models.CharField(max_length=12, verbose_name='产品大类')  # 這個才是對應網頁的款式
    crdmon_text = models.CharField(max_length=8, verbose_name='CRD MON')
    poqty_int = models.IntegerField(default=0, verbose_name='订单数量')
    fob_dec = models.DecimalField(max_digits=7, decimal_places=2, default=0.00, verbose_name='FOB')
    amt_dec = models.DecimalField(max_digits=10, decimal_places=2, default=0.00, verbose_name='訂單金額')
    crd_date = models.DateField(verbose_name='客戶交期')
    mpo_text = models.CharField(max_length=20, blank=True, null=True, verbose_name='MPO')
    ftystyle_text = models.CharField(max_length=30, blank=True, verbose_name='工廠款號')
    material_date = models.DateField(blank=True, null=True, verbose_name='到料期')
    objects = PolistManager()

    def CRD7(self):
        return '%s' % (self.crd_date + datetime.timedelta(days=-7))

    CRD7.short_description = '交倉期'

    class Meta:
        verbose_name = u'3.2 POLIST'
        verbose_name_plural = verbose_name
        indexes = [
            models.Index(fields=['sea_text']),
            models.Index(fields=['style_text']),
            models.Index(fields=['sea_text', 'style_text']),
            models.Index(fields=['bulk_text']),
            models.Index(fields=['poqty_int'])
        ]

    def __str__(self):
        return (self.style_text)
