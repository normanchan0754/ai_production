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
from django.db.models.functions import Round, NullIf
# from dateutil.relativedelta import relativedeltashee
from decimal import Decimal
from django.shortcuts import render, redirect
from django.utils import timezone


class OverwriteStorage(FileSystemStorage):
    def get_available_name(self, name, max_length=None):
        # If the filename already exists, remove it as if it was a true file system
        if self.exists(name):
            os.remove(os.path.join(settings.MEDIA_ROOT, name))
        return name


def Convert(lst):
    res_dct = {lst[i]: lst[i + 1] for i in range(0, len(lst), 2)}
    return res_dct


def log(progress, msg, level="INFO"):
    # print() 改成
    # log(progress, ...)
    # print(ex) 改成
    # log(progress, str(ex), "ERROR")
    # raise

    if progress:
        progress.log(msg, level)
    else:
        print(msg)


def update_datebase26(
        catalog,
        mytable,
        para2,
        para3,
        para4,
        progress,
):
    progress.log(f"Import [{catalog}] Start")
    progress.log(f"[{catalog}] Data loaded")
    if catalog == "日结3":
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        data = daily3_format(df)
        progress.log(f"開始導入日结3：{len(data)}")

        min_date = data["prod_date"].min()
        max_date = data["prod_date"].max()
        ftylist = data["fty_text"].unique()

        with transaction.atomic():
            DialyFob.objects.filter(
                prod_date__range=(min_date, max_date),
                fty_text__in=ftylist,
            ).delete()
            progress.set_message("Saving...")
            bulk_create_from_dataframe(
                data,
                DialyFob,
                batch_size=3000,
            )
            progress.set_message("Finished")

        progress.log(f"Import [{catalog}] Finished")
    elif catalog == '訂單生产進度推算':
        # df = pd.DataFrame(query_sql('select  * from ' + mytable))
        # data = po_prog_calformat(df)
        # progress.log(f"訂單生产進度推算：{len(data)}")
        # PO_prog_cal.objects.all().delete()
        # bulk_create_from_dataframe(data, PO_prog_cal)
        progress.log(f"Import [{catalog}] 現在不用了")
    elif catalog == 'ERP款式厂区':
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        data = style_fty_erpformat(df)
        progress.log(f'ERP款式厂区:{len(data)}')
        seasonlist = data['season_text'].unique()
        for season in seasonlist:
            query = Style_fty_ERP.objects.filter(season_text=season)
            query.delete()
            bulk_create_from_dataframe(data[data['season_text'] == season], Style_fty_ERP)
        progress.log(f"Import [{catalog}] Finished")
    elif catalog == '訂單ERP':  # 選更新
        season_set = set()
        for chunk_no, fetched, total, df in query_sql_chunks(f"select * from {mytable}", chunksize=10000, progress=progress):
            progress.log(
                f"Analyzing SEASON (Chunk {chunk_no}) : "
                f"{fetched:,}/{total:,} "
                f"({fetched / total * 100:.1f}%)"
            )
            data = PO_erp_format(df)
            season_set.update(data["season_text"].dropna().unique())


        progress.log(f"Total: {len(season_set)} SEASON Found ")

        season_list = sorted(season_set)

        BATCH_SIZE = 200

        for i in range(0, len(season_list), BATCH_SIZE):
            batch = season_list[i:i + BATCH_SIZE]

            PO_erp.objects.filter(
                season_text__in=batch
            ).delete()

            progress.log(
                f"Delete SEASON {min(i + BATCH_SIZE, len(season_list))}/{len(season_list)}"
            )

        PO_erp.objects.filter(
            ftyarea_text__in=["TBA", "未指定"]
        ).delete()

        progress.log("開始新增")

        for chunk_no, fetched, total, df in query_sql_chunks(
                f"select * from {mytable}",
                chunksize=10000,
                progress=progress,
        ):
            data = PO_erp_format(df)

            bulk_create_from_dataframe(
                data,
                PO_erp,
                progress=progress,
                offset=fetched - len(df),
                grand_total=total,
            )

        progress.log(f"Import [{catalog}] Finished")

    elif catalog == "大段進度":
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        progress.log(f"[{catalog}] Data checking")
        data = PROC_prog_format(df)
        progress.log(f"{catalog}: {len(data)}")

        for i, (fty_text, factory_data) in enumerate(data.groupby("fty_text"), 1):
            min_date = factory_data["prod_date"].min()
            max_date = factory_data["prod_date"].max()

            progress.log(
                f"[{i}] {fty_text} Delete {min_date} ~ {max_date}"
            )

            PROC_prog.objects.filter(
                fty_text=fty_text,
                prod_date__gte=min_date,
                prod_date__lte=max_date,
            ).delete()

            bulk_create_from_dataframe(factory_data, PROC_prog)

        progress.log(f"Import [{catalog}] Finished")
    elif catalog == '排程日目標':
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        progress.log(f"[{catalog}] Data checking")
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        data = Plan_erp_format(df)
        progress.log(f'{catalog}：{len(data)}')
        unique_pairs = data[['ftytext_text', 'planmon_text']].drop_duplicates().values
        filter_condition = Q()
        for fty, mon in unique_pairs:
            filter_condition |= Q(ftytext_text=fty, planmon_text=mon)
        # 3. 執行一次性刪除
        if filter_condition:
            Plan_erp.objects.filter(filter_condition).delete()
        bulk_create_from_dataframe(data, Plan_erp)
        progress.log(f"Import [{catalog}] Finished")
    elif catalog == '領料單':  # 派工進度跟蹤表？
        df = pd.DataFrame(query_sql('select  * from ' + mytable))
        progress.log(f"[{catalog}] Data checking")
        data = work_order_format(df)
        progress.log(f'{catalog}：{len(data)}')
        work_order_nos = data['work_order_no'].unique().tolist()
        work_order.objects.filter(work_order_no__in=work_order_nos).delete()
        bulk_create_from_dataframe(data, work_order)
        progress.log(f"Import [{catalog}] Finished")


def update_datebase(request, catalog, mytable, para2, para3, para4, progress=None):
    df = pd.DataFrame(query_sql('select  * from ' + mytable))
    if catalog == '日结3':
        data = daily3_format(df)
        print(f'開始導入日结3：{len(data)}')
        datelist = data['prod_date'].unique()
        ftylist = data['fty_text'].unique()
        del_query = Q()
        for i in range(0, len(datelist)):
            del_query |= Q(prod_date=datelist[i], fty_text__in=ftylist)

        with transaction.atomic():
            if del_query:
                DialyFob.objects.filter(del_query).delete()
            records = data.to_dict('records')
            objs = [DialyFob(**vals) for vals in records]
            DialyFob.objects.bulk_create(objs, batch_size=1000)

    elif catalog == 'MPO訂單進度':
        data = po_prog_format(df)
        print(f'MPO訂單進度：{len(data)}')
        query = PO_prog.objects.all()
        query.delete()
        print('MPO訂單進度', data['crd1_date'])
        # 分批上傳，第1000條
        seasonlist = data['sea_text'].unique()
        for season in seasonlist:
            print(season)
            bulk_create_from_dataframe(data[data['sea_text'] == season], PO_prog)
            # data = clean_dataframe_for_model(data, PO_prog)
            # PO_prog.objects.bulk_create(
            #     PO_prog(**vals) for vals in data[data['sea_text'] == season].to_dict('records')
            # )

            print(PO_prog.objects.all().count())
    elif catalog == '訂單生产進度推算':
        # data = po_prog_calformat(df)
        # print(f'訂單生产進度推算：{len(data)}')
        # query = PO_prog_cal.objects.all()
        # query.delete()
        # print(len(data))
        # # 分批上傳，第1000條
        # seasonlist = data['sea_text'].unique()
        # for season in seasonlist:
        #     print(season)
        #     bulk_create_from_dataframe(data[data['sea_text'] == season], PO_prog_cal)
        #     # data = clean_dataframe_for_model(data, PO_prog_cal)
        #     # PO_prog_cal.objects.bulk_create(
        #     #     PO_prog_cal(**vals) for vals in data[(data['sea_text'] == season)].to_dict('records')
        #     # )
            print('不使用了')


    # elif catalog == 'podelay':
    #     data = po_delayformat(df)
    #     query = PO_DELAY.objects.all()
    #     query.delete()
    #     print(len(data))
    #     # 分批上傳，第1000條
    #
    #     PO_DELAY.objects.bulk_create(
    #         PO_DELAY(**vals) for vals in data.to_dict('records')
    #     )
    #     print(PO_DELAY.objects.all().count())

    elif catalog == 'ERP款式厂区':
        data = style_fty_erpformat(df)
        print(f'ERP款式厂区:{len(data)}')

        seasonlist = data['season_text'].unique()

        for season in seasonlist:
            query = Style_fty_ERP.objects.filter(season_text=season)
            query.delete()
            bulk_create_from_dataframe(data[data['season_text'] == season], Style_fty_ERP)
            # Style_fty_ERP.objects.bulk_create(
            #     Style_fty_ERP(**vals) for vals in data[data['season_text'] == season].to_dict('records')
            # )
            # print(Style_fty_ERP.objects.all().count())

    elif catalog == '配套表':
        data = Material_set_format(df)
        print(f'配套表：{len(data)}')
        query = Material_set.objects.all()
        query.delete()
        # 分批上傳，第1000條
        seasonlist = data['buy_text'].unique()

        for season in seasonlist:
            bulk_create_from_dataframe(data[data['????'] == season], Material_set)
            # data = clean_dataframe_for_model(data, Material_set)
            # Material_set.objects.bulk_create(
            #     Material_set(**vals) for vals in data[data['buy_text'] == season].to_dict('records')
            # )
            print(Material_set.objects.all().count())
    elif catalog == '配套表明細':
        data = Material_detail_format(df)
        print(f'配套表明細：{len(data)}')
        # query = Material_detail.objects.all()
        # query.delete()
        # # 分批上傳，第1000條
        # seasonlist = data['buy_text'].unique()
        #
        # for season in seasonlist:
        #     Material_detail.objects.bulk_create(
        #         Material_detail(**vals) for vals in data[data['buy_text'] == season].to_dict('records')
        #     )
        #     print(Material_detail.objects.all().count())
    elif catalog == '訂單ERP':  # 選更新
        data = PO_erp_format(df)
        print(f'訂單ERP：{len(data)}')
        data['style_text'] = data['style_text'].fillna('')
        data = data[data['style_text'] != ''].copy()

        # 排序
        # sort_cols = ['ftyarea_text', 'customer_text', 'season_text', 'buy_text']

        sort_cols = ['season_text', 'buy_text']
        data.sort_values(by=sort_cols, inplace=True)

        # 2. 批量準備刪除條件 (Q 物件)
        # 獲取唯一的組合，用於批量刪除
        # 改为按工厂删除即可
        buylist_pairs = data[sort_cols].drop_duplicates().values
        # del_query = Q()
        # for fty, sea, buy in buylist_pairs:
        #     print(f'{fty}_{sea}_{buy}')
        #     del_query |= Q(ftyarea_text=fty, season_text=sea, buy_text=buy)

        # 3. 執行資料庫事務 (一次性操作)，还是要分批比较安全
        # 如果某个BUY 有季度，然后又没有了，会删除不到
        # A. 批量刪除特定條件
        print('開始刪除')
        total = len(buylist_pairs)
        # 显示admin progress
        # with Progress(
        #     task="DELETE OLD RECORDS PO",
        #     module="Import",
        #     user=request.user,
        #     total=len(buylist_pairs),
        #     message="Starting..."
        # ) as progress:

        # for i, (sea, buy) in enumerate(buylist_pairs, 1):
        for i, (sea, buy) in enumerate(buylist_pairs, 1):
            cnt, _ = PO_erp.objects.filter(
                # ftyarea_text=fty,
                season_text=sea,
                buy_text=buy,
            ).delete()

            # progress.advance(
            #     step=1,
            #     message=f"Deleted {i} / {len(buylist_pairs)}"
            # )

        PO_erp.objects.filter(ftyarea_text__in=['TBA', '未指定']).delete()

        bulk_create_from_dataframe(data, PO_erp)

        # # C. 全量一次性寫入 (最關鍵優化)
        # # 不再在循環裡篩選，直接將整理好的整個 dataframe 轉為對象
        # records = data.to_dict('records')
        # objs = [PO_erp(**vals) for vals in records]
        #
        # # 使用 batch_size 防止 SQL 語句過長
        #
        # PO_erp.objects.bulk_create(objs, batch_size=1000)

        # print(f'成功處理並導入 {len(objs)} 筆記錄')

    elif catalog == '一款多厂':
        # data = PO_erp_format(df)
        # print('format ok')
        # buylist = data.drop_duplicates(subset=['buy_text', 'style_text'], keep='last')
        # for id, row in buylist.iterrows():
        #     print(row['buy_text'], row['style_text'])
        #     query = PO_erp.objects.filter(style_text=row['style_text'], buy_text=row['buy_text'])
        #     query.delete()
        #     PO_erp.objects.bulk_create(
        #         PO_erp(**vals) for vals in
        #         data[(data['style_text'] == row['style_text']) & (data['buy_text'] == row['buy_text'])].to_dict(
        #             'records')
        #     )
        print(PO_erp.objects.all().count())
    elif catalog == '大段進度':
        data = PROC_prog_format(df)
        print(f'大段進度：{len(data)}')
        datelist = data.drop_duplicates(subset=['prod_date', 'fty_text'], keep='last')
        for id, row in datelist.iterrows():
            print(row['fty_text'], row['prod_date'])
            query = PROC_prog.objects.filter(prod_date=row['prod_date'], fty_text=row['fty_text'])
            query.delete()
            bulk_create_from_dataframe(
                data[(data['prod_date'] == row['prod_date']) & (data['fty_text'] == row['fty_text'])], PROC_prog)
            # data = clean_dataframe_for_model(data, PROC_prog)
            # PROC_prog.objects.bulk_create(
            #     PROC_prog(**vals) for vals in
            #     data[(data['prod_date'] == row['prod_date']) & (data['fty_text'] == row['fty_text'])].to_dict(
            #         'records')
            # )
            # print(PROC_prog.objects.all().count())
    elif catalog == 'PREBUILD':
        data = PO_erp_format(df)
        print(f'PREBUILD：{len(data)}')
        # buylist = data[['cpo_text', 'col_text']]
        # # buylist.sort_values(['cpo_text','col_text'], inplace=True)
        # buylist = buylist.drop_duplicates(subset=['cpo_text', 'col_text'], keep='last')
        # buylist.reset_index(drop=False, inplace=True)
        # t = len(buylist) - 1
        # # for id, row in buylist.iterrows():
        # #     print(id,'/',t,row['cpo_text'], row['col_text'])
        # #     query = PO_erp.objects.filter(cpo_text=row['cpo_text'], col_text=row['col_text'])
        # #     query.delete()
        # for id, row in buylist.iterrows():
        #     query = PO_erp.objects.filter(cpo_text=row['cpo_text'], col_text=row['col_text'])
        #     print(id, '/', t, row['cpo_text'], row['col_text'])  # ,len(query),' RECORD FOUND')
        #     query.delete()
        #     # PO_erp.objects.bulk_create(
        #     #     PO_erp(**vals) for vals in
        #     #     data[(data['cpo_text'] == row['cpo_text']) & (data['col_text'] == row['col_text'])].to_dict('records')
        #     # )
        # bulk_create_from_dataframe(data, PO_erp)
        # # data = clean_dataframe_for_model(data, PO_erp)
        # # PO_erp.objects.bulk_create(
        # #     PO_erp(**vals) for vals in data.to_dict('records')
        # # )

    elif catalog == '排程日目標':
        data = Plan_erp_format(df)
        print(f'排程日目標：{len(data)}')
        # datelist = data.groupby(['plandate_date', 'group_text']).size()
        # datelist = data.groupby(['ftytext_text', 'planmon_text']).size()
        # for row, i in datelist.items():
        #     query = Plan_erp.objects.filter(ftytext_text=row[0], planmon_text=row[1])
        #     # query = Plan_erp.objects.all()
        #     query.delete()

        # 2. 構建動態 Q 查詢條件
        # 這裡使用 OR 邏輯拼接所有的組合
        # 1. 取得所有需要刪除的組合 (不需要 .size()，用 .groups 抓 keys 即可)
        # 假設 data 是 pandas DataFrame
        unique_pairs = data[['ftytext_text', 'planmon_text']].drop_duplicates().values
        filter_condition = Q()
        for fty, mon in unique_pairs:
            filter_condition |= Q(ftytext_text=fty, planmon_text=mon)
        # 3. 執行一次性刪除
        if filter_condition:
            Plan_erp.objects.filter(filter_condition).delete()
        bulk_create_from_dataframe(data, Plan_erp)

    elif catalog == '領料單':  # 派工進度跟蹤表？
        data = work_order_format(df)
        print(f'領料單：{len(data)}')

        work_order_nos = data['work_order_no'].unique().tolist()
        work_order.objects.filter(work_order_no__in=work_order_nos).delete()
        bulk_create_from_dataframe(data, work_order)
        # new_objs = [work_order(**item) for item in data.to_dict('records')]
        # work_order.objects.bulk_create(new_objs, batch_size=500)
    elif catalog == 'POLIST':
        data = Polist_format(df, "")  # 預處理,已經將工廠改為本廠分配， 將款式類型用網站維護的資料
        print(f'POLIST：{len(data)}')
        # 排除參數2的BUY,UNP
        data = data[data['buy_text'] != para2]

        data['buy_date'] = pd.to_datetime(data['buy_date'], errors='coerce')
        data['mpo_text'] = (
                data['style_text'].fillna('') +'_'+ data['buy_date'].dt.strftime('%Y%m%d').fillna(''))

        # 判斷是否存在filediff
        customlist = data.drop_duplicates(subset=['customer_text', ], keep='last')
        for id, row in customlist.iterrows():
            print(row['customer_text'], )
            query = Polist.objects.filter(~Q(crd_date__year='2099'), ~Q(bulk_text='實際單'),
                                          Q(customer_text=row['customer_text']))
            query.delete()



        bulk_create_from_dataframe(data[(data['style_text'] != '')], Polist)
        Style_FOBIE.objects.filter(style_text__in=Subquery(Polist.objects.all().values('style_text')),
                                   season_text__in=Subquery(Polist.objects.all().values('sea_text')), ).update(
            fob_float=Subquery(
                Polist.objects.filter(style_text=OuterRef('style_text'), sea_text=OuterRef('season_text')).values(
                    'style_text', 'sea_text').annotate(FOB=Sum("amt_dec") / NullIf(Sum("poqty_int"), 0)).values('FOB')))
    elif catalog == '應付評價':
        data = Notes_payable_format(df)
        # datelist = data['delivery_date'].unique()
        #
        # for i in range(0, len(datelist)):
        #     query = Notes_payable.objects.filter(delivery_date=pd.to_datetime(datelist[i]))
        #     query.delete()
        #
        # # for vals in data.to_dict('records'):
        # #     Notes_payable.objects.bulk_create(Notes_payable(**vals))
        # data[['delivery_date']] = data[['delivery_date']].astype(object).where(data[['delivery_date']].notnull(),
        #                                                                        None)
        # bulk_create_from_dataframe(data, Notes_payable)
        # data = clean_dataframe_for_model(data, Notes_payable)
        # Notes_payable.objects.bulk_create(
        #     Notes_payable(**vals) for vals in data.to_dict('records')
        # )
    return


class BaseFileManager(models.Manager):
    # def update_datebase(catalog,mytable):
    def update_datebase(self):
        print(self, 'aaaaaaaaaaaaaaaaaaaaaaaaaaa')


class BaseFile(models.Model):
    choice_list = (
        ('日结3', '(ERP 日结3): 按日刪除更新'),
        ('訂單ERP', '(ERP 訂單細碼表): 按BUY更新'),
        ('MPO訂單進度', '(ERP MPO訂單進度): 全部更新'),
        ('排程日目標', '(ERP 排程日目標): 按組按日更新'),
        ('POLIST', '(POLIST): 全部更新'),
        ('配套表', '(ERP 配套表): 全部更新'),
        ('訂單生产進度推算', '(ERP 訂單生产進度推算): 全部更新'),
        ('配套表明細', '(ERP 配套表明細): 全部更新'),
        ('一款多厂', '(一款多厂): 按BUY,款删除'),
        ('PREBUILD', '(PREBUILD): 按CPO款删除'),
        ('大段進度', '(大段進度): 按日期删除'),
        ('ERP款式厂区', '(ERP款式厂区): 按季度删除'),
        ('領料單', '(領料單):按领料单更新'),
        # ('采購綜合查詢', '(ERP 采購綜合查詢): 全部更新'),
        # ('應付評價', '(ERP 應付評價): 全部更新'),
    )
    myname = models.CharField(u'类别', choices=choice_list, max_length=10, blank=True, help_text='类别',
                              unique=False)
    mydesc = models.CharField(u'文件描述', max_length=100, blank=True, help_text='文件描述',
                              unique=False)
    myappend = models.BooleanField(default=False, verbose_name='ERP')
    # myfile = models.FileField(verbose_name='文件名', blank=True, storage=OverwriteStorage(),
    #                           null=True)  # upload_to 可直接寫路徑
    myfile = models.FileField(verbose_name='文件名', blank=True, upload_to='files',
                              null=True)
    para1 = models.CharField(u'参数1', max_length=30, blank=True, help_text='参数1',
                             unique=False)
    para2 = models.CharField(u'参数2', max_length=30, blank=True, help_text='参数2',
                             unique=False)

    para3 = models.CharField(u'参数3', max_length=30, blank=True, help_text='参数3',
                             unique=False)
    para4 = models.CharField(u'参数4', max_length=30, blank=True, help_text='参数4',
                             unique=False)
    desc_text = models.TextField(blank=True, help_text='', verbose_name='使用說明')

    def save(self, *args, **kwargs):
        # 1. 檢查是否有文件，如果沒有，直接跳出（不執行後續邏輯）
        if not self.myfile:
            super(BaseFile, self).save(*args, **kwargs)
            return
        # 先存后处理
        super(BaseFile, self).save(*args, **kwargs)
        upfilename = os.path.join(settings.MEDIA_ROOT, self.myfile.name)

        if self.myname == '日结3':
            df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, skipfooter=1,
                               converters={'STYLE': str})
            # df = pd.DataFrame.from_records(query_sql('select top 5 * from W105A'))
            # df = pd.DataFrame(query_sql('select top  * from '+self.para1))
            # print(df)
            data = daily3_format(df)
            # data = daily3_format(upfilename)
            datelist = data['prod_date'].unique()
            grouplist = data['group_text'].unique()
            for i in range(0, len(datelist)):
                query = DialyFob.objects.filter(prod_date=datelist[i], group_text__in=grouplist)
                query.delete()
            # 两份月结要合并
            print(len(data))
            # query = DialyFob.objects.all()
            # query.delete()
            # data['CSTNAME'] = data['mpo_text'].apply(
            #     lambda s: 'NIK' if s != 0 and (s[:4] == 'MNIK' or s[:4] == 'MFAN') else s[1:4])
            bulk_create_from_dataframe(data, DialyFob)
            # data = clean_dataframe_for_model(data, DialyFob)
            # DialyFob.objects.bulk_create(
            #     DialyFob(**vals) for vals in data.to_dict('records')
            # )

            # dataset = Dataset(headers=list(data))
            # dataset.extend(data.to_records(index=False))
            # data_resource = resources.modelresource_factory(model=DialyFob)()
            # result = data_resource.import_data(dataset, dry_run=True)
            # 在這裏DOUBLE了
            print(DialyFob.objects.all().count())
        elif self.myname == 'MPO訂單進度':
            dtypes = {'STYLE': str, '色組': str}
            # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
            #                    keep_default_na=False)
            # data = po_prog_format(df)
            # # data = po_prog_format(upfilename)
            # query = PO_prog.objects.all()
            # query.delete()
            # print(len(data))
            # # 分批上傳，第1000條
            # seasonlist = data['sea_text'].unique()
            # for season in seasonlist:
            #     print(season)
            #     bulk_create_from_dataframe(data[data['sea_text'] == season], PO_prog)
            #     # data = clean_dataframe_for_model(data, PO_prog)
            #     # PO_prog.objects.bulk_create(
            #     #     PO_prog(**vals) for vals in data[data['sea_text'] == season].to_dict('records')
            #     # )
            #     # dataset = Dataset(headers=list(data[data['sea_text']==season]))
            #     # dataset.extend(data[data['sea_text']==season].to_records(index=False))
            #     # data_resource = resources.modelresource_factory(model=PO_prog)()
            #     # result = data_resource.import_data(dataset, dry_run=True)
            #     print(PO_prog.objects.all().count())
        elif self.myname == '訂單生产進度推算':
            # dtypes = {'STYLE': str, '色組': str}
            # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
            #                    converters={'PO ITEM': str})
            # data = po_prog_calformat(df)
            # query = PO_prog_cal.objects.all()
            # query.delete()
            # print(len(data))
            # # 分批上傳，第1000條
            # seasonlist = data['sea_text'].unique()
            # for season in seasonlist:
            #     print(season)
            #     bulk_create_from_dataframe(data[data['sea_text'] == season], PO_prog_cal)
            #     # data = clean_dataframe_for_model(data, PO_prog_cal)
            #     # PO_prog_cal.objects.bulk_create(
            #     #     PO_prog_cal(**vals) for vals in data[data['sea_text'] == season].to_dict('records')
            #     # )
            print('不使用了')


        # elif self.myname == 'podelay':
        #     data = po_delayformat(upfilename)
        #     query = PO_DELAY.objects.all()
        #     query.delete()
        #     print(len(data))
        #     # 分批上傳，第1000條
        #
        #     PO_DELAY.objects.bulk_create(
        #         PO_DELAY(**vals) for vals in data.to_dict('records')
        #     )
        #     print(PO_DELAY.objects.all().count())

        elif self.myname == '配套表':
            print('配套表')
            # dtypes = {'STYLE': str, '色組': str, }
            # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1)
            # data = Material_set_format(df)
            # # data = Material_set_format(upfilename)
            # # 分批上傳，第1000條
            # buylist = data['buy_text'].unique()
            #
            # for buy in buylist:
            #     query = Material_set.objects.filter(buy_text=buy)
            #     query.delete()
            #     Material_set.objects.bulk_create(
            #         Material_set(**vals) for vals in data[data['buy_text'] == buy].to_dict('records')
            #     )
            #     print(Material_set.objects.all().count())

        elif self.myname == '配套表明細':
            dtypes = {'STYLE': str, '色組': str, }
            df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=0)
            data = Material_detail_format(df)
            # data = Material_detail_format(upfilename)

            query = Material_detail.objects.all()
            query.delete()
            # 分批上傳，第1000條
            seasonlist = data['buy_text'].unique()

            for season in seasonlist:
                Material_detail.objects.bulk_create(
                    Material_detail(**vals) for vals in data[data['buy_text'] == season].to_dict('records')
                )
                print(Material_detail.objects.all().count())
        # 2026.3.24 取消用EXCEL 導入
        # elif self.myname == '訂單ERP':  # 選更新
        #     dtypes = {'STYLE': str, 'PO ITEM': str, '色組': str}
        #     df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes,
        #                        skipfooter=1, )  # keep_default_na=False
        #     print('read excel ok')
        #     data = PO_erp_format(df)
        #     print('format ok')
        #     # data = PO_erp_format(upfilename)
        #     data.sort_values(by=['customer_text', 'season_text', 'buy_text', ], inplace=True)
        #
        #     print('format ok')
        #     # 不再刪除
        #     # if not self.myappend:
        #     #     query = PO_erp.objects.all()
        #     #     query.delete()
        #     #     print('all delete ok')
        #
        #     # buylist = data['buy_text','season_text'].unique()
        #     buylist = data.drop_duplicates(subset=['customer_text', 'buy_text', 'season_text'], keep='last')
        #     # print(buylist,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
        #     for id, row in buylist.iterrows():
        #         # for sea in buylist:
        #         #     for buy in buylist:
        #         print(row['customer_text'], row['buy_text'], row['season_text'], 'aaaaaaaaaaaaaaaa')
        #         # 改成按季節更新
        #         # query = PO_erp.objects.filter(buy_text=buy)
        #         # 取調控廠區的前三位，即為時控廠區
        #         query = PO_erp.objects.filter(customer_text=row['customer_text'], season_text=row['season_text'],
        #                                       buy_text=row['buy_text'])
        #         query.delete()
        #
        #         PO_erp.objects.bulk_create(
        #             PO_erp(**vals) for vals in
        #             data[(data['customer_text'] == row['customer_text']) & (
        #                     data['season_text'] == row['season_text']) & (
        #                          data['buy_text'] == row['buy_text'])].to_dict(
        #                 'records')
        #         )
        #
        #         # PO_erp.objects.bulk_create(
        #         #     PO_erp(**vals) for vals in
        #         #     data[(data['season_text'] == row['season_text']) & (data['buy_text'] == row['buy_text']) & ~data[
        #         #         "buy_text"].str.startswith('YP', na=False) & ~data["mpo_text"].str.endswith('Q', na=False) & ~
        #         #          data["mpo_text"].str.endswith('T', na=False) ].to_dict(
        #         #         'records')
        #         # )
        #         # PO_erp.objects.bulk_create(
        #         #     PO_erp(**vals) for vals in data[data['buy_text'] == buy].to_dict('records')
        #         # )
        #         # dataset = Dataset(headers=list(data[data['buy_text']==buy]))
        #         # dataset.extend(data[data['buy_text']==buy].to_records(index=False))
        #         # data_resource = resources.modelresource_factory(model=PO_erp)()
        #         # result = data_resource.import_data(dataset, dry_run=True)
        #         print(PO_erp.objects.all().count())
        elif self.myname == '一款多厂':
            dtypes = {'STYLE': str, 'PO ITEM': str, '色組': str}
            # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes,
            #                    skipfooter=1, )  # keep_default_na=False
            # data = PO_erp_format(df)
            # # data = PO_erp_format(upfilename)
            # print('format ok')
            # buylist = data.drop_duplicates(subset=['buy_text', 'style_text'], keep='last')
            # for id, row in buylist.iterrows():
            #     print(row['buy_text'], row['style_text'])
            #     query = PO_erp.objects.filter(style_text=row['style_text'], buy_text=row['buy_text'])
            #     query.delete()
            #     bulk_create_from_dataframe(data[(data['style_text'] == row['style_text']) & (data['buy_text'] == row['buy_text'])], PO_erp)
            #     # data = clean_dataframe_for_model(data, PO_erp)
            #     # PO_erp.objects.bulk_create(
            #     #     PO_erp(**vals) for vals in
            #     #     data[(data['style_text'] == row['style_text']) & (data['buy_text'] == row['buy_text'])].to_dict(
            #     #         'records')
            #     # )
            #     print(PO_erp.objects.all().count())
        elif self.myname == '大段進度':
            dtypes = {'MPO': str, '色組': str}
            df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
                               keep_default_na=False)
            data = PROC_prog_format(df)
            # data = PROC_prog_format(upfilename)
            print('format ok')
            datelist = data.drop_duplicates(subset=['prod_date', 'fty_text'], keep='last')
            for id, row in datelist.iterrows():
                print(row['fty_text'], row['prod_date'])
                query = PROC_prog.objects.filter(prod_date=row['prod_date'], fty_text=row['fty_text'])
                query.delete()
                bulk_create_from_dataframe(
                    data[(data['prod_date'] == row['prod_date']) & (data['fty_text'] == row['fty_text'])], PROC_prog)
                # data = clean_dataframe_for_model(data, PROC_prog)
                # PROC_prog.objects.bulk_create(
                #     PROC_prog(**vals) for vals in
                #     data[(data['prod_date'] == row['prod_date']) & (data['fty_text'] == row['fty_text'])].to_dict(
                #         'records')
                # )
                # print(PROC_prog.objects.all().count())
        elif self.myname == 'PREBUILD':
            dtypes = {'STYLE': str, 'PO ITEM': str, '色組': str}
            # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes,
            #                    skipfooter=1, )  # keep_default_na=False
            # data = PO_erp_format(df)
            # # data = PO_erp_format(upfilename)
            # print('format ok')
            # buylist = data[['cpo_text', 'col_text']]
            # # buylist.sort_values(['cpo_text','col_text'], inplace=True)
            # buylist = buylist.drop_duplicates(subset=['cpo_text', 'col_text'], keep='last')
            # buylist.reset_index(drop=False, inplace=True)
            # t = len(buylist) - 1
            # # for id, row in buylist.iterrows():
            # #     print(id,'/',t,row['cpo_text'], row['col_text'])
            # #     query = PO_erp.objects.filter(cpo_text=row['cpo_text'], col_text=row['col_text'])
            # #     query.delete()
            # for id, row in buylist.iterrows():
            #     query = PO_erp.objects.filter(cpo_text=row['cpo_text'], col_text=row['col_text'])
            #     print(id, '/', t, row['cpo_text'], row['col_text'])  # ,len(query),' RECORD FOUND')
            #     query.delete()
            #     # PO_erp.objects.bulk_create(
            #     #     PO_erp(**vals) for vals in
            #     #     data[(data['cpo_text'] == row['cpo_text']) & (data['col_text'] == row['col_text'])].to_dict('records')
            #     # )
            # bulk_create_from_dataframe(data, PO_erp)
            # # data = clean_dataframe_for_model(data, PO_erp)
            # # PO_erp.objects.bulk_create(
            # #     PO_erp(**vals) for vals in data.to_dict('records')
            # # )

        elif self.myname == '排程日目標':
            dtypes = {'STYLE': str, 'PO ITEM': str, '色組': str}
            df = pd.read_excel(upfilename, sheet_name=0, header=0, dtype=dtypes, index_col=None,
                               skipfooter=1, )  # keep_default_na=False
            data = Plan_erp_format(df)
            # print(data[data['group_text'] == 'A06'])
            # data = Plan_erp_format(upfilename)
            print(len(data))
            print(data, '.............................................')
            # datelist = data.groupby(['plandate_date', 'group_text']).size()
            datelist = data.groupby(['ftytext_text', 'planmon_text']).size()
            for row, i in datelist.items():
                query = Plan_erp.objects.filter(ftytext_text=row[0], planmon_text=row[1])
                print('aaaaaa', row[0])
                # query = Plan_erp.objects.all()
                query.delete()
            bulk_create_from_dataframe(data, Plan_erp)

            print(Plan_erp.objects.all().count())
        elif self.myname == '領料單':
            dtypes = {'STYLE': str, 'BUY': str, '色組': str}
            df = pd.read_excel(upfilename, sheet_name=0, header=0, dtype=dtypes, index_col=None,
                               skipfooter=1, )  # keep_default_na=False
            data = work_order_format(df)
            # print(len(data))
            wdlist = data.groupby(['work_order_no']).size()
            for row, i in wdlist.items():
                query = work_order.objects.filter(work_order_no=row[0])
                query.delete()
            bulk_create_from_dataframe(data, work_order)
            # data = clean_dataframe_for_model(data, work_order)
            # work_order.objects.bulk_create(
            #     work_order(**vals) for vals in data.to_dict('records')
            # )
            print(work_order.objects.all().count())
        elif self.myname == 'POLIST':
            # filediff = upfilename.split('.').pop(0) + 'DIFF_{:%Y%m%d%H%M%S}'.format(datetime.datetime.now()) + '.xlsx'
            # if not self.myappend:  # 全部清除
            #     #何留 原厂区
            #     print("保留原厂区")
            df = pd.read_excel(upfilename, sheet_name=0, header=0, skipfooter=1, index_col=None,
                               converters={'BUY': str, '調控分廠': str})  # keep_default_na=False
            print('read excel ok')
            # data= Polist_format(upfilename,filediff)  # 預處理,已經將工廠改為本廠分配， 將款式類型用網站維護的資料
            # filediff = os.path.join(settings.MEDIA_ROOT, 'logfile',
            #                         'DIFF_{:%Y%m%d%H%M%S}'.format(datetime.datetime.now()) + '.xlsx')

            data = Polist_format(df, "")  # 預處理,已經將工廠改為本廠分配， 將款式類型用網站維護的資料
            data = data[data['buy_text'] != self.para2]
            data['buy_date'] = pd.to_datetime(data['buy_date'], errors='coerce')
            data['mpo_text'] = (data['style_text'].fillna('') + '_' + data['buy_date'].dt.strftime(
                '%Y%m%d').fillna(''))

            print('format excel ok....')
            # 判斷是否存在filediff
            customlist = data.drop_duplicates(subset=['customer_text', ], keep='last')
            for id, row in customlist.iterrows():
                print(row['customer_text'], )
                # 改成按季節更新
                # query = PO_erp.objects.filter(buy_text=buy)
                query = Polist.objects.filter(~Q(crd_date__year='2099'), ~Q(bulk_text='實際單'),
                                              Q(customer_text=row['customer_text']))
                query.delete()

            bulk_create_from_dataframe(data, Polist)
            # data = clean_dataframe_for_model(data, Polist)
            # Polist.objects.bulk_create(
            #     Polist(**vals) for vals in data.to_dict('records')
            # )
            print('bulk_create ok')
            # UPDATE FOB IE
            Style_FOBIE.objects.filter(style_text__in=Subquery(Polist.objects.all().values('style_text')),
                                       season_text__in=Subquery(Polist.objects.all().values('sea_text')), ).update(
                fob_float=Subquery(
                    Polist.objects.filter(style_text=OuterRef('style_text'), sea_text=OuterRef('season_text')).values(
                        'style_text', 'sea_text').annotate(FOB=Sum("amt_dec") / NullIf(Sum("poqty_int"), 0)).values('FOB')))

            # 存取不一樣的結果
            # if os.path.exists(filediff):
            #     LOG_File.objects.create(catalog_text='1',
            #                             memo_text='DIFF_{:%Y%m%d%H%M%S}'.format(datetime.datetime.now()),
            #                             F_file=filediff)
            #     print('logfile ok')

            #     File_download(filediff,'fac_diff.xlsx')
            #     redirect('pkiapp:dailypic')
            # except:
            #     print("File is not found.")
            # Style_FOBIE.objects.update_or_create(
            #     defaults=Polist.objects.values(
            #             'style_text', 'sea_text').annotate(FOB=Sum("amt_dec") / Sum("poqty_int")).values('style_text', 'sea_text','FOB'), style_text__in=Subquery(Polist.objects.all().values('style_text')),season_text__in=Subquery(Polist.objects.all().values('sea_text')))

        elif self.myname == '應付評價':
            df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, skipfooter=1,
                               converters={'STYLE': str})
            data = Notes_payable_format(df)
            # data = Notes_payable_format(upfilename)
            datelist = data['delivery_date'].unique()

            for i in range(0, len(datelist)):
                query = Notes_payable.objects.filter(delivery_date=pd.to_datetime(datelist[i]))
                query.delete()

            # for vals in data.to_dict('records'):
            #     Notes_payable.objects.bulk_create(Notes_payable(**vals))
            data[['delivery_date']] = data[['delivery_date']].astype(object).where(data[['delivery_date']].notnull(),
                                                                                   None)
            bulk_create_from_dataframe(data, Notes_payable)
            # data = clean_dataframe_for_model(data, Notes_payable)
            # Notes_payable.objects.bulk_create(
            #     Notes_payable(**vals) for vals in data.to_dict('records')
            # )
        super(BaseFile, self).save(*args, **kwargs)

    class Meta:

        ordering = ["myname", "mydesc"]
        verbose_name = u'0.1 基础文件'
        verbose_name_plural = verbose_name

    objects = BaseFileManager()

    def __str__(self):
        return '(%s) %s' % (self.myname, self.mydesc)


# 將SAVE 事件中的改為從erp,將DF先做發（READEXCE OR SQL), 再進入這裏

def myview(request):
    conn = MySQLdb.connect("connection info here")
    try:
        cursor = conn.cursor()
        cursor.execute("select * from mytable")
        rows = cursor.fetchall()
    finally:
        conn.close()


class BUTTONACTION(models.Model):  # 用於後臺更新數據
    choice_list = (
        ('配套期', '(ERP 訂單細碼表): 按BUY 刪除後新增'),
        ('FOB單價', '(FOB&IE): 按季度更新'),
        ('POLIST', '(POLIST 實際單):增加到POLIST'),
        ('款式', '(POLIST 新增款式):按季度更新'),
        ('DELAY', '(DELAY):按季度更新')
    )
    buttonname = models.CharField(u'事件', choices=choice_list, max_length=10, blank=True, help_text='事件',
                                  unique=False)
    param1 = models.CharField(u'參數1', max_length=50, blank=True, help_text='參數1',
                              unique=False)
    param2 = models.CharField(u'說明', max_length=20, blank=True, help_text='說明',
                              unique=False)

    def save(self, *args, **kwargs):
        # 先存后处理
        if self.buttonname == '配套期':
            query = Material_lt.objects.filter(buy_text=self.param1)
            query.delete()
            data = PO_erp.objects.filter(buy_text=self.param1).values('customer_text', 'season_text', 'style_text',
                                                                      'buy_text', 'mpo_text', 'mpo_text').annotate(
                buy_date=Max("buy_date"), poqty_int=Sum("poqty_int"))

            Material_lt.objects.bulk_create(
                Material_lt(**vals) for vals in data)
            Material_lt.objects.filter(buy_text=self.param1).update(Lt_int=90)

        elif self.buttonname == '款式':
            # ============================================================
            # 1. 取得 Polist
            # ============================================================
            data = pd.DataFrame.from_records(
                Polist.objects
                .filter(poqty_int__gt=0)
                .values(
                    'customer_text',
                    'sea_text',
                    'style_text',
                    'basestyle_text',
                )
                .distinct()
            )

            if data.empty:
                return data

            # ============================================================
            # 2. 清理基本資料
            # ============================================================
            data['sea_text'] = data['sea_text'].fillna('').astype(str).str.strip()
            data['style_text'] = data['style_text'].fillna('').astype(str).str.strip()
            data['customer_text'] = data['customer_text'].fillna('').astype(str).str.strip()
            data['basestyle_text'] = data['basestyle_text'].fillna('').astype(str).str.strip()

            # 沒有 Season 的資料不要繼續
            data = data[data['sea_text'] != ''].copy()

            if data.empty:
                return data

            # ============================================================
            # 3. 取得 Season
            #
            # Style_fty.season_text 是 FK，
            # 所以先確認 Season 是否真的存在
            # ============================================================
            sealist = data['sea_text'].drop_duplicates().tolist()

            season_list = list(
                Season.objects
                .filter(name__in=sealist)
                .values_list('name', flat=True)
            )

            season_set = set(season_list)

            # ============================================================
            # 4. 過濾不存在的 Season
            # ============================================================
            missing_season = sorted(set(sealist) - season_set)

            if missing_season:
                print("========== WARNING: MISSING SEASON ==========")
                print("Missing Season =", missing_season)

            data = data[
                data['sea_text'].isin(season_set)
            ].copy()

            if data.empty:
                return data

            # ============================================================
            # 5. Polist 欄位名稱轉換
            # ============================================================
            data.rename(
                columns={
                    'sea_text': 'season_text_id',
                    'customer_text': 'customer_text_id',
                },
                inplace=True
            )

            # ============================================================
            # 6. 取得 Style_fty
            # ============================================================
            data_style_fty = pd.DataFrame.from_records(
                Style_fty.objects
                .filter(
                    season_text__in=season_list
                )
                .values(
                    'season_text',
                    'style_text',
                )
            )

            # ============================================================
            # 7. 取得 Style_fty 已存在的資料
            # ============================================================
            data_style_fty = pd.DataFrame.from_records(
                Style_fty.objects.filter(season_text__in=season_list).values('season_text',
                    'style_text', ))

            if not data_style_fty.empty:
                data_style_fty['season_text'] = (
                    data_style_fty['season_text'].fillna('').astype(str).str.strip())

                data_style_fty['style_text'] = (
                    data_style_fty['style_text'].fillna('').astype(str).str.strip())

                data_style_fty.rename(columns={'season_text': 'season_text_id'}, inplace=True)

                data_style_fty = data_style_fty.drop_duplicates(
                    subset=['season_text_id', 'style_text'])

                data_style_fty['exist'] = 'exist'

            # ============================================================
            # 8. Merge
            # ============================================================
            data = pd.merge(data, data_style_fty, on=['season_text_id', 'style_text'], how='left', )

            data['exist'] = data['exist'].fillna('')
            # ============================================================
            # 9. 清理 Merge 後資料
            # ============================================================
            data['style_text'] = (
                data['style_text']
                .fillna('')
                .astype(str)
                .str.strip()
            )

            # 不要空 Style
            data = data[
                data['style_text'] != ''
                ].copy()

            # ============================================================
            # 10. Similar
            # ============================================================
            data['Similar_text'] = data['style_text']

            # ============================================================
            # 11. Photo
            # ============================================================
            data['photo'] = data['style_text'] + '.jpg'
            data['photolarge'] = data['style_text'] + 'L.jpg'

            # ============================================================
            # 12. Default fields
            # ============================================================
            data['factoryname_text_id'] = 'TBA'
            data['style_type_text_id'] = 'TBA'

            # ============================================================
            # 13. 最後再做一次 Season 安全檢查
            # ============================================================
            data = data[
                data['season_text_id'].isin(season_set)
            ].copy()

            # ============================================================
            # 14. Reset index
            # ============================================================
            data.reset_index(
                drop=True,
                inplace=True
            )

            print("========== STYLE DATA ==========")
            print("Rows =", len(data))
            print("Seasons =", data['season_text_id'].nunique())
            print("Styles =", data['style_text'].nunique())
            print("Missing Season =", missing_season)

            # ============================================================
            # 15. 最後檢查資料庫，避免 UNIQUE 重複
            # ============================================================
            data_new = data[data['exist'] != 'exist'].copy()

            # DataFrame 自身去重
            data_new.drop_duplicates(subset=['season_text_id', 'style_text'], inplace=True)

            # 再檢查一次資料庫
            existing = set(Style_fty.objects.filter(
                season_text__in=data_new['season_text_id'].unique().tolist(),
                style_text__in=data_new['style_text'].unique().tolist(), ).values_list(
                'season_text', 'style_text'))

            data_new = data_new[
                ~data_new.apply(lambda r: (r['season_text_id'], r['style_text']) in existing,
                    axis=1)].copy()

            print("New Style rows =", len(data_new))

            if not data_new.empty:
                bulk_create_from_dataframe(data_new, Style_fty)

        elif self.buttonname == 'FOB單價':
            # 全部刪除，要改為UPDATE,改成從廠區檔新增
            # query = Style_FOBIE.objects.filter(season_text__in=self.param1.split(","))
            # query.delete()
            # 補FOB, IE
            data_fobie = pd.DataFrame.from_records(
                Style_FOBIE.objects.filter(season_text__in=self.param1.split(",")).values('season_text', 'style_text'))
            data_fobie.rename(columns={'season_text': 'season_text_id'}, inplace=True)
            data_fobie['exist'] = 'exist'  # 找到設為exist

            data = pd.DataFrame.from_records(
                Polist.objects.filter(poqty_int__gt=0, sea_text__in=self.param1.split(",")).values('sea_text',
                                                                                                   'style_text').annotate(
                    fob_float=Sum("amt_dec") / NullIf(Sum("poqty_int"), 0)))
            data.rename(columns={'sea_text': 'season_text_id'}, inplace=True)

            data = pd.merge(data, data_fobie, on=['season_text_id', 'style_text'], how='left')
            bulk_create_from_dataframe(data[data['exist'] != 'exist'][['season_text_id', 'style_text']], Style_FOBIE)

            Style_FOBIE.objects.filter(style_text__in=Subquery(Polist.objects.all().values('style_text')),
                                       season_text__in=Subquery(Polist.objects.all().values('sea_text')), ).update(
                fob_float=Subquery(
                    Polist.objects.filter(style_text=OuterRef('style_text'), sea_text=OuterRef('season_text')).values(
                        'style_text', 'sea_text').annotate(FOB=Sum("amt_dec") / NullIf(Sum("poqty_int"), 0)).values('FOB')))
            # 補新的款號
            # data_style = pd.DataFrame.from_records(
            #     Style_fty.objects.filter(season_text__in=self.param1.split(",")).values('season_text', 'style_text'))
            # data_style.rename(columns={'season_text': 'season_text_id'}, inplace=True)
            # data_style['exist']='exist'   #找到設為exist
            #
            # data = pd.DataFrame.from_records(
            #     Polist.objects.filter(poqty_int__gt=0, sea_text__in=self.param1.split(",")).values('sea_text',
            #                                                                                        'style_text').distinct())
            # data.rename(columns={'sea_text': 'season_text_id'}, inplace=True)
            #
            # data = pd.merge(data,data_style,on=['season_text_id','style_text'],how='left')
            #
            #
            # Style_fty.objects.bulk_create(
            #     Style_fty(**vals) for vals in data[data['exist']!='exist'][['season_text_id','style_text']].to_dict('records'))


        elif self.buttonname == 'POLIST':
            query = Polist.objects.filter(bulk_text='實際單')
            query.delete()
            data = pd.DataFrame.from_records(
                PO_erp.objects.filter(Q(crdmon_text__gte=self.param1), ~Q(mpo_text__endswith='Q'),
                                      ~Q(mpo_text__endswith='P'),
                                      ~Q(mpo_text__endswith='T'), ~Q(buy_text__startswith='YP'), ~Q(cty_text='SC'),
                                      ~Q(cty_text='SMPL'), ~Q(buy_text__startswith='YP'), ).values('customer_text',
                                                                                                   'season_text',
                                                                                                   'ftystyle_text',
                                                                                                   'ftyname_text',
                                                                                                   # 'ftyarea_text',
                                                                                                   'mpo_text',
                                                                                                   'buy_text',
                                                                                                   'buy_date',
                                                                                                   'crdmon_text',
                                                                                                   'pocrd_date').annotate(
                    amt_dec1=Sum("amt_dec"), fob_dec1=Sum("amt_dec") / NullIf(Sum("poqty_int"), 0),
                    poqty_int=Sum("poqty_int"),
                    bulk_text=Value('實際單', output_field=models.CharField()),
                ))
            print('原始', len(data))

            # 23/4/12 改為工廠款號， 有些沒有工廠款號會出現問題
            if data.empty:
                return

            # ============================================================
            # 2. 款號不能為空
            # ============================================================
            data = data[data['ftystyle_text'].notna() & data['ftystyle_text'].ne('')].copy()

            # ============================================================
            # 3. Style_fty 款式資料
            #    原本 data.apply(axis=1) 改成 map，速度會快很多
            # ============================================================
            style_qs = Style_fty.objects.filter(season_text__used_bool=True).values('season_text',
                                                                                    'style_text',
                                                                                    'style_type_text__name',
                                                                                    'series_text',
                                                                                    'proctype_text', )

            style_dict = {(row['season_text'], row['style_text']): (row['style_type_text__name'],
                                                                    row['series_text'],
                                                                    row['proctype_text'],) for row
                in style_qs}

            style_keys = list(zip(data['season_text'], data['ftystyle_text']))
            style_info = [style_dict.get(key, (None, None, None)) for key in style_keys]

            data[['style_type', 'series_text', 'proctype_text']] = pd.DataFrame(style_info,
                index=data.index, )

            # ============================================================
            # 4. 取得 Factory
            # ============================================================
            # data = get_factory(data, 'season_text', 'ftystyle_text', 'buy_text', 'style_type_text',
            #     'series_text', )

            # ============================================================
            # 5. 欄位整理
            # ============================================================
            data.rename(columns={'ftystyle_text': 'style_text', 'season_text': 'sea_text',
                'pocrd_date': 'crd_date', 'amt_dec1': 'amt_dec', 'fob_dec1': 'fob_dec',
                'ftyname_text': 'planfty_text', 'style_type': 'prodtype_text','proctype_text':'styletype_text'},
                inplace=True, )

            # 原本 factoryname_text 是 get_factory 產生的欄位
            if 'factoryname_text' in data.columns:
                data.drop(columns=['factoryname_text'], inplace=True)

            # ============================================================
            # 6. 欄位預設值
            # ============================================================
            # data['prodtype_text'] = data['style_type']
            data['planfty_text'] = data['planfty_text'].fillna('TBA')
            # data['styletype_text'] = data['styletype_text'].fillna('TBA')
            data['prodtype_text'] = data['prodtype_text'].fillna('TBA')

            # ============================================================
            # 7. 金額轉換
            # ============================================================
            data['fob_dec'] = (data['fob_dec'].fillna(0).apply(lambda x: x * Decimal('7.8')))
            data['amt_dec'] = (data['amt_dec'].fillna(0).apply(lambda x: x * Decimal('7.8')))


            # ============================================================
            # 8. 寫入 DB
            # ============================================================
            bulk_create_from_dataframe(data, Polist)

        elif self.buttonname == 'DELAY':
            query = Polist.objects.filter(bulk_text='實際單')

        super(BUTTONACTION, self).save(*args, **kwargs)
    class Meta:
        verbose_name = u'9.0 維護'
        verbose_name_plural = verbose_name

    def __str__(self):
        return '(%s) %s %s' % (self.buttonname, self.param1, self.param2)


class DialyFobQuerySet(models.QuerySet):
    def past_active_days(self, days_count=7):
        active_dates = self.order_by('-prod_date').values_list('prod_date', flat=True).distinct()[:days_count]
        active_dates_list = list(active_dates)
        if not active_dates_list:
            return self.none()
        return self.filter(prod_date__in=active_dates_list)

    def with_metrics(self):
        # 💡 注意：因為 values() 後會進行 Group By，
        # 這裡的聚合計算（Sum）會自動根據 values() 指定的欄位去分組計算，邏輯完全正確。
        return self.annotate(
            efficiency=ExpressionWrapper(
                Sum(F('wkie_float') * F('qty_int')) / NullIf(Sum('wkhour_float'), 0),
                output_field=FloatField()
            ),
            hourly_fob=ExpressionWrapper(
                Sum(F('fob_float') * F('qty_int')) / NullIf(Sum('hour_int'), 0),
                output_field=FloatField()
            ),
            hourly_cmt=ExpressionWrapper(
                Sum(F('cmt_float') * F('qty_int')) / NullIf(Sum('hour_int'), 0),
                output_field=FloatField()
            )
        )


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
            dayhour_float=Sum("wkhour_float") / NullIf(Avg("sewingworker_int"), 0))  # Sum('dayhour_float'))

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
    CSTNAME = models.CharField(u'客戶', max_length=6, default='TBA',blank=True, unique=False)
    season_text = models.CharField(u'季節', max_length=12, default='TBA',blank=False, unique=False)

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


class Fcs_DialyManager(models.Manager):
    def get_firstmon(self, fac):
        return list(self.filter(fty_text__in=fac).aggregate(Min('pmon_str')).values())[0]

    def compare_target(self, mon, fac):  # 生產月 yyyymm  #中排程產值
        print('compare_target', mon, fac)
        fcs = pd.DataFrame.from_records(
            self.filter(pmon_str=mon, fty_text__in=fac).values())
        fcs = dict_diangoChange(fcs, 'Fcs_Dialy', False)
        erp = pd.DataFrame.from_records(
            Plan_erp.objects.filter(planmon_text=mon, ftytext_text__in=fac).order_by('group_text',
                                                                                     'plandate_date').values())  #
        erp = dict_diangoChange(erp, 'Plan_erp', False)

        return erp, fcs

    def get_Fcs_Dialy_FAC(self, mon, fac, fobonly, showfac, showcst):  # 生產月 yyyymm  #中排程產值
        print('Fcs_DialyManager', mon, fac)
        df = pd.DataFrame.from_records(
            self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text__in=fac).values())
        df = dict_diangoChange(df, 'Fcs_Dialy', False)
        df.rename(columns={"目標數": "數量", "金額": "FOB"}, inplace=True)
        # 匯總表

        total = df.copy()

        total['季節'] = ''
        if showfac == 'false':
            total['工廠'] = ''
        if showcst == 'false':
            total['客戶'] = ''

        # total['客戶'] = ''
        indexfields = ['工廠', '季節', '客戶']
        if len(fac) > 1:  # 多個工廠
            total['季節'] = ''
            # total['客戶'] = ''
            indexfields = ['工廠', '季節', '客戶']
        else:
            total['季節'] = ''
            indexfields = ['工廠', '季節', '班組']

        total = pd.pivot_table(total, index=indexfields, columns=['生產月'], values=['數量', 'FOB'], aggfunc='sum',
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

    def get_Fcs_Dialy_FAC_detail(self, mon, fac, fobonly):  # 中排程舊的
        df = pd.DataFrame.from_records(
            self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text__in=fac).values())
        df = dict_diangoChange(df, 'Fcs_Dialy', False)
        df_FOBIE = pd.DataFrame.from_records(Style_FOBIE.objects.all().values().order_by('season_text__name'))

        # 暫時還沒有季別
        df_FOBIE = df_FOBIE.drop_duplicates(subset=["style_text"], keep='last')  # 同一天只保留一個款,改成减1天
        df_FOBIE.rename(columns={"season_text_id": "季別"}, inplace=True)
        # df=pd.merge(df,df_FOBIE[['season_text_id','style_text','fob_float']],left_on=['季別','STYLE'],right_on=['season_text_id','style_text'])
        df = pd.merge(df, df_FOBIE[['季別', 'style_text', 'fob_float']], left_on=['款號'], right_on=['style_text'])
        df['FOB'] = df['fob_float'] * df['目標數']
        if len(fac) > 1:  # 多個工廠
            df['工廠'] = 'PKI'

        detail = df.copy()
        detail['F1'] = ''
        detail['F2'] = ''
        detail = pd.pivot_table(detail, index=['班組', 'F1', 'F2'], columns=['生產月'], values=['目標數', 'FOB'],
                                aggfunc='sum',
                                fill_value=0,
                                margins=True, margins_name='匯總')
        detail = detail.stack(level=-2)  # trans fob amt
        detail = detail.stack(level=-1)  # trans po qty
        detail = detail.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
        detail.rename(columns={"level_3": "項目"}, inplace=True)
        # detail = build_formatters(detail)
        return detail

    # def get_Fcs_Dialy_FACPIC(self, mon):  # FAB,QTY BY FAC
    #     base_qs = self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1])
    #     df = pd.DataFrame.from_records(base_qs.values())
    #     df = dict_diangoChange(df, 'Fcs_Dialy', False)
    #     detail = df.copy()
    #     detail['WEEK'] = detail['目標日期'].apply(lambda s: firstdayofweek(s))  # s.strftime("%y%V"))  # 將日期轉為周
    #     detail = detail.drop_duplicates(subset=["班組", "WEEK"], keep='last')  #
    #     detail['nonew'] = (detail['班組'] == detail['班組'].shift(1)) & (detail['款號'] == detail['款號'].shift(1))
    #     detail['款號'] = detail.apply(lambda s: '===' if s['nonew'] else s['款號'], axis=1)
    #     # detail = detail[detail['nonew'] == False]
    #     # detail['款號']=detail['款號'].apply(lambda s:s[:-4])
    #
    #     detail = pd.pivot_table(detail, index=['班組'], columns=['WEEK'], values=['款號'], aggfunc=np.max, fill_value='')
    #     detail = droplevel(detail, '款號', '')
    #     detail['廠'] = detail['班組'].apply(lambda s: 'X' + s[:1])
    #     # 再將周的第一天轉為日期
    #     # detail['WEEK']=detail['WEEK'].apply(lambda s:s.strptime("%y%V"))
    #     return detail

    def get_Fcs_Dialy_FACPIC2(self, mon, fac):
        print('get_Fcs_Dialy_FACPIC2', '=======================================???????????????=========')
        qs = self.all()
        if mon:
            qs = qs.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1])
        if fac:
            qs = qs.filter(fty_text=fac)

        qs = qs.exclude(prod_date__isnull=True).order_by(
            "group_text",
            "prod_date",
            "id"
        )

        data = list(qs.values(
            "id",
            "group_text",
            "style_text",
            "prod_date"
        ))

        if not data:
            return pd.DataFrame()

        df = pd.DataFrame(data)

        # 日期轉 pandas datetime
        df["prod_date"] = pd.to_datetime(df["prod_date"])

        # 取得該日期所在週的週一
        df["week_start"] = df["prod_date"] - pd.to_timedelta(
            df["prod_date"].dt.weekday,
            unit="D"
        )

        # 表頭格式：260330
        df["week_label"] = df["week_start"].dt.strftime("%y%m%d")

        # 同一班組、同一週，如果有多個 Similar_text，取最後一筆
        df = df.sort_values(["group_text", "week_start", "prod_date", "id"])

        weekly_df = df.groupby(
            ["group_text", "week_label"],
            as_index=False
        ).last()

        # 橫向展開
        pivot_df = weekly_df.pivot(
            index="group_text",
            columns="week_label",
            values="style_text"
        ).reset_index()

        # 周欄位排序
        week_cols = sorted([
            c for c in pivot_df.columns if c != "group_text"
        ])

        pivot_df = pivot_df[["group_text"] + week_cols]

        # 如果 Similar_text 與上一週相同，改成 "="
        for idx, row in pivot_df.iterrows():
            prev_value = None

            for col in week_cols:
                current_value = row[col]

                if pd.isna(current_value):
                    continue

                if prev_value == current_value:
                    pivot_df.at[idx, col] = "="
                else:
                    prev_value = current_value

        # 欄位改名：group_text 顯示成 班組
        pivot_df.rename(columns={"group_text": "班組"}, inplace=True)
        # 补漏掉的星期
        # week_range = pd.date_range(
        #     start=start_date,
        #     end=end_date,
        #     freq="W-MON"
        # )
        #
        # week_cols = [d.strftime("%y%m%d") for d in week_range]
        #
        # for col in week_cols:
        #     if col not in pivot_df.columns:
        #         pivot_df[col] = ""
        #
        # pivot_df = pivot_df[["group_text"] + week_cols]
        week_cols = [c for c in pivot_df.columns if c != '班組']
        return pivot_df

    # def get_Fcs_Dialy_FACPIC3(self, mon, fac):  # FAB,QTY BY FAC
    #     base_qs = self.filter(pmon_str__gte=mon[0], pmon_str__lte=mon[1], fty_text=fac)
    #     df = pd.DataFrame.from_records(base_qs.values())
    #     df = dict_diangoChange(df, 'Fcs_Dialy', False)
    #     detail = df.copy()
    #     detail['WEEK'] = detail['目標日期'].apply(lambda s: firstdayofweek(s))  # s.strftime("%y%V"))  # 將日期轉為周
    #     detail = detail.drop_duplicates(subset=["班組", "WEEK"], keep='last')  #
    #     detail['nonew'] = (detail['班組'] == detail['班組'].shift(1)) & (detail['款號'] == detail['款號'].shift(1))
    #     detail['款號'] = detail.apply(lambda s: '===' if s['nonew'] else s['款號'], axis=1)
    #     # detail = detail[detail['nonew'] == False]
    #     # detail['款號']=detail['款號'].apply(lambda s:s[:-4])
    #
    #     detail = pd.pivot_table(detail, index=['班組'], columns=['WEEK'], values=['款號'], aggfunc=np.max, fill_value='')
    #     detail = droplevel(detail, '款號', '')
    #     detail['廠'] = detail['班組'].apply(lambda s: 'X' + s[:1])
    #     # 再將周的第一天轉為日期
    #     # detail['WEEK']=detail['WEEK'].apply(lambda s:s.strptime("%y%V"))
    #     return detail

    switch_time = models.FloatField(default=0, verbose_name='換款時間')

class Fcs_Dialy(models.Model):
    group_text = models.CharField(max_length=10, blank=True, verbose_name='班組')
    customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    Similar_text = models.CharField(u'同號', max_length=200, blank=True, unique=False)
    buy_text = models.CharField(u'BUY', max_length=20, blank=False, unique=False)
    mpo_text = models.CharField(u'MPO', default='MPO', max_length=20, blank=False, unique=False)
    season_text = models.CharField(u'季節', max_length=12, blank=False, unique=False)
    prod_date = models.DateField(default=0, verbose_name='目標日期', null=True)
    qty_int = models.FloatField(default=0, verbose_name='每日排產數量')
    dailyqty_int = models.FloatField(default=0, verbose_name='APS目標數')
    pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='最新交期')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠')
    pmon_str = models.CharField(max_length=6, blank=True, verbose_name='生產月')
    fob_float = models.FloatField(default=0, verbose_name='報價單價')
    ie_float = models.FloatField(default=0, verbose_name='IE')
    fobamt_float = models.FloatField(default=0, verbose_name='金額')
    ieamt_float = models.FloatField(default=0, verbose_name='總IE')
    lt_decimal = models.DecimalField(default=0, max_digits=10, decimal_places=4, verbose_name='天數')
    planno1_int = models.IntegerField(default=0, verbose_name='planno1')
    planno2_int = models.IntegerField(default=0, verbose_name='planno2')

    # POAPS 排程資料；qty_int 保存 APS 每日實際排產數量，dailyqty_int 保存 APS 目標數
    sequence = models.IntegerField(default=0, verbose_name='APS排程順序')
    order_id = models.CharField(max_length=128, blank=True, default='', verbose_name='APS訂單識別')
    quantity_int = models.IntegerField(default=0, verbose_name='APS原始安排數')
    aps_qty_int = models.IntegerField(default=0, verbose_name='APS已排數量')
    capacity_per_hour = models.FloatField(default=0, verbose_name='每小時目標數')
    target_qty = models.FloatField(default=0, verbose_name='APS目標數')
    days = models.FloatField(default=0, verbose_name='APS天數')
    efficiency = models.FloatField(default=0, verbose_name='APS效率')
    pcs = models.FloatField(default=0, verbose_name='APS件數')
    package_text = models.CharField(max_length=50, blank=True, default='', verbose_name='配套期')
    latest_crd_date = models.DateField(null=True, blank=True, verbose_name='最新交期')
    standard_arrival_date = models.DateField(null=True, blank=True, verbose_name='標准到廠期')
    expected_arrival_date = models.CharField(max_length=50, blank=True, default='', verbose_name='預計到廠期')
    target_fob = models.FloatField(null=True, blank=True, verbose_name='目標FOB')
    unplanned_fob = models.FloatField(null=True, blank=True, verbose_name='未排FOB')
    order_fob = models.FloatField(null=True, blank=True, verbose_name='訂單FOB')
    fob_unit = models.FloatField(null=True, blank=True, verbose_name='FOBUNIT')
    crd_month = models.CharField(max_length=20, blank=True, default='', verbose_name='交期年月')
    hours_used = models.FloatField(default=0, verbose_name='使用工時')
    switch_time = models.FloatField(default=0, verbose_name='換款時間')
    is_switch_record = models.BooleanField(default=False, verbose_name='是否換款記錄')
    switch_type = models.CharField(max_length=10, blank=True, default='', verbose_name='換款類型')

    # POAPS 鎖定資料
    locked_bool = models.BooleanField(default=False, verbose_name='已鎖定')
    locked_at = models.DateTimeField(null=True, blank=True, verbose_name='鎖定時間')
    locked_by = models.CharField(max_length=150, blank=True, default='', verbose_name='鎖定操作人')

    objects = Fcs_DialyManager()

    class Meta:
        verbose_name = u'3.7 中排程產值'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.group_text

class Fcs_Dialy_APS(models.Model):
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠', )
    season_text = models.CharField(max_length=50, blank=True, default='', verbose_name='季節', )
    line_name = models.CharField(max_length=20, blank=True, verbose_name='班組', )
    prod_date = models.DateField(verbose_name='生產日期', )
    sequence = models.IntegerField(default=0, verbose_name='排程順序', )
    style_text = models.CharField(max_length=30, blank=True, verbose_name='款號', )
    order_id = models.CharField(max_length=128, blank=True, verbose_name='訂單', )

    # DAILY 原始安排數
    quantity_int = models.IntegerField(default=0, verbose_name='安排數', )

    # APS 已排數量
    qty_int = models.IntegerField(default=0, verbose_name='已排數量', )

    capacity_per_hour = models.FloatField(default=0, verbose_name='每小時目標數', )
    target_qty = models.FloatField(default=0, verbose_name='目標數', )
    days = models.FloatField(default=0, verbose_name='天數', )
    efficiency = models.FloatField(default=0, verbose_name='效率', )
    pcs = models.FloatField(default=0, verbose_name='件數', )

    buy_text = models.CharField(max_length=50, blank=True, default='', verbose_name='BUY', )
    customer_text = models.CharField(max_length=100, blank=True, default='', verbose_name='客戶', )
    package_text = models.CharField(max_length=50, blank=True, default='', verbose_name='配套期', )
    latest_crd_date = models.DateField(null=True, blank=True, verbose_name='最新交期', )

    mpo_text = models.CharField(max_length=50, blank=True, default='', verbose_name='MPO', )

    # 同款，與 style_text（款號）分開
    similar_text = models.CharField(max_length=30, blank=True, default='', verbose_name='同款', )

    standard_arrival_date = models.DateField(null=True, blank=True, verbose_name='標准到廠期', )
    expected_arrival_date = models.CharField(max_length=50, blank=True, default='',
        verbose_name='預計到廠期', )
    target_fob = models.FloatField(null=True, blank=True, verbose_name='目標FOB', )
    unplanned_fob = models.FloatField(null=True, blank=True, verbose_name='未排FOB', )
    order_fob = models.FloatField(null=True, blank=True, verbose_name='訂單FOB', )
    fob_unit = models.FloatField(null=True, blank=True, verbose_name='FOBUNIT', )
    crd_month = models.CharField(max_length=20, blank=True, default='', verbose_name='交期年月', )

    hours_used = models.FloatField(default=0, verbose_name='使用工時', )
    switch_time = models.FloatField(default=0, verbose_name='換款時間', )

class Employee(models.Model):
    def limit_fac_choices(self):
        return Basedata.objects.filter(myname='Factory')
        # return {'is_staff': True}
        # raw_id_fields 則不產生下拉，而是放大鏡

    cardid_text = models.CharField(max_length=10, verbose_name='卡號', unique=True)
    name_text = models.CharField(max_length=30, verbose_name='姓名')
    # 實際名後加了_id
    fty_text = models.ForeignKey(Factory, db_column='fty_text', to_field='name', related_name='Employee_fty_text',
                                 blank=True, null=True,
                                 on_delete=models.PROTECT, verbose_name='廠')
    group_txt = models.ForeignKey(Group, db_column='group_txt', to_field='name', related_name='Employee_group_txt',
                                  blank=True, null=True,
                                  on_delete=models.PROTECT, verbose_name='班')

    class Meta:
        verbose_name = u'2.3 員工檔案'
        verbose_name_plural = verbose_name

    def __str__(self):
        return '%s (%s) %s' % (self.group_txt, self.cardid_text, self.name_text)


class PlAN_FOB(models.Model):
    planyear_text = models.CharField(max_length=8, blank=True, verbose_name='生產年', null=True)
    planmon_text = models.CharField(max_length=6, blank=True, verbose_name='生產月', null=True)
    planfty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠', null=True)
    plancst_text = models.CharField(max_length=6, blank=True, verbose_name='客戶', null=True)
    planfob_int = models.IntegerField(default=0, verbose_name='FOB')
    planqty_int = models.IntegerField(default=0, verbose_name='QTY')
    ISTTL = models.BooleanField(default=False, verbose_name='匯總行')

    # 過去的月份為實際，取自日結3
    class Meta:
        verbose_name = u'3.8 PLAN_FOB'
        verbose_name_plural = verbose_name
        unique_together = ["planmon_text", "planfty_text", "plancst_text"]
        indexes = [models.Index(fields=["planmon_text", "planfty_text", "plancst_text"])]

    def __str__(self):
        return '%s' % (self.planmon_text)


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


class PO_prog(models.Model):
    cus_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    sea_text = models.CharField(max_length=8, blank=True, verbose_name='季別')
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    mpo_text = models.CharField(max_length=20, blank=True, verbose_name='MPO')
    cty_text = models.CharField(max_length=100, blank=True, verbose_name='國別')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    siz_text = models.CharField(max_length=10, blank=True, verbose_name='尺寸')
    crd1_date = models.DateField(default=0, verbose_name='最早交期')
    crd2_date = models.DateField(default=0, verbose_name='最晚交期')
    qty_int = models.IntegerField(default=0, verbose_name='訂單數')
    plan_int = models.IntegerField(default=0, verbose_name='排程數')
    unplan_int = models.IntegerField(default=0, verbose_name='未排數')
    ord_int = models.IntegerField(default=0, verbose_name='指令數')
    unord_int = models.IntegerField(default=0, verbose_name='指令欠數')
    prd_f_int = models.IntegerField(default=0, verbose_name='派工數F')
    prd_a_int = models.IntegerField(default=0, verbose_name='派工數A')
    unprd_f_int = models.IntegerField(default=0, verbose_name='派工欠數F')
    unprd_a_int = models.IntegerField(default=0, verbose_name='派工欠數A')
    qc_int = models.IntegerField(default=0, verbose_name='QC數')
    unqc_int = models.IntegerField(default=0, verbose_name='QC欠數')
    ware_int = models.IntegerField(default=0, verbose_name='入倉數')
    unware_int = models.IntegerField(default=0, verbose_name='入倉欠數')
    unprdall_int = models.IntegerField(default=0, verbose_name='指令未派')

    class Meta:
        verbose_name = u'3.5 訂單進度'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.style_text


class PROC_progManager(models.Manager):
    def get_WIP(self, type, fac, FOB):  # 0: ALL,
        MPOLIST = PO_erp.objects.get_MPO()
        df = pd.DataFrame.from_records(
            self.filter(fty_text__in=fac, mpo_text__in=MPOLIST, ).values())
        if len(df) > 0:
            df = dict_diangoChange(df, 'PROC_prog', False)
            # 取得指令的組別，如果還沒有車縫，會得不到
            df = pd.pivot_table(df, index=['生產命令車縫組', 'STYLE', 'MPO', ], columns=['大段代號'],
                                values=['生產數量', ],
                                aggfunc='sum',
                                fill_value=0,
                                margins=False, margins_name='匯總')
        # get the online MPO
        df.reset_index(drop=False, inplace=True)
        df.columns = [''.join(col).strip().replace('sum', '') for col in df.columns.values]  # 總目標數
        return df


class PROC_prog(models.Model):
    mpo_text = models.CharField(max_length=20, blank=True, verbose_name='MPO')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    siz_text = models.CharField(max_length=10, blank=True, verbose_name='尺寸')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠')
    ORDgroup_text = models.CharField(max_length=20, blank=True, verbose_name='命令組別')
    group_text = models.CharField(max_length=20, blank=True, verbose_name='組別')
    pro_text = models.CharField(max_length=20, blank=True, verbose_name='大段')
    prod_date = models.DateField(default=0, verbose_name='生產日期', null=True)
    qty_int = models.IntegerField(default=0, verbose_name='生產數')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')

    objects = PROC_progManager()

    class Meta:
        verbose_name = u'3.51 大段進度'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.mpo_text


class PO_prog_calManager(models.Manager):
    def get_pounplan(self, mon, fac, fobonly, showfac,
                     showcst):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
        # df = pd.DataFrame.from_records(
        #     self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], fty_text__startswith=fac).values())
        df = pd.DataFrame.from_records(
            self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], ).values())  # 還沒有fty_text__in=fac
        # 如裏沒有記錄，馬上返回
        if len(df) > 0:
            df = dict_diangoChange(df, 'po_prog_cal', False)

            # if len(fac) > 1:  # 多個工廠
            #     df['工廠'] = 'PKI'
            # df['客戶'] = df['MPO'].apply(lambda s: 'NIK' if ('MNIK' or s[0:4] == 'MFAN') else 'TNF')
            # df['工廠'] = 'PKI'   #此表暫時還沒有增另工廠，用DF FACTRY 連接
            # 要轉換款號

            # df = get_factory(df,'季別', 'STYLE','BUY','Similar_text',)
            df.rename(columns={"調控分廠": "工廠"}, inplace=True)
            df["工廠"] = df["工廠"].fillna('TBA')

            if showfac == 'false':
                df['工廠'] = ''
            if showcst == 'false':
                df['客戶'] = ''

            df['未排FOB'] = df['欠數金額2'].astype(int)
            df['订单类型'] = '未排'

            df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['交期年月'],
                                values=['欠數2', '未排FOB'],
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
                df = df[df['項目'] == '未排FOB']
        return df

    def get_planed(self, mon, fac, fobonly, showfac,
                   showcst):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
        # df = pd.DataFrame.from_records(
        #     self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], fty_text__startswith=fac).values())
        df = pd.DataFrame.from_records(
            self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1]).values())
        # 如裏沒有記錄，馬上返回
        if len(df) > 0:
            df = dict_diangoChange(df, 'po_prog_cal', False)

            # if len(fac) > 1:  # 多個工廠
            #     df['工廠'] = 'PKI'
            # df['客戶'] = df['MPO'].apply(lambda s: 'NIK' if ('MNIK' or s[0:4] == 'MFAN') else 'TNF')
            # df['工廠'] = 'PKI'   #此表暫時還沒有增另工廠
            # 要轉換款號
            # df = get_factory(df,'季別', 'STYLE','BUY','Similar_text',)
            df.rename(columns={"調控分廠": "工廠"}, inplace=True)
            df["工廠"] = df["工廠"].fillna('TBA')

            if showfac == 'false':
                df['工廠'] = ''
            if showcst == 'false':
                df['客戶'] = ''

            df['已排FOB'] = df['目標分配金額'].astype(int)
            df['订单类型'] = '已排'
            # df['工廠'] = 'PKI'
            df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['交期年月'],
                                values=['目標分配', '已排FOB'],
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
                df = df[df['項目'] == '已排FOB']
        return df

    # def get_poundone(self, mon, fac, fobonly, showfac,
    #                  showcst):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
    #     # df = pd.DataFrame.from_records(
    #     #     self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], fty_text__startswith=fac).values())
    #     df = pd.DataFrame.from_records(
    #         self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1]).values())
    #     # 如裏沒有記錄，馬上返回
    #     if len(df) > 0:
    #         df = dict_diangoChange(df, 'po_prog_cal', False)
    #
    #         # if len(fac) > 1:  # 多個工廠
    #         #     df['工廠'] = 'PKI'
    #         # df['客戶'] = df['MPO'].apply(lambda s: 'NIK' if ('MNIK' or s[0:4] == 'MFAN') else 'TNF')
    #         # df['工廠'] = 'PKI'   #此表暫時還沒有增另工廠
    #         # 要轉換款號
    #         # df = get_factory(df,'季別', 'STYLE','BUY','Similar_text',)
    #         df.rename(columns={"調控分廠": "工廠"}, inplace=True)
    #         df["工廠"].fillna('TBA', inplace=True)
    #
    #         if showfac == 'false':
    #             df['工廠'] = ''
    #         if showcst == 'false':
    #             df['客戶'] = ''
    #
    #         df['未完成FOB'] = df['欠數金額1'].astype(int)
    #         df['订单类型'] = '未完成'
    #         # df['工廠'] = 'PKI'
    #         df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['交期年月'], values=['欠數1', '未完成FOB'],
    #                             aggfunc='sum',
    #                             fill_value=0,
    #                             margins=True, margins_name='匯總')
    #         df = df.stack(level=-2)  # trans fob amt
    #         df = df.stack(level=-1)  # trans po qty
    #         df = df.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
    #         df.rename(columns={"level_3": "項目"}, inplace=True)
    #         df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
    #         df = pd.concat([df, df.groupby(['工廠', '項目'], as_index=False).sum()]).sort_values(['工廠', '客戶', '订单类型'])
    #         df.loc[df['客戶'].isnull(), '客戶'] = '合計'
    #         df = df.fillna('')
    #
    #         # df = build_formatters(df)
    #         # filter 輸出結果
    #         if fobonly == 2:
    #             df = df[df['項目'] == '未完成FOB']
    #     return df

    def get_podone(self, key, fac, group_cus,fobonly, showfac,
                   showcst,section='E1M'):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2

        df = pd.DataFrame.from_records(
            self.filter(section_text=section,crd_date__gte=datetime.datetime.today(), ftyname_text__in=fac).values())
        if len(df) > 0:
            df = dict_diangoChange(df, 'po_prog_cal', False)
            df.rename(columns={"工廠款號": "STYLE", "調控分廠": '工廠'}, inplace=True)
            df["工廠"] = df["工廠"].fillna('TBA')
            if showfac == 0:
                df['工廠'] = ''
            # if showcst == 0:
            #     df['客戶'] = ''

            print(f'key:=============================={key}')
            if key == '完成FOB':
                df['完成FOB'] = (pd.to_numeric(df['登數分配金額'], errors='coerce').fillna(
                    0) / 1000).astype(int)
                values = ['完成FOB']
            elif key == 'FOB欠數':
                df['FOB欠數'] = (pd.to_numeric(df['欠數金額1'], errors='coerce').fillna(
                    0) / 1000).astype(int)
                values = ['FOB欠數']
            elif key == 'FOB':
                df['完成FOB'] = (pd.to_numeric(df['登數分配金額'], errors='coerce').fillna(
                    0) / 1000).astype(int)
                df['FOB欠數'] = (pd.to_numeric(df['欠數金額1'], errors='coerce').fillna(
                    0) / 1000).astype(int)
                values = ['完成FOB', 'FOB欠數']

            # 是否按客戶分組
            index_fields = ['工廠']

            if group_cus:
                index_fields.append('客戶')

            df = pd.pivot_table(df, index=index_fields, columns='交期年月', values=values,
                aggfunc='sum', fill_value=0)

            df = df.stack(level=0)
            df = df.reset_index()

            # 動態取得項目欄位
            df.rename(columns={df.columns[len(index_fields)]: '項目'}, inplace=True)
            # df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
            month_cols = [c for c in df.columns if c not in ['工廠', '客戶', '項目']]

            df[month_cols] = (df[month_cols].apply(pd.to_numeric, errors='coerce').fillna(0))

            df['TTL'] = df[month_cols].sum(axis=1)
            sort_fields = ['工廠']
            if '客戶' in df.columns:
                sort_fields.append('客戶')
            df = df.sort_values(sort_fields)
            # df.loc[df['客戶'].isnull(), '客戶'] = 'ALL'
            df = df.fillna('')
            if not showcst and not group_cus:
                df.drop(columns=['客戶'], errors='ignore', inplace=True)
        return df


    def get_poprog_cal(self, faclist1, lt, searchfield, showdetail,section='E1M'):
        # faclist = fac.split(',')
        df = []
        # if type(faclist).__name__ == 'str':
        #     faclist = list(faclist.split(','))
        faclist = get_faclist(faclist1)
        mytotal = pd.DataFrame(columns=['None'])
        df = pd.DataFrame.from_records(self.filter(section_text=section,crd_date__gte=datetime.datetime.today(),
                                                   crd_date__lt=datetime.datetime.today() + timedelta(
                                                       lt)).values())

        if len(df) > 0:
            df = dict_diangoChange(df, 'po_prog_cal', False)
            df.rename(columns={"工廠款號": "STYLE", "調控分廠": '工廠', }, inplace=True)
            df['工廠'] = df['工廠'].fillna('TBA')  #
            df['出貨方式'].fillna('TBA', inplace=True)  #
            df = df[df['工廠'].isin(faclist)]
            if searchfield == 'QC數':
                df = pd.pivot_table(df[(df['分配完成1'] == 'NG') & (df['出貨方式'] != 'SB')],
                                    index=['客戶', '季別', 'BUY', 'STYLE', '同款', 'MPO', '色組', '國別', 'CPO',
                                           '最新交期', '出貨方式',
                                           '工廠'], values=['加裁數', '欠數1'],
                                    aggfunc=[np.sum],
                                    fill_value='')
                df.rename(columns={'欠數1': '欠數'}, inplace=True)
            elif searchfield == '排程數':
                df = pd.pivot_table(df[(df['分配完成2'] == 'NG') & (df['出貨方式'] != 'SB')],
                                    index=['客戶', '季別', 'BUY', 'STYLE', '同款', 'MPO', '色組', '國別', 'CPO',
                                           '最新交期', '出貨方式',
                                           '工廠'], values=['加裁數', '欠數2'],
                                    aggfunc=[np.sum],
                                    fill_value='')
                df.rename(columns={'欠數2': '欠數'}, inplace=True)

            if len(df) > 0:
                df.sort_values(by=['最新交期', 'STYLE'], inplace=True)
                df.reset_index(inplace=True)
                df.columns = [''.join(col).strip().replace('sum', '') for col in
                              df.columns.values]
                df['訂單數'] = df['加裁數']
                df = df[
                    ['客戶', '季別', 'BUY', 'STYLE', '同款', 'MPO', '色組', '國別', 'CPO', '最新交期', '出貨方式',
                     '工廠', '訂單數', '加裁數',
                     '欠數']]
                if showdetail == 0:
                    df = pd.pivot_table(df, index=['最新交期'], columns=['工廠'], values=['欠數'],
                                        aggfunc=[np.sum],
                                        fill_value=0, margins=False)
                    df.reset_index(inplace=True)
                    df.columns = [''.join(col).strip().replace('sum', '').replace('欠數', '') for col in
                                  df.columns.values]

        return df

    def get_pooa_balance(self, crdlt=1, MPO='ALL'):  # 派工数多于加裁数

        df_org = pd.DataFrame.from_records(
            self.objects.filter(qty_int__gt=0).values('mpo_text', 'col_text').annotate(
                QTY_PC=Sum("prd_f_int"), QTY_PO=Sum("qty_int")))
        df = pd.DataFrame.from_records(
            self.objects.filter(qty_int__gt=1,
                                crd_date__gte=skip_monday(datetime.strftime(datetime.today(), "%Y%m%d"), 1),
                                crd_date__lte=skip_sunday(datetime.strftime(datetime.today(), "%Y%m%d"),
                                                          crdlt)).values().order_by('crd_date'))

        data = pd.merge(df, df_org, on=['mpo_text', 'col_text', ], how='outer', )
        print('get_pooa_balance', crdlt, MPO, )
        data = data[(data['qty_int'] > data['poqty_int'])]
        if MPO != 'ALL':
            data = data[(data['mpo_text'] == MPO)]
        else:
            data = data[(data['QTY_PC'] > data['QTY_PO'])]
        df['poitem_text'] = df['poitem_text'].astype(str)
        data['3%'] = data['poqty_int'].apply(lambda s: int(s * 1.03))
        data['可出'] = data['3%'] - data['qty_int']
        data['庫存'] = data['QTY_PC'] - data['QTY_PO']
        data = data[
            ['ftyname_text', 'mpo_text', 'buy_text', 'style_text', 'col_text', 'cpo_text', 'po_text', 'poqty_int',
             'qty_int', 'QTY_PC', 'QTY_PO', '可出', '庫存', '3%', 'poitem_text', 'crd_date', ]]

        data.rename(columns={
            'ftyname_text': '廠',
            'mpo_text': 'MPO',
            'buy_text': 'BUY',
            'style_text': 'STYLE',
            'col_text': 'CL',
            'cpo_text': 'CPO',
            'po_text': 'PO',
            'poitem_text': 'Item',
            'crd_date': 'CRD',
            'poqty_int': '訂單',
            'qty_int': '加裁',
            'QTY_PC': '派工',
            'QTY_PO': '出貨',
        }, inplace=True)

        data.fillna(0, inplace=True)
        data = build_formatters(data, 0)
        return data


class PO_prog_cal(models.Model):
    section_text = models.CharField(max_length=3, default='E1M', verbose_name='大段')
    cus_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    sea_text = models.CharField(max_length=8, blank=True, verbose_name='季別')
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    Similar_text = models.CharField(max_length=50, blank=True, verbose_name='同款')
    mpo_text = models.CharField(max_length=20, blank=True, verbose_name='MPO')
    crdmon_text = models.CharField(max_length=8, blank=True, verbose_name='交期年月')
    col_text = models.CharField(max_length=20, blank=True, verbose_name='色組')
    cty_text = models.CharField(max_length=100, blank=True, verbose_name='國別')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    crd_date = models.DateField(default=0, verbose_name='最新交期')
    shipmode_text = models.CharField(max_length=10, blank=True, verbose_name='出貨方式')
    po_text = models.CharField(max_length=30, blank=True, verbose_name='客戶PO')
    poitem_text = models.CharField(max_length=20, blank=True, verbose_name='PO ITEM')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠')
    poqty_int = models.IntegerField(default=0, verbose_name='訂單數')
    qty_int = models.IntegerField(default=0, verbose_name='加裁數')
    plan_int = models.IntegerField(default=0, verbose_name='目标分配')  # 排程數
    unplan_int = models.IntegerField(default=0, verbose_name='欠數2')  # 未排數
    planamt_float = models.FloatField(default=0, null=True, verbose_name='目標分配金額')
    unplanamt_float = models.FloatField(default=0, null=True, verbose_name='欠數金額2')
    planok_text = models.CharField(max_length=20, blank=True, verbose_name='分配完成2')  # 排單狀態

    prd_f_int = models.IntegerField(default=0, verbose_name='派工數F')

    qc_int = models.IntegerField(default=0, verbose_name='登數分配')  # QC數
    unqc_int = models.IntegerField(default=0, verbose_name='欠數1')  # QC欠數
    qcamt_float = models.FloatField(default=0, null=True, verbose_name='登數分配金額')
    unqcamt_float = models.FloatField(default=0, null=True, verbose_name='欠數金額1')
    qcok_text = models.CharField(max_length=20, blank=True, verbose_name='分配完成1')  # 登數狀態

    fob_float = models.FloatField(default=0, null=True, verbose_name='FOB/件(HKD)')
    ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='調控分廠', default='TBA')
    ftystyle_text = models.CharField(max_length=12, blank=True, verbose_name='工廠款號')
    ftyarea_text = models.CharField(max_length=20, blank=True, help_text='', verbose_name='時控廠區', default='TBA',
                                    db_index=True)
    objects = PO_prog_calManager()

    class Meta:
        verbose_name = u'3.51 訂單生產進度推算'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.style_text


class VIEW_PO_prog(models.Model):
    # CPO COL PO ITEM = KEY
    prog_text = models.CharField(max_length=11, blank=True, verbose_name='項目')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    poitem_text = models.CharField(max_length=12, blank=True, verbose_name='PO ITEM')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    prog_int = models.IntegerField(default=0, verbose_name='完成數')

    class Meta:
        verbose_name = u'3.8 報表訂單進度'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.size_text


class VIEW_PO_cancel(models.Model):
    # CPO COL PO ITEM = KEY
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')

    class Meta:
        verbose_name = u'3.9 取消訂單'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.cpo_text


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
    styledesc_text = models.CharField(max_length=100, blank=True, default='',verbose_name='中文品名')
    objects = PO_erpManager()

    class Meta:
        verbose_name = u'3.4 訂單明細ERP'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.style_text


class PO_OA(models.Model):
    oa_mpo_text = models.CharField(max_length=14, blank=True, verbose_name='OA_MPO')
    oa_cpo_text = models.CharField(max_length=20, blank=True, verbose_name='OA_C/PO#')
    oa_col_text = models.CharField(max_length=8, blank=True, verbose_name='OA_色組')
    oa_size_text = models.CharField(max_length=20, blank=True, verbose_name='OA_尺寸')
    adjust_qty_int = models.IntegerField(default=0, verbose_name='OA_調整數')

    # buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    # style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    # customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    # season_text = models.CharField(max_length=4, blank=True, verbose_name='季別')
    # mpo_text = models.CharField(max_length=14, blank=True, verbose_name='MPO')
    # cpo_text = models.CharField(max_length=20, blank=True, verbose_name='C/PO#')
    # col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    # cty_text = models.CharField(max_length=20, blank=True, verbose_name='出貨國別')
    # pono_text = models.CharField(max_length=50, blank=True, verbose_name='客戶P.O.')
    # poitem_text = models.CharField(max_length=60, blank=True, verbose_name='P.O. ITEM')
    # poqty_int = models.IntegerField(default=0, verbose_name='加裁數')
    # pcqty_int = models.IntegerField(default=0, verbose_name='派工數')
    # opoqty_int = models.IntegerField(default=0, verbose_name='訂單數')
    # pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='最新交期')
    # size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    # ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='調控分廠', default='TBA')
    #

    # oa_cty_text = models.CharField(max_length=20, blank=True, verbose_name='OA_出貨國別')
    # oa_pono_text = models.CharField(max_length=50, blank=True, verbose_name='OA_客戶P.O.')
    # oa_poitem_text = models.CharField(max_length=60, blank=True, verbose_name='OA_P.O. ITEM')
    # oa_opoqty_int = models.IntegerField(default=0, verbose_name='OA_訂單數')
    # oa_poqty_int = models.IntegerField(default=0, verbose_name='OA_加裁數')
    #
    # oa_pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='OA_最新交期')

    class Meta:
        verbose_name = u'3.4.1 OA訂單明細ERP'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.oa_mpo_text


class PO_outsourcing(models.Model):
    finish_bool = models.BooleanField(default=False, verbose_name='完成')
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    # customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    mpo_text = models.CharField(max_length=14, blank=True, verbose_name='MPO')
    poqty_int = models.IntegerField(default=0, verbose_name='加裁數')
    pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='最新交期')
    # crdmon_text = models.CharField(max_length=8, blank=True, verbose_name='交期年月')
    # buygroup_text = models.CharField(max_length=30, blank=True, verbose_name='Buy Group')
    # amt_dec = models.DecimalField(default=0, max_digits=9, decimal_places=2, verbose_name='訂單金額')

    ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='原調控分廠', default='TBA')
    ftyOUT_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='新分配廠', default='TBA')
    fab_date = models.DateField(verbose_name='布料期', default=datetime.date(2099, 12, 31))

    # ftystyle_text = models.CharField(max_length=30, blank=True, verbose_name='工廠款號')
    # Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)

    class Meta:
        verbose_name = u'3.4.1 外發回廠做'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.style_text


class PO_DELAY(models.Model):
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    mpo_text = models.CharField(max_length=14, blank=True, verbose_name='MPO')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='C/PO#')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    poitem_text = models.CharField(max_length=60, blank=True, verbose_name='P.O. ITEM')
    pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='交期')
    delaycrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='延期交期')
    poqty_int = models.IntegerField(default=0, verbose_name='加裁數')

    class Meta:
        verbose_name = u'3.2.1 訂單delay'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.style_text


class TEST_po(models.Model):  # 測試樣
    used_bool = models.BooleanField(default=False, verbose_name='使用')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='厂')
    season_text = models.CharField(max_length=4, blank=True, verbose_name='季別')
    customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    buy_text = models.CharField(max_length=20, blank=True, verbose_name='BUY')
    style_text = models.CharField(max_length=30, blank=True, verbose_name='STYLE')
    mpo_text = models.CharField(max_length=14, blank=True, verbose_name='MPO')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    col_text = models.CharField(max_length=8, blank=True, verbose_name='色組')
    cty_text = models.CharField(max_length=20, blank=True, verbose_name='出貨國別')
    pocrd_date = models.DateField(blank=True, null=True, verbose_name='大貨最早交期')
    mr_date = models.DateField(blank=True, null=True, verbose_name='業務交期')
    pd_date = models.DateField(blank=True, null=True, verbose_name='工廠交期')
    planonline_date = models.DateField(blank=True, null=True, verbose_name='小排上線期')
    planonline_col_date = models.DateField(blank=True, null=True, verbose_name='小排色組上線期')
    fcsonline_date = models.DateField(blank=True, null=True, verbose_name='中排上線期')
    buygroup_text = models.CharField(max_length=30, blank=True, verbose_name='Buy Group')

    # objects = EST_poManager()

    class Meta:
        verbose_name = u'5.1 測試樣'
        verbose_name_plural = verbose_name
        app_label = 'pki'

    def __str__(self):
        return self.style_text


class Plan_erpManager(models.Manager):
    def get_Plan_Dialy(self, fac):  # FAB,QTY BY FAC
        # 會丟失數量， 應該完整的計劃號
        df = pd.DataFrame.from_records(
            # self.filter(planmon_text__gte=mon, group_text__in = fac).exclude(plangroupno_text__isnull=True).exclude(
            #     plangroupno_text__exact='').values())
            self.filter(plangroupno_text__in=
                        self.filter(plandate_date__gte=datetime.date.today(),
                                    plandate_date__lte=datetime.date.today() + datetime.timedelta(days=21),
                                    ftytext_text__in=fac).values('plangroupno_text')).values())
        print(len(df), 'get_Plan_Dialy')
        return df

    def get_Plan_offlinedate(self, fac, mpo):  # 取下線日
        # 會丟失數量， 應該完整的計劃號
        qs = self.filter(ftyname_text=fac, mpo_text=mpo).annotate(
            OFFDATE=Max("plandate_date")).values('ftyname_text', 'mpo_text', 'plandate_date')

        return qs

    def get_Plan_byno(self, planno):  # FAB,QTY BY FAC
        # 會丟失數量， 應該完整的計劃號
        df = pd.DataFrame.from_records(
            self.filter(plangroupno_text=planno).values('plangroupno_text').values())
        print(len(df), 'get_Plan_Dialy')
        return df

    def get_Plan_lastday_group(self):  # FAB,QTY BY FAC
        df = pd.DataFrame.from_records(self.all().values('group_text').annotate(bdate=Max("plandate_date")))
        return df

    def get_Plan_Dialy_FAC(self, mon, fac, fobonly, showfac, showcst):  # 生產月 yyyymm

        # print(fobonly,showfac,showcst,'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa')
        df = pd.DataFrame.from_records(
            self.filter(planmon_text__gte=mon[0], planmon_text__lte=mon[1], ftyname_text__in=fac).values())
        print(mon, fac, "####################################3")
        df = dict_diangoChange(df, 'Plan_erp', False)
        df.rename(columns={"月份": "生產月",
                           # "分廠": "工廠",
                           "調控分廠": "工廠",
                           "組別": "班組",
                           "目標數量": "數量",
                           "FOB金額(HKD)": "FOB",
                           }, inplace=True)
        total = df.copy()
        # print(total.head(10))
        total['季節'] = ''
        # total['客戶'] = ''
        # total['客戶'] = total['MPO'].apply(lambda s: 'NIK' if ('MNIK' or s[0:4] == 'MFAN') else 'TNF')
        # total['客戶'] = total['客戶'].apply(lambda s: 'NIK' if s == 'NIK' or s == 'FAN' else 'TNF')

        if showfac == 'false':
            total['工廠'] = ''
        if showcst == 'false':
            total['客戶'] = ''

        if len(fac) > 1:  # 多個工廠
            total['季節'] = ''
            indexfields = ['工廠', '季節', '客戶']
        else:
            total['季節'] = ''
            indexfields = ['工廠', '季節', '班組']

        total.fillna(0, inplace=True)

        total = pd.pivot_table(total, index=indexfields, columns=['生產月'], values=['數量', 'FOB'], aggfunc='sum',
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

    def get_Plan_style(self, mon, fac):  # 生產月 yyyymm  i
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftytext_text__in=fac).values())
        df = pd.pivot_table(df, index=indexfields, columns=['目標日期'], values=['目標數', fobonly],
                            aggfunc={fobonly: np.max if fobonly == 'STYLE' else np.sum, '目標數': np.sum},
                            fill_value=0, margins=False if fobonly == 'STYLE' else True,
                            margins_name='匯總')
        return df

    def get_Plan_Dialy_TARGET(self, mon, fac, fobonly):  # 生產月 yyyymm  i
        # 直接取月份
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftyname_text__in=fac).values())
        df = dict_diangoChange(df, 'Plan_erp', False)
        df['STYLE'] = df['STYLE'].apply(lambda s: style2cstyle(s).replace('NF0A', ''))
        df.sort_values(['組別', '目標日期', 'STYLE'], inplace=True)
        df['nonew'] = (df['組別'] == df['組別'].shift(1)) & (df['STYLE'] == df['STYLE'].shift(1))
        df['STYLE'] = df.apply(lambda s: '-' if s['nonew'] else s['STYLE'], axis=1)
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
            "FOB金額(HKD)": "FOB",
            "CMT金額(HKD)": "CMT",
        },
            inplace=True)

        # df_hours = pd.DataFrame.from_records(
        #     Group_plan.objects.filter(mon_text=mon).values())
        # df = pd.merge(df,df_hours[['mon_text','name','monworkhours_float']],left_on=["生產月",'班組'],right_on=['mon_text','name',],how='left')

        total = df.copy()
        # total['季節'] = ''
        indexfields = ['工廠', '班組']
        total.fillna(0, inplace=True)
        total['目標日期'] = total['目標日期'].apply(lambda s: '{:%m%d}'.format(s))
        # total['目標日期'] = total['monworkhours_float']

        if 'PKI' in fac:
            total['班組'] = ''

        total['目標數'] = pd.to_numeric(total['目標數'], errors='coerce')
        # total[fobonly] = pd.to_numeric(total[fobonly], errors='coerce')
        fill = None if fobonly == 'STYLE' else 0

        total = pd.pivot_table(
            total,
            index=indexfields,
            columns=['目標日期'],
            values=['目標數', fobonly],
            aggfunc={
                fobonly: np.max if fobonly == 'STYLE' else np.sum,
                '目標數': np.sum
            },
            fill_value=fill,
            margins=False if fobonly == 'STYLE' else True,
            margins_name='匯總'
        )

        # print('aaaaaaaaaaaaaaaaaaaa',fobonly)
        # if fobonly == '0':  # 數量
        #     total = pd.pivot_table(total, index=indexfields, columns=['目標日期'], values=[ '目標數','STYLE',],
        #                            aggfunc={'STYLE': np.max, '目標數': np.sum},
        #                            fill_value=0, margins=False,
        #                            margins_name='匯總')
        # elif fobonly == 1:  #
        #     total = pd.pivot_table(total, index=indexfields, columns=['目標日期'], values=['目標數', 'FOB'],
        #                            aggfunc={'目標數': np.sum, 'FOB': np.sum},
        #                            fill_value=0, margins=True,
        #                            margins_name='匯總')
        # else:  # CMT
        #     total = pd.pivot_table(total, index=indexfields, columns=['目標日期'], values=['目標數', 'CMT'],
        #                            aggfunc={'目標數': np.sum, 'CMT': np.sum},
        #                            fill_value=0, margins=True,
        #                            margins_name='匯總')

        total = total.stack(level=-2)  # trans fob amt
        total = total.stack(level=-1)  # trans po qty
        total = total.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
        total.rename(columns={"level_2": "項目"}, inplace=True)

        # cols=[]
        # detail['nonew'] = (detail['班組'] == detail['班組'].shift(1)) & (detail['款號'] == detail['款號'].shift(1))
        # for (columnName, columnData) in total.iteritems():
        #     # cols = ['name_1', 'name_2', 'name_3']
        #     cols.append(columnName)
        # for c in cols:
        #     df[c] = np.where(df['name'].eq(df[c]), 'same', df[c])

        # total = build_formatters(total)
        # total = total[total['項目'] == 'FOB']

        return total

    def get_Plan_fobcmt(self, mon, fac, fobonly):  # 生產月 yyyymm  i
        # 直接取月份
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftytext_text__in=fac).values())
        df = dict_diangoChange(df, 'Plan_erp', False)

        df['STYLE'] = df['STYLE'].apply(lambda s: style2cstyle(s).replace('NF0A', ''))
        df['nonew'] = (df['組別'] == df['組別'].shift(1)) & (df['STYLE'] == df['STYLE'].shift(1))
        df['STYLE'] = df.apply(lambda s: '-' if s['nonew'] else s['STYLE'], axis=1)
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
            "FOB金額(HKD)": "FOB",
            "CMT金額(HKD)": "CMT",
        },
            inplace=True)

        total = df.copy()
        # total['季節'] = ''
        indexfields = ["生產月", '工廠', '班組']
        total.fillna(0, inplace=True)

        if 'PKI' in fac:
            total['班組'] = ''

        total = pd.pivot_table(total, index=indexfields, values=['目標數', 'FOB', 'CMT', ],
                               aggfunc=np.sum,
                               fill_value=0, margins=True,
                               margins_name='TOTAL')
        total = total.fillna(0).reset_index()  # unstack crd mon

        df_hours = pd.DataFrame.from_records(
            Group_plan.objects.filter(mon_text=mon).values())

        total = pd.merge(total, df_hours[['mon_text', 'name', 'workers_int', 'monworkhours_float']],
                         left_on=["生產月", '班組'], right_on=['mon_text', 'name', ], how='left')
        total.rename(columns={  # "style_text": "style",
            "monworkhours_float": "總工時",
            "workers_int": "人數",
        },
            inplace=True)

        total = total.fillna(0).reset_index()  # unstack crd mon
        total['FOB/H'] = total['FOB'] / total['總工時']
        total['CMT/H'] = total['CMT'] / total['總工時']
        # print(total.head())

        # total = build_formatters(total)

        return total

    def get_nextstyle(self, group='A01', curstyle='33RG', lt=30):
        df = pd.DataFrame.from_records(
            self.filter(Q(group_text=group),
                        ~Q(ftystyle_text=curstyle), Q(plandate_date__gt=datetime.date.today()),
                        Q(plandate_date__lt=datetime.date.today() + datetime.timedelta(days=lt)), ).values())

        return df

    def get_Plan_Capacity(self, mon, fac, fobonly):  # 生產月 yyyymm  i
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftytext_text__in=fac).values())
        df_FOBIE = pd.DataFrame.from_records(Style_FOBIE.objects.all().values())
        df = dict_diangoChange(df, 'Plan_erp', False)
        # 直接改為工廠款號
        df['STYLE'] = df['STYLE'].apply(lambda s: style2cstyle(s))
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
        },
            inplace=True)

        # 不需要季節
        # df_MPO = pd.DataFrame.from_records(PO_erp.objects.all().values('mpo_text', 'season_text').distinct())
        # df = pd.merge(df, df_MPO, left_on=['MPO'], right_on=['mpo_text'], how='left')

        df_FOBIE.rename(columns={"style_text": "STYLE",
                                 # "season_text": "季節",
                                 },
                        inplace=True)

        #
        df = pd.merge(df, df_FOBIE, left_on=['季別', 'STYLE'], right_on=['season_text_id', 'STYLE'], how='left')

        df.rename(
            columns={"fctie_float": "車縫", "CuttingM_int": "裁剪", "TemplateM_l_int": "大單頭",
                     "TemplateM_s_int": "小單頭",
                     "DownM_int": "充絨", "SpecialM_int": "特機",
                     "EmbM_int": "繡花", "trim_int": "輔料", "DG_int": "包裝", "HT_int": "轉印",
                     "BONDING_int": "bonding",
                     "laser_int": "鐳射", }, inplace=True)

        total = df.copy()
        df['STYLE'] = df['STYLE'].apply(lambda s: s.replace('NF0A', ''))

        indexfields = ['工廠', '班組']
        total.fillna(0, inplace=True)
        total['目標日期'] = total['目標日期'].apply(lambda s: '{:%m%d}'.format(s))
        if fobonly == 'STYLE':
            total = pd.pivot_table(total,
                                   index=['班組', 'season_text', 'STYLE', '車縫', '裁剪', '大單頭', '小單頭', '充絨',
                                          '包裝', '特機',
                                          '輔料', '繡花', '轉印', 'bonding', '鐳射', ],
                                   values=['目標數'],
                                   aggfunc=np.sum,
                                   fill_value=0, margins=True,
                                   margins_name='匯總')
            total.reset_index(inplace=True)

        else:
            total['車縫'] = total['車縫'] * total['目標數']
            total['裁剪'] = total['裁剪'] * total['目標數']
            total['大單頭'] = total['大單頭'] * total['目標數']
            total['小單頭'] = total['小單頭'] * total['目標數']
            total['充絨'] = total['充絨'] * total['目標數']
            total['包裝'] = total['包裝'] * total['目標數']
            total['特機'] = total['特機'] * total['目標數']
            total['輔料'] = total['輔料'] * total['目標數']
            total['繡花'] = total['繡花'] * total['目標數']
            total['轉印'] = total['轉印'] * total['目標數']
            total['bonding'] = total['bonding'] * total['目標數']
            total['鐳射'] = total['鐳射'] * total['目標數']
            if fobonly == 'ALL':
                indexfields = ['工廠']
                total = pd.pivot_table(total, index=indexfields, columns=['目標日期'],
                                       values=['車縫', '裁剪', '大單頭', '小單頭', '充絨', '包裝', '特機', '輔料',
                                               '繡花', '轉印', 'bonding',
                                               '鐳射'],
                                       aggfunc=np.sum,
                                       fill_value=0)
            else:
                indexfields = ['工廠', '班組', 'STYLE']
                total = pd.pivot_table(total, index=indexfields, columns=['目標日期'], values=[fobonly],
                                       aggfunc=np.sum,
                                       fill_value=0, margins=True,
                                       margins_name='匯總')

            total = total.stack(level=-2)  # trans fob amt
            total = total.stack(level=-1)  # trans po qty
            total = total.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
            total.rename(columns={"level_2": "項目"}, inplace=True)

        # total = build_formatters(total)
        return total

    def get_Plan_MayRap(self, mon, fac, fobonly):  # 生產月 yyyymm  i
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftytext_text__in=fac).values())
        df_MAYRAP_IE = pd.DataFrame.from_records(MAYRAP_IE.objects.all().values())
        df = dict_diangoChange(df, 'Plan_erp', False)
        # 直接改為工廠款號
        df['STYLE'] = df['工廠款號']
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
        },
            inplace=True)

        # 不需要季節
        df_MAYRAP_IE.rename(columns={"style_text": "STYLE",
                                     # "season_text": "季節",
                                     },
                            inplace=True)

        #
        df = pd.merge(df, df_MAYRAP_IE, left_on=['STYLE'], right_on=['STYLE'], how='left')

        df.rename(
            columns={"rap_text": "部位", "machine_text": "機臺", "machinelaser_text": "鐳射",
                     "machinewidth_float": "寬度",
                     "ie_float": "IE", "machineie_float": "機器IE",
                     "machinespeed_float": "機器速度", "workerie_float": "人工IE", }, inplace=True)

        total = df.copy()
        # df['STYLE'] = df['STYLE'].apply(lambda s: s.replace('NF0A', ''))

        indexfields = ['工廠', '班組']
        total = total.fillna('', inplace=True)
        # total['目標日期'] = total['目標日期'].apply(lambda s: '{:%m%d}'.format(s))
        if fobonly == 'STYLE':
            # 大單頭機序號, 目標日期, LINE, 模板號, 機臺, IE, 機器IE, 人工秒數, 日目標, 機器速度, 日小時, 總工時, 效率, 鐳射, 寬度, 工廠, MPO, 同款
            total = pd.pivot_table(total,
                                   index=['目標日期', '班組', 'STYLE', '部位', '機臺', 'IE', '機器IE', '人工IE',
                                          '機器速度', '鐳射',
                                          '寬度', '工廠', ],
                                   values=['目標數'],
                                   aggfunc=np.sum,
                                   fill_value=0, margins=True,
                                   margins_name='匯總')
            total.reset_index(inplace=True)

        else:
            total['部位'] = 'ALL'
            total['總工時'] = total['總工時'] * total['目標數']
            total = pd.pivot_table(total,
                                   index=['目標日期', '班組', 'STYLE', '部位', '機臺', '鐳射', '工廠', ],
                                   values=['目標數', '總工時'],
                                   aggfunc=np.sum,
                                   fill_value=0, margins=True,
                                   margins_name='匯總')
            total.reset_index(inplace=True)
        # total.info()m
        total = total[total['部位'] > '']
        total['日秒數'] = total.apply(lambda s: s['目標數'] * s['IE'], axis=1)
        total['總工時'] = ''
        total['效率'] = 1
        total['同款'] = total['部位']
        total.sort_values(['班組', '部位', '目標日期', ], inplace=True)

        total = total[
            ['目標日期', '班組', 'STYLE', '部位', '機臺', 'IE', '機器IE', '人工IE', '目標數', '效率', '機器速度',
             '鐳射', '寬度', '工廠', '日秒數',
             '總工時', '同款', ]]
        return total

    def get_Plan_FillDown(self, mon, fac, fobonly):  # 生產月 yyyymm  i
        df = pd.DataFrame.from_records(
            self.filter(planmon_text=mon,
                        ftytext_text__in=fac).values())
        df_Downport = pd.DataFrame.from_records(DOWNPORT.objects.all().values())
        df_Downport = df_Downport.drop_duplicates(subset=["style_text", "col_text", "item_text", "downport_float"],
                                                  keep='last')  # 同一天只保留一個款,改成减1天
        df = dict_diangoChange(df, 'Plan_erp', False)
        # 直接改為工廠款號
        # df['STYLE'] = df['工廠款號']
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
        },
            inplace=True)

        # 不需要季節
        df_Downport.rename(columns={"style_text": "STYLE",
                                    "col_text": "色組",
                                    },
                           inplace=True)
        # 刪除因不同廠商的多行，只保留一行

        #
        df = pd.merge(df, df_Downport, left_on=['STYLE', "色組", ], right_on=['STYLE', "色組", ], how='left')

        df.rename(
            columns={"Similar_text": "同款", "downport_float": "口數", "isdown_bool": "絨", "item_text": "ADM",
                     "itemcol_text": "MAU", },
            inplace=True)

        total = df.copy()
        # df['STYLE'] = df['STYLE'].apply(lambda s: s.replace('NF0A', ''))

        indexfields = ['工廠', '班組']
        total = total.fillna('')
        # total['目標日期'] = total['目標日期'].apply(lambda s: '{:%m%d}'.format(s))
        if fobonly == 'STYLE':  # 只有這個選項
            # 大單頭機序號, 目標日期, LINE, 模板號, 機臺, IE, 機器IE, 人工秒數, 日目標, 機器速度, 日小時, 總工時, 效率, 鐳射, 寬度, 工廠, MPO, 同款
            total = pd.pivot_table(total,
                                   index=['目標日期', '班組', 'STYLE', '同款', '色組', 'ADM', 'MAU', '口數', '絨',
                                          '工廠', ],
                                   values=['目標數'],
                                   aggfunc=np.sum,
                                   fill_value=0, margins=True,
                                   margins_name='匯總')
            total.reset_index(inplace=True)

        else:
            total['部位'] = 'ALL'
            total['總工時'] = total['總工時'] * total['目標數']
            total = pd.pivot_table(total,
                                   index=['目標日期', '班組', 'STYLE', '同款', '色組', 'ADM', 'MAU', '口數', '絨',
                                          '工廠', ],
                                   values=['目標數', '總工時'],
                                   aggfunc=np.sum,
                                   fill_value=0, margins=True,
                                   margins_name='匯總')
            total.reset_index(inplace=True)
        # total.info()
        total = total[total['ADM'] > '']
        total['效率'] = total['絨'].apply(lambda s: 6000 if s else 4500)
        total['日口數'] = total.apply(lambda s: s['目標數'] * s['口數'], axis=1)
        total.sort_values(['絨', '目標日期', '班組', ], inplace=True)

        total = total[
            ['絨', '目標日期', '班組', 'STYLE', '同款', '色組', 'ADM', 'MAU', '口數', '日口數', '目標數', '效率',
             '工廠', ]]
        return total

    def get_Plan_DownFillplan(self, mon, fac, fobonly):  # 生產月 yyyymm  i

        # 要排除銷樣
        # df = pd.DataFrame.from_records(
        #     self.filter(planmon_text=mon,
        #                 ftytext_text__in=fac,).values())
        df = pd.DataFrame.from_records(
            self.filter(Q(planmon_text=mon) & Q(ftytext_text__in=fac) & ~Q(mpo_text__endswith='S'), ).values())
        df_Downport = pd.DataFrame.from_records(DOWNPORT.objects.all().values())
        df_Downport = df_Downport.drop_duplicates(subset=["style_text", "col_text", "item_text", "downport_float"],
                                                  keep='last')  # 同一天只保留一個款,改成减1天
        df = dict_diangoChange(df, 'Plan_erp', False)
        df.rename(columns={  # "style_text": "style",
            "月份": "生產月",
            "分廠": "工廠",
            "組別": "班組",
            "目標數量": "目標數",
        },
            inplace=True)

        # 不需要季節
        df_Downport.rename(columns={"style_text": "STYLE",
                                    "col_text": "色組",
                                    },
                           inplace=True)
        # 刪除因不同廠商的多行，只保留一行

        #
        df = pd.merge(df, df_Downport, left_on=['STYLE', "色組", ], right_on=['STYLE', "色組", ], how='left')

        df.rename(
            columns={"downport_float": "口數", "isdown_bool": "絨", "item_text": "ADM", "itemcol_text": "MAU", },
            inplace=True)

        total = df.copy()
        total = total.fillna('')
        # total['目標日期'] = total['目標日期'].apply(lambda s: '{:%m%d}'.format(s))
        total = total[total['ADM'] > '']
        # total['日口數'] = total.apply(lambda s: s['目標數'] * s['口數'], axis=1)
        # 大單頭機序號, 目標日期, LINE, 模板號, 機臺, IE, 機器IE, 人工秒數, 日目標, 機器速度, 日小時, 總工時, 效率, 鐳射, 寬度, 工廠, MPO, 同款
        total = pd.pivot_table(total,
                               index=['目標日期', '班組', 'ADM', 'MAU', '工廠', ],
                               values=['目標數', ],
                               aggfunc=np.sum,
                               fill_value=0, )
        total.reset_index(inplace=True)
        total['ITEM'] = total['ADM'] + '-' + total['MAU']
        # total['效率'] = total['絨'].apply(lambda s: 6000 if s else 4500)

        # total.sort_values(['目標日期', '班組', ], inplace=True)
        total.rename(columns={"目標日期": "START", "班組": "GROUP", }, inplace=True)

        total['QTY'] = 1
        total['START'] = pd.to_datetime(total['START']).dt.date

        # dtypes = np.dtype([
        #     ('MACHINE', int),
        #     ('PORT', int),
        # ])
        # data = np.empty(0, dtype=dtypes)
        # df_machinedown = pd.DataFrame(data)
        # machinelist = Basedata.objects.filter(myname='DOWNMCHINE').values_list('mydesc')[0][0].split(',')
        #
        #
        # for i in range(0,len(machinelist)):
        #     df_machinedown = df_machinedown.append({'MACHINE': int(machinelist[i]) },ignore_index=True)
        #
        # df_machinedown['PORT'] = df_machinedown.index+1
        # print(df_machinedown)
        # total1 = dygen_planfilldown(total,df_machinedown)

        return total

    def get_Dialy_FACPIC2(self, mon, fac):  # FAB,QTY BY FAC  #月份的格式不一樣
        fcsplan_firstmon = Fcs_Dialy.objects.get_firstmon(fac)
        print('fcsplan_firstmon', fcsplan_firstmon, fac)
        base_qs = self.filter(planmon_text__gte=mon[0], planmon_text__lt=fcsplan_firstmon, ftyarea_text='PKI',
                              ftytext_text=fac)
        detail = pd.DataFrame()
        if len(base_qs) > 0:
            df = pd.DataFrame.from_records(base_qs.values())
            df = dict_diangoChange(df, 'Plan_erp', False)
            detail = df.copy()
            detail["STYLE"] = detail["STYLE"].apply(lambda s: style2cstyle(s))
            detail.rename(columns={"組別": "班組", "STYLE": "款號"}, inplace=True)
            detail['WEEK'] = detail['目標日期'].apply(lambda s: firstdayofweek(s))  # s.strftime("%y%V"))  # 將日期轉為周
            detail = detail.drop_duplicates(subset=["班組", "WEEK"], keep='last')  #
            detail['nonew'] = (detail['班組'] == detail['班組'].shift(1)) & (detail['款號'] == detail['款號'].shift(1))
            detail['款號'] = detail.apply(lambda s: '===' if s['nonew'] else s['款號'], axis=1)

            detail = pd.pivot_table(detail, index=['班組'], columns=['WEEK'], values=['款號'], aggfunc=np.max,
                                    fill_value='')
            detail = droplevel(detail, '款號', '')
            detail['廠'] = detail['班組'].apply(lambda s: 'X' + s[:1])
        return detail


class Plan_erp(models.Model):
    # 要增加一個季節
    season_text = models.CharField(u'季別', max_length=12, blank=True, unique=False)  # 之前沒資料，只能允許空
    group_text = models.CharField(max_length=8, verbose_name='組別')
    style_text = models.CharField(max_length=30, verbose_name='STYLE')
    mpo_text = models.CharField(max_length=14, verbose_name='MPO')
    col_text = models.CharField(max_length=8, verbose_name='色組')
    customer_text = models.CharField(max_length=4, verbose_name='客戶')
    buy_text = models.CharField(max_length=20, verbose_name='BUY')
    plandate_date = models.DateField(verbose_name='目標日期')
    plancrd_date = models.DateField(verbose_name='最新貨期')
    planqty_int = models.IntegerField(verbose_name='目標數量')
    # sizeqty_CharField = CharField(max_length=200, blank=True,verbose_name='尺碼明細')
    planmon_text = models.CharField(max_length=10, blank=True, verbose_name='生產月')
    ftytext_text = models.CharField(max_length=10, blank=True, verbose_name='工廠')
    plangroupno_text = models.CharField(max_length=20, blank=True, verbose_name='計劃號')
    plancolno_text = models.CharField(max_length=4, blank=True, verbose_name='分段號')
    fob_dec = models.FloatField(default=0, null=True, verbose_name='FOB')
    amt_dec = models.FloatField(default=0, null=True, verbose_name='FOB金額')
    cmt_dec = models.FloatField(default=0, null=True, verbose_name='cmt')
    cmtamt_dec = models.FloatField(default=0, null=True, verbose_name='cmt金額')

    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    jobno_text = models.CharField(max_length=200, blank=True, verbose_name='派工單號')
    ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='調控分廠', default='TBA')
    ftyarea_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='廠區', default='TBA')
    ftystyle_text = models.CharField(max_length=30, blank=True, verbose_name='工廠款號')
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)
    fabric_int = models.IntegerField(default=0, verbose_name='松布天數')
    proctype_text = models.CharField(max_length=10, blank=True, unique=False, verbose_name='加工類型', default='TBA')
    schcode_text = models.CharField(max_length=2, blank=True, verbose_name='前置編號', default='T4')
    sizelist_text = models.CharField(u'件數配比', max_length=500, blank=True, unique=False)
    objects = Plan_erpManager()

    # @property
    # def get_planmon_cal(self):
    #     return '%s' % (self.plandate_date.strftime('%Y%m'))
    #
    # @property
    # def get_ftytext_cal(self):
    #     return ftytext_cal(self.group_text)
    #
    # def save(self, *args, **kwargs):
    #     self.planmon_text = self.get_planmon_cal
    #     self.ftytext_text = self.get_ftytext_cal
    #     super(Plan_erp, self).save(*args, **kwargs)

    class Meta:
        verbose_name = u'3.6 日目標ERP'
        verbose_name_plural = verbose_name

        indexes = [
            models.Index(fields=['plandate_date']),  # 複合索
            # models.Index(fields=['group_text', 'plandate_date']),  # 複合索引
            models.Index(fields=['Similar_text']),  # 單一索引
        ]
    # def get_pounplan(self, mon, fac, fobonly):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
    #     df = pd.DataFrame.from_records(
    #         self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], fty_text__in=fac).values())
    #     # 如裏沒有記錄，馬上返回
    #     if len(df) > 0:
    #         df = dict_diangoChange(df, 'UNPLAN', False)
    #
    #         if len(fac) > 1:  # 多個工廠
    #             df['工廠'] = 'PKI'
    #
    #         df['未排FOB'] = df['未排FOB'].astype(int)
    #         df['订单类型'] = '未排'
    #         df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['交期年月'], values=['未排件数', '未排FOB'],
    #                             aggfunc='sum',
    #                             fill_value=0,
    #                             margins=True, margins_name='匯總')
    #         df = df.stack(level=-2)  # trans fob amt
    #         df = df.stack(level=-1)  # trans po qty
    #         df = df.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
    #         df.rename(columns={"level_3": "項目"}, inplace=True)
    #         df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
    #         df = pd.concat([df, df.groupby(['工廠', '項目'], as_index=False).sum()]).sort_values(['工廠', '客戶', '订单类型'])
    #         df.loc[df['客戶'].isnull(), '客戶'] = '合計'
    #         df = df.fillna('')
    #
    # df = build_formatters(df)
    #         # filter 輸出結果
    #         if fobonly == 2:
    #             df = df[df['項目'] == '未排FOB']
    #     return df

    # def get_planed(self, mon, fac, fobonly):  # FAB,QTY BY FAC  mon='2021-1st',fac='PKI',foborqty:0,1,2
    #     df = pd.DataFrame.from_records(
    #         self.filter(crdmon_text__gte=mon[0], crdmon_text__lte=mon[1], fty_text__in=fac).values())
    #     # 如裏沒有記錄，馬上返回
    #     if len(df) > 0:
    #         df = dict_diangoChange(df, 'UNPLAN', False)
    #
    #         if len(fac) > 1:  # 多個工廠
    #             df['工廠'] = 'PKI'
    #
    #         df['已排FOB'] = df['已排數量'] * df['FOBUNIT']
    #         df['已排FOB'] = df['已排FOB'].astype(int)
    #         df['订单类型'] = '計劃'
    #         df = pd.pivot_table(df, index=['工廠', '客戶', '订单类型'], columns=['交期年月'], values=['已排數量', '已排FOB'],
    #                             aggfunc='sum',
    #                             fill_value=0,
    #                             margins=True, margins_name='匯總')
    #         df = df.stack(level=-2)  # trans fob amt
    #         df = df.stack(level=-1)  # trans po qty
    #         df = df.unstack(level=-1).fillna(0).reset_index()  # unstack crd mon
    #         df.rename(columns={"level_3": "項目"}, inplace=True)
    #         df.drop(df[df['工廠'] == '匯總'].index, inplace=True)  # 刪除匯總行
    #         df = pd.concat([df, df.groupby(['工廠', '項目'], as_index=False).sum()]).sort_values(['工廠', '客戶', '订单类型'])
    #         df.loc[df['客戶'].isnull(), '客戶'] = '合計'
    #         df = df.fillna('')
    #
    #         df = build_formatters(df)
    #         # filter 輸出結果
    #         if fobonly == 2:
    #             df = df[df['項目'] == '已排FOB']
    #     return df


class work_order(models.Model):  # 派工單
    # 要增加一個季節
    work_order_no = models.CharField(u'领单号', max_length=12, blank=False, unique=False)
    season_text = models.CharField(u'季別', max_length=12, blank=True, unique=False)  # 之前沒資料，只能允許空
    group_text = models.CharField(max_length=8, verbose_name='組別')
    style_text = models.CharField(max_length=30, verbose_name='STYLE')
    mpo_text = models.CharField(max_length=14, verbose_name='MPO')
    cpo_text = models.CharField(max_length=20, blank=True, verbose_name='CPO')
    col_text = models.CharField(max_length=8, verbose_name='色組')
    colname_text = models.CharField(max_length=100, verbose_name='色組名称')
    size_text = models.CharField(max_length=20, blank=True, verbose_name='尺寸')
    customer_text = models.CharField(max_length=4, verbose_name='客戶')
    buy_text = models.CharField(max_length=20, verbose_name='BUY')
    ftyname_text = models.CharField(max_length=20, blank=False, help_text='', verbose_name='調控分廠', default='TBA')
    orderqty_int = models.IntegerField(verbose_name='投產量')
    planqty_int = models.IntegerField(verbose_name='排程數')
    qcqty_int = models.IntegerField(verbose_name='QC數')
    goodqty_int = models.IntegerField(verbose_name='入倉數')
    top_or_bottom_text = models.CharField(max_length=1, blank=True, verbose_name='上衣褲套')

    plandate_date = models.DateField(verbose_name='投产日期')
    material_date = models.DateField(verbose_name='領料日期', null=True, blank=False)
    planstart_date = models.DateField(verbose_name='预计上线')
    planend_date = models.DateField(verbose_name='预计下线')
    created_date = models.DateField(verbose_name='建檔日')

    # plancrd_date = models.DateField(verbose_name='異動貨期')
    # planqty_int = models.IntegerField(verbose_name='目標數量')
    # sizeqty_CharField = CharField(max_length=200, blank=True,verbose_name='尺碼明細')
    # planmon_text = models.CharField(max_length=10, blank=True, verbose_name='生產月')
    # ftytext_text = models.CharField(max_length=10, blank=True, verbose_name='工廠')
    # plangroupno_text = models.CharField(max_length=20, blank=True, verbose_name='計劃號')
    # plancolno_text = models.CharField(max_length=4, blank=True, verbose_name='分段號')
    # fob_dec = models.FloatField(default=0, null=True, verbose_name='FOB')
    # amt_dec = models.FloatField(default=0, null=True, verbose_name='FOB金額')
    # cmt_dec = models.FloatField(default=0, null=True, verbose_name='cmt')
    # cmtamt_dec = models.FloatField(default=0, null=True, verbose_name='cmt金額')

    # ftystyle_text = models.CharField(max_length=30, blank=True, verbose_name='工廠款號')
    # Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)
    # fabric_int = models.IntegerField(default=0, verbose_name='松布天數')
    # proctype_text = models.CharField(max_length=10, blank=True, unique=False, verbose_name='加工類型', default='TBA')
    # schcode_text = models.CharField(max_length=2, blank=True, verbose_name='前置編號', default='T4')
    # sizelist_text = models.CharField(u'件數配比', max_length=200, blank=True, unique=False)

    def __str__(self):
        return f"{self.work_order_no} - {self.col_text} - {self.size_text} ({self.orderqty_int})"

    class Meta:
        indexes = [
            models.Index(fields=['work_order_no'], name='idx_order_no'),
            models.Index(fields=['work_order_no', 'cpo_text'], name='idx_order_col'),
        ]
        verbose_name = u'3.8 派工單'
        verbose_name_plural = verbose_name


class DocumentStatusLog(models.Model):
    # 3. 狀態選項值
    STATUS_CHOICES = [
        ('pending', '進行中'),
        ('closed', '結束'),
    ]

    doc_type = models.CharField(max_length=20, blank=False, verbose_name='單據類型')
    doc_no = models.CharField(max_length=50, blank=False, db_index=True, verbose_name='單據號')  # 加上索引提升反查效能
    process = models.CharField(max_length=20, blank=False, verbose_name='製程')
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, verbose_name='狀態')

    changed_at = models.DateTimeField(auto_now_add=True, verbose_name='變更時間')
    remark = models.TextField(blank=True, null=True, verbose_name='備註')

    # user = models.ForeignKey(User, on_delete=models.SET_NULL, null=True, blank=True, verbose_name='操作人')

    class Meta:
        verbose_name = 'DocumentStatusLog'
        verbose_name_plural = verbose_name
        ordering = ['-changed_at']  # 最新變更排在最前面
        # 建立複合索引，優化日後頻繁的狀態反查
        indexes = [
            models.Index(fields=['doc_type', 'doc_no', 'process']),
        ]

    def __str__(self):
        return f"{self.doc_no} - {self.doc_type} - {self.process}"


class UNPlAN(models.Model):
    prodbegin_text = models.CharField(max_length=100, blank=True, verbose_name='上線日', null=True)  # 公式
    prodend_text = models.CharField(max_length=100, blank=True, verbose_name='下線日', null=True)  # 公式
    group_text = models.CharField(max_length=100, blank=True, verbose_name='班組', null=True)  # 公式

    style_text = models.CharField(u'款號', max_length=30, blank=False, unique=False)
    buy_text = models.CharField(u'BUY', max_length=20, blank=False, unique=False)
    customer_text = models.CharField(max_length=3, blank=True, verbose_name='客戶')
    season_text = models.CharField(u'季別', max_length=12, blank=False, unique=False)

    crdmon_text = models.CharField(max_length=8, blank=True, verbose_name='交期年月')
    pocrd_date = models.DateField(default=0, blank=True, null=True, verbose_name='最新交期')
    unplanqty_int = models.IntegerField(default=0, verbose_name='未排件数')
    dailyqty_int = models.IntegerField(default=0, verbose_name='目標數')  # 日均產量

    lt_text = models.CharField(max_length=100, blank=True, verbose_name='天數', null=True)  # 公式
    ierate_float = models.FloatField(default=0, null=True, verbose_name='效率')

    poqty_int = models.IntegerField(default=0, verbose_name='件數')
    planqty_int = models.IntegerField(default=0, verbose_name='已排數量')
    fty_text = models.CharField(max_length=20, blank=True, verbose_name='工廠')
    mpo_text = models.CharField(u'MPO', max_length=20, blank=True, unique=False)
    Similar_text = models.CharField(u'同款', max_length=50, blank=True, unique=False)

    Material_date = models.DateField(blank=True, null=True, verbose_name='標准到廠期')
    MaterialPO_date = models.DateField(blank=True, null=True, verbose_name='預計到廠期')
    upplanamt_float = models.FloatField(default=0, verbose_name='未排FOB')
    fobamt_float = models.FloatField(default=0, verbose_name='訂單FOB')
    fob_float = models.FloatField(default=0, null=True, verbose_name='FOBUNIT')  # 單價

    # serial_text = models.CharField(u'系列', max_length=20, blank=True, unique=False)
    # proctype_text = models.CharField(u'加工類型', max_length=50, blank=True, unique=False)

    class Meta:
        verbose_name = u'3.62 UNPLAN'
        verbose_name_plural = verbose_name

    def __str__(self):
        return '%s' % (self.style_text)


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
            'mpo_text',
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
            'mpo_text': 'MPO',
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


class hanging_linettemp(models.Model):
    WorkLine = models.CharField(max_length=8, verbose_name='WorkLine')
    StationID = models.IntegerField(default=0, verbose_name='StationID')
    qty = models.IntegerField(default=0, verbose_name='qty')
    InStationQty = models.IntegerField(default=0, verbose_name='InStationQty')
    update_date = models.DateField(default=timezone.now, verbose_name='更新日期')

    class Meta:
        unique_together = ('WorkLine', 'StationID', 'update_date')
        verbose_name = u'HANGING_LINE'
        verbose_name_plural = verbose_name

    def __str__(self):
        return self.WorkLine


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
        return '%s' % (self.style_text)
