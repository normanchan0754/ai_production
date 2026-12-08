# 還要學習
# python利用pandas获取每行数据的最大值，最小值以及对应的columns https://blog.csdn.net/Anneaisun1995/article/details/103640112
# groupby多条件 python python中groupby怎么用 https://blog.51cto.com/u_16213564/7315972
# groupby 後取最大值https://blog.csdn.net/chenpe32cp/article/details/82493322
# PADAS TO DICT 有幾種形式,https://blog.csdn.net/mao15827639402/article/details/107832903
# from tablib import Dataset
# import os
# from .models.models_base import Basedata
import pandas as pd
# import numpy as np
import time, math, threading, re, fitz
from datetime import timedelta, date
from dateutil import rrule
from .models.models_base import *
from pandas.api.types import is_datetime64_any_dtype as is_datetime
import openpyxl
from openpyxl.styles import Alignment, Font, NamedStyle
from openpyxl.styles.differential import DifferentialStyle
from openpyxl.formatting.rule import Rule
from openpyxl import load_workbook
from openpyxl.styles import PatternFill
# from openpyxl.utils import get_column_letter
# from openpyxl.drawing.image import Image
# from django.db.models import Q
from django.http import StreamingHttpResponse
from .MYFUN import *
from PIL import Image, ImageDraw, ImageFont, JpegImagePlugin
# from openpyxl.formatting.rule import CellIsRule
# from openpyxl.worksheet.cell_range import CellRange
from pathlib import Path
from django.db import transaction
from django.utils import timezone
from decimal import Decimal
from django.db import models
from django.db.models import NOT_PROVIDED
import numpy as np

TYPE_DEFAULTS = {
    models.CharField: "",
    models.TextField: "",
    models.IntegerField: 0,
    models.FloatField: 0.0,
    models.DecimalField: Decimal("0"),
    models.BooleanField: False,
    models.DateField: date(2099, 12, 31),
}


def safe_date(df, cols):
    for c in cols:
        if c in df.columns:
            df[c] = pd.to_datetime(df[c], errors='coerce')
    return df

def get_style_photo_maps():
    qs = Style_fty.objects.filter(
        season_text__used_bool=True
    ).exclude(
        photo__isnull=True
    ).exclude(
        photo=''
    ).values(
        'style_text',
        'Similar_text',
        'photo'
    )

    style_map = {}
    similar_map = {}

    for row in qs:
        style_map.setdefault(row['style_text'], row['photo'])
        similar_map.setdefault(row['Similar_text'], row['photo'])

    return style_map, similar_map

def read_excel_auto_header(file, column_mapping, max_scan=5, min_match=3):
    """
    自动识别 Header，并统一栏位名称

    Args:
        file: Excel 文件
        column_mapping: 各语言栏位对应标准栏位
        max_scan: 最多扫描前几行
        min_match: 至少匹配几个已知栏位才认为是 Header

    Returns:
        DataFrame
    """
    suffix = Path(file.name).suffix.lower()
    engine = "xlrd" if suffix == ".xls" else "openpyxl"

    preview = pd.read_excel(
        file,
        header=None,
        nrows=max_scan,
        engine=engine,
    )

    aliases = {
        str(k).strip()
        for k in column_mapping.keys()
    }

    for i in range(len(preview)):
        cols = (
            preview.iloc[i]
            .dropna()
            .astype(str)
            .str.strip()
            .tolist()
        )

        matched = len(set(cols) & aliases)

        if matched >= min_match:
            df = pd.read_excel(file, header=i, engine=engine, )

            df.columns = (
                df.columns
                .astype(str)
                .str.strip()
            )

            df.rename(columns=column_mapping, inplace=True)
            print(df)
            return df

    raise ValueError("Cannot detect header row")


def get_type_default(field):
    for field_type, default in TYPE_DEFAULTS.items():
        if isinstance(field, field_type):
            return default() if callable(default) else default
    return NOT_PROVIDED


# from django.core.cache import cache
#
# style_photo_dict = cache.get('style_photo_dict')
#
# if style_photo_dict is None:
#     style_photo_dict = dict(
#         Style_fty.objects.values_list(
#             'style_text',
#             'photo'
#         )
#     )
#     cache.set(
#         'style_photo_dict',
#         style_photo_dict,
#         3600
#     )
def filter_outliers_iqr(data, factor=1.5):
    """
    使用 IQR 邏輯過濾數組中的異常值。

    :param data: 輸入的數字數組 (list, numpy array, or pandas series)
    :param factor: 靈敏度因子，通常為 1.5。數字越大，容忍度越高。
    :return:
        - clean_data: 過濾後的數據
        - lower_bound: 下限
        - upper_bound: 上限
    """
    # 轉換為 numpy 數組並移除 NaN，避免干擾計算
    data = np.array(data)
    data = data[~np.isnan(data)]

    if len(data) == 0:
        return data, None, None

    # 1. 計算第 25 百分位數 (Q1) 和 第 75 百分位數 (Q3)
    q1 = np.percentile(data, 25)
    q3 = np.percentile(data, 75)

    # 2. 計算 IQR
    iqr = q3 - q1

    # 3. 定義邊界
    lower_bound = q1 - (factor * iqr)
    upper_bound = q3 + (factor * iqr)

    # 4. 過濾數據
    clean_data = data[(data >= lower_bound) & (data <= upper_bound)]

    # return clean_data, lower_bound, upper_bound
    return np.mean(cleaned)

    def is_empty(value):

        if value is None:
            return True

        if pd.isna(value):
            return True

        if isinstance(value, str):

            if value.strip() == "":
                return True

            if value.lower() in (
                    "nan",
                    "none",
                    "null",
            ):
                return True

        return False


def is_empty(value):
    if value is None:
        return True

    if pd.isna(value):
        return True

    if isinstance(value, str):

        if value.strip() == "":
            return True

        if value.lower() in (
                "nan",
                "none",
                "null",
        ):
            return True

    return False


def bulk_create_from_dataframe(
        dataframe,
        model,
        batch_size=1000,
        strict=True,
        apply_default=True,
        ignore_extra_columns=True,
        progress=None,
        offset=None,
        grand_total=None,
):
    """
    DataFrame -> Model Objects -> bulk_create()

    Parameters
    ----------
    dataframe : pandas.DataFrame
    model : Django Model
    batch_size : int | None
    strict : bool
        True : 遇到错误立即停止
        False: 跳过错误继续导入
    apply_default : bool
        自动套用 Model default
    ignore_extra_columns : bool
        忽略 DataFrame 多余栏位
    """

    dataframe = dataframe.copy()

    BATCH_SIZE = batch_size or 1000
    batch = []
    total = len(dataframe)
    if offset is None:
        offset = 0

    if grand_total is None:
        grand_total = total

    model_fields = {}

    for field in model._meta.concrete_fields:
        if field.primary_key:
            continue
        if field.auto_created:
            continue
        model_fields[field.attname] = field

    # 整理 DataFrame
    if ignore_extra_columns:
        dataframe = dataframe[
            [
                c
                for c in dataframe.columns
                if c in model_fields
            ]
        ]

    for field_name in model_fields:
        if field_name not in dataframe.columns:
            dataframe[field_name] = None
    # 去掉空格
    dataframe.columns = [str(col).strip() for col in dataframe.columns]
    # 第四步，建立 Model Object。
    # records = dataframe.to_dict("records")

    columns = list(dataframe.columns)

    for excel_row, values in enumerate(dataframe.itertuples(index=False, name=None), start=2):
        row = dict(zip(columns, values))
        kwargs = {}
        for field_name, field in model_fields.items():
            value = row.get(field_name)
            if is_empty(value):
                value = None
            # 第五步
            # Model default
            if value is None and apply_default:
                if field.default is not NOT_PROVIDED:
                    value = field.default() if callable(field.default) else field.default

            # 类型默认值
            if value is None:
                default = get_type_default(field)
                if default is not NOT_PROVIDED:
                    value = default

            # 最后检查
            if value is None and not field.null:
                raise ValueError(
                    f"""
                Model      : {model.__name__}
                Field      : {field.attname}
                Type       : {field.__class__.__name__}
                Verbose    : {field.verbose_name}
                Excel Row  : {excel_row}
                Excel Value: {row.get(field_name)!r}

                Default    : {field.default}
                Null       : {field.null}
                Blank      : {field.blank}
                """
                )

            if value is not None:
                value = field.to_python(value)
            # print(field_name, value, type(value))
            kwargs[field_name] = value

        # STEP 7
        try:
            obj = model(**kwargs)
            # print(obj.plandate_date)
        except Exception as ex:
            if strict:
                raise ValueError(
                    f"""
        Model : {model.__name__}
        Excel Row : {excel_row}
        {ex}        """
                )
            continue

        batch.append(obj)

        if len(batch) >= BATCH_SIZE:
            model.objects.bulk_create(batch)

            done = offset + min(excel_row - 1, total)

            if progress:
                progress.log(
                    f"{model.__name__}: "
                    f"{done:,}/{grand_total:,} "
                    f"({100 * done / grand_total:.1f}%)"
                )
            else:
                print(
                    f"{model.__name__}: "
                    f"{done:,}/{grand_total:,} "
                    f"({100 * done / grand_total:.1f}%)"
                )

            batch.clear()

    if batch:
        model.objects.bulk_create(batch)
        done = offset + total
        if progress:
            progress.log(
                f"{model.__name__}: "
                f"{done:,}/{grand_total:,} "
                f"({100 * done / grand_total:.1f}%)"
            )
        else:
            print(
                f"{model.__name__}: "
                f"{done:,}/{grand_total:,} "
                f"({100 * done / grand_total:.1f}%)"
            )

    return


def remove_timezone_from_df(df):
    """
    檢查 DataFrame 中所有帶有時區的 datetime 欄位，並將其轉換為無時區格式。
    """
    # 1. 找出所有 datetime 類型的欄位
    datetime_cols = df.select_dtypes(include=['datetime64', 'datetimetz']).columns
    print(f"正在移除欄位的時區資訊...")
    for col in datetime_cols:
        # 2. 檢查該欄位是否有時區 (tz is not None)
        if hasattr(df[col].dt, 'tz') and df[col].dt.tz is not None:
            print(f"正在移除欄位 [{col}] 的時區資訊...")
            # 3. 使用 tz_localize(None) 移除時區，這會保留原始時間數值但去掉時區標籤
            df[col] = df[col].dt.tz_localize(None)

    return df


def get_next_sequence_name(business_type, category, prefix_format=None):
    """
    獲取下一個唯一名稱
    prefix_format: 自定義格式化的模板，例如 "{dept}_{date}_{time}_{seq:03d}"
    """
    now = timezone.now()
    today = now.date()

    # 默認格式：部門_日期_時間_序號
    if not prefix_format:
        # prefix_format = "{category}_{date}_{time}_{seq:03d}"
        prefix_format = category.replace('-', '') + "{date}{seq:03d}"

    # 使用事務保證併發安全
    with transaction.atomic():
        # 獲取或創建當天的計數記錄，並鎖定行
        seq_obj, created = FileSequence.objects.select_for_update().get_or_create(
            business_type=business_type,
            category=category,
            date=today
        )

        # 序號遞增
        seq_obj.last_seq += 1
        seq_obj.save()

        # 格式化輸出
        formatted_name = prefix_format.format(
            # category=category,
            date=now.strftime('%Y%m%d'),
            # time=now.strftime('%H%M%S'),
            seq=seq_obj.last_seq
        )

        return formatted_name


# 以下這兩行真的有用嗎？
JpegImagePlugin._getmp = lambda x: None  # 這個很重要，避開一些無法打開的JPG
# 首先要知道openpyxl是使用Pillow来识别图片的
# 谷歌了以后发现，这个png图片，被pillow识别为.mpo文件，而openpyxl处理时不支持
# 而MPO格式的图片和JPEG图片很像
# 可能是Pillow识别格式为JPEG或者Png的时候多加了一个额外的Flag并且标记为MPO
# 所以我们可以在导入任何图片之前，在pillow识别图片之前，加上方的两行代码（我不知道他的意思，JpegImagePlugin是pillow用于处理图片的，应该是不对源图片加任何尾缀处理）。
path = os.getcwd()


def get_real_image_format(path):
    """
    回傳檔案的真實圖片格式（不看副檔名）
    回傳: 'WEBP', 'JPEG', 'PNG', 'GIF' 等，或 None（不是圖片或打開失敗）
    """
    try:
        with Image.open(path) as img:
            return img.format  # Pillow 會根據內容判斷
    except Exception:
        return None


def is_actual_webp(path):
    """根據檔案內容（而非副檔名）判斷是否為 WebP"""
    try:
        with Image.open(path) as img:
            return img.format == 'WEBP'
    except Exception:
        return False


def convert_to_png_if_webp(original_path):
    """
    如果圖片內容是 WebP，自動轉成 PNG 並回傳新路徑
    否則回傳原路徑
    """
    if not os.path.exists(original_path):
        return original_path  # 不存在就直接返回原路徑

    if not is_actual_webp(original_path):
        return original_path  # 不是 WebP，直接用原檔

    # 是 WebP → 轉成 PNG
    try:
        # 產生新檔名，避免覆蓋原檔
        base, _ = os.path.splitext(original_path)
        new_path = f"{base}_converted.png"

        if os.path.exists(new_path):
            return new_path  # 已轉過，直接用

        with Image.open(original_path) as img:
            img.save(new_path, format='PNG', optimize=True)

        print(f"WebP 轉 PNG 完成: {new_path}")
        return new_path

    except Exception as e:
        print(f"轉檔失敗 {original_path}: {e}")
        return original_path  # 失敗就用原檔（避免中斷）


def make_save_path(base_dir, path_parts, filename):
    """
    base_dir:    settings.MEDIA_ROOT
    path_parts:  ['KC', '2025-12-13']
                 或 ['user123', 'projects', '2025', 'data']
                 或甚至只是 ['temp']
    filename:    'A01-xxx.csv'
    """
    # 1. 安全化檔名（防範 ../ 攻擊）
    safe_filename = os.path.basename(filename)

    # 2. 把所有 parts 合併成一個 Path（支援任意層數！）
    save_dir = Path(base_dir)
    for part in path_parts:
        # 每個 part 也做一下簡單清理（去掉空字串、去掉頭尾斜線）
        clean_part = str(part).strip('/\\')
        if clean_part:  # 忽略空字串
            save_dir = save_dir / clean_part

    # 3. 自動建立所有資料夾（不管幾層）
    save_dir.mkdir(parents=True, exist_ok=True)

    # 4. 回傳完整路徑
    return save_dir / safe_filename


def generate_halfyear_month_list(year: int, half: str) -> list:
    """
    根據年份和半年標籤 (1st/2nd)，自動計算並回傳對應的月份範圍列表。

    半年的定義：
    - 1st (第一期): 當年 4 月到 當年 9 月 (例如 2021-1st -> ['202104', '202109'])
    - 2nd (第二期): 當年 10 月到 隔年 3 月 (例如 2021-2nd -> ['202110', '202203'])

    Args:
        year (int): 基礎年份，例如 2021。
        half (str): 半年標籤，必須是 '1st' 或 '2nd' (不區分大小寫)。

    Returns:
        list: 包含起始月份和結束月份字串的列表，例如 ['202104', '202109']。
              如果輸入的 half 標籤無效，則回傳空列表。
    """

    # 將 half 轉換為小寫以便處理
    half_lower = half.lower()

    # if half_lower == '1st':
    #     # 第一期: 當年 4 月到 9 月
    #     start_month = f"{year}04"  # 2021-1st -> 202104
    #     end_month = f"{year}09"  # 2021-1st -> 202109
    #     return [start_month, end_month]
    #
    # elif half_lower == '2nd':
    #     # 第二期: 當年 10 月到 隔年 3 月
    #     next_year = year + 1
    #
    #     start_month = f"{year}10"  # 2021-2nd -> 202110
    #     end_month = f"{next_year}03"  # 2021-2nd -> 202203
    #     return [start_month, end_month]
    if half_lower == '1st':
        return [f"{year}{month:02d}" for month in range(4, 10)]

    elif half_lower == '2nd':
        return [f"{year}{month:02d}" for month in range(10, 13)] + [f"{year + 1}{month:02d}" for month in range(1, 4)]
    else:
        print(f"⚠️ 錯誤：無效的半年標籤 '{half}'。請使用 '1st' 或 '2nd'。")
        return []


# --- 實作您要求的函式：從字串解析並呼叫上面的生成器 ---

def get_month_list_from_halfyear_tag(halfyear_tag: str) -> list:
    """
    接收格式為 "YYYY-Xth" (例如 "2021-1st") 的標籤，並回傳月份列表。
    """
    try:
        # 1. 解析字串，例如 "2021-1st" -> ["2021", "1st"]
        year_str, half_str = halfyear_tag.split('-')

        # 2. 轉換年份為整數
        year = int(year_str)

        # 3. 呼叫自動生成器函式
        return generate_halfyear_month_list(year, half_str)

    except ValueError:
        print(f"⚠️ 錯誤：無法解析半年標籤 '{halfyear_tag}'。請確保格式為 'YYYY-Xth'。")
        return []


def this_mon(today):
    return datetime.datetime.strftime(today, "%Y%m")


def last_mon(today):
    first = today.replace(day=1)
    last_month = first - datetime.timedelta(days=1)
    return last_month.strftime("%Y%m")


def this_monday(today):
    """
    :function: 获取本周周一日期
    :param today:
    :return: 返回周一的日期
    :return_type: string
    """
    today = datetime.datetime.strptime(str(today), "%Y%m%d")
    return datetime.datetime.strftime(today - timedelta(today.weekday()), "%Y%m%d")


def this_sunday(today):
    """
    :function: 获取本周周日日期
    :param today:
    :return: 返回周日日期
    :return_type: string
    """
    today = datetime.datetime.strptime(str(today), "%Y%m%d")
    return datetime.datetime.strftime(today + timedelta(7 - today.weekday() - 1), "%Y%m%d")


def skip_monday(today, n):
    """
    :function: 获取本周周一日期
    :param today:
    :return: 返回周一的日期
    :return_type: string
    """
    today = datetime.datetime.strptime(str(today), "%Y%m%d")
    # return datetime.strftime(today - timedelta(7+today.weekday()), "%Y%m%d")
    return timedelta(n * 7) + today - timedelta(today.weekday())


def skip_sunday(today, n):
    """
    :function: 获取本周周日日期
    :param today:
    :return: 返回周日日期
    :return_type: string
    """
    today = datetime.datetime.strptime(str(today), "%Y%m%d")
    # return datetime.strftime(today + timedelta(7+7 - today.weekday() - 1), "%Y%m%d")
    return timedelta(n * 7) + today + timedelta(7 - today.weekday() - 1)


def extract_text_in_parentheses(text):
    pattern = r"\((.*?)\)"
    matches = re.findall(pattern, text)
    return ",".join(matches)


def add_incremental_number(filepath):
    """
    在原文件名后增加递增的序号，不与现有文件重复。

    Args:
        filepath: 文件的完整路径。
    """
    directory = os.path.dirname(filepath)
    filename = os.path.basename(filepath)
    name, ext = os.path.splitext(filename)

    # 获取现有文件名
    existing_files = os.listdir(directory)

    # 提取现有文件名中的序号
    existing_numbers = []
    for f in existing_files:
        match = re.search(r"\((\d+)\)", f)  # 匹配文件名中的序号（例如：(1)）
        if match:
            existing_numbers.append(int(match.group(1)))

    # 生成新的文件名
    if existing_numbers:
        next_number = max(existing_numbers) + 1
    else:
        next_number = 1
    new_filename = f"{name}({next_number}){ext}"
    new_filepath = os.path.join(directory, new_filename)

    # 检查新文件名是否已存在
    if os.path.exists(new_filepath):
        # 如果已存在，递归调用自身，生成下一个可用的序号
        return add_incremental_number(filepath)
    else:
        # 创建新文件
        with open(new_filepath, 'w') as f:
            f.write("This is a new file.")  # 这里只是一个创建新文件的例子，可以根据实际情况更改。
    return new_filepath


def readFile(filename, chunk_size=512):
    with open(filename, 'rb') as f:
        while True:
            c = f.read(chunk_size)
            if c:
                yield c
            else:
                break


def check_file_exist(filename):
    if image_field is None:
        return True
    return True


def check_image_field_empty(image_field):
    # print(image_field,'aaaaaaaaaaaaaaaaaaaa')
    if image_field is None:
        return True
    return True


def CRD(gac, n):
    # print(gac+datetime.timedelta(days=n),'aaaaaaaaaaaaaaaaaaaaaaaaaaaa')
    return gac + datetime.timedelta(days=n)


def get_faclist(fac):
    myfaclist = []
    if fac == 'ALL':
        myfaclist = Factory.objects.filter(used_bool=True).values_list('name', flat=True)
    elif fac == 'PKI':
        myfaclist = Factory.objects.filter(used_bool=True, belong_text=fac).values_list('name', flat=True)
    elif fac in ['A', 'B', 'C', 'M', 'EAP', 'PKI', 'OM', 'LNN_A']:
        myfaclist = Factory.objects.filter(used_bool=True, name=fac).values_list('name', flat=True)
    else:
        # myfaclist.append[fac]
        myfaclist = fac

    return myfaclist


def df_oneline(df):
    return '\n'.join(df.values)


def ftytext_cal(group):
    if group == 'OM01':
        F = 'D'
    elif group == 'OM02':
        F = 'OM'
    elif group == 'OM03':
        F = '美心'
    elif group == 'OM04':
        F = '恩典'
    else:
        F = '%s' % (group[:1])
    return F


def gethalfyear(mon):
    halfyear = Basedata.objects.filter(myname='HALFYEAR').order_by('-used_bool', '-mydesc').values_list(
        'mydesc')[0][0]
    # 取當月所在的HALFYEAR
    # return halfyear
    return "2023-1st"


def firstdayofweek(mydate):
    mydate_str = datetime.datetime.strftime(mydate, '%G%V')
    return datetime.datetime.strftime(datetime.datetime.strptime(mydate_str + '-1', '%G%V-%u'), '%y%m%d')


def droplevel(df, strfrom, strto):
    df.reset_index(inplace=True)
    df.columns = [''.join(col).strip().replace(strfrom, strto) for col in df.columns.values]

    return df


def build_formatters(dataframe, dec=0):
    for column in dataframe.columns:
        # print(column,dataframe[column].dtype)
        if dataframe[column].dtype in [np.dtype('int64'), np.dtype('float64')]:
            dataframe[column] = dataframe[column].apply(lambda x: format(x, ',.' + str(dec) + 'f'))

    return dataframe
    # return {
    #     column:format
    #     for column, dtype in df.dtypes.items()
    #     if dtype in [ np.dtype('int64'), np.dtype('float64') ]
    # }


def uploadfile_formatters(dataframe):
    for column in dataframe.columns:
        if dataframe[column].dtype in [np.dtype('int64'), np.dtype('float64')]:
            dataframe[column] = dataframe[column].fillna(0)
        if dataframe[column].dtype in [np.dtype('datetime64[ns]'), ]:
            dataframe[column] = dataframe[column].fillna(datetime.date(2099, 12, 31))
    return dataframe


def style2cstyle(s):
    # 應對NIK 出現"-", 調整為第5位才檢查
    # 2024/7/15 改成從"-"後開始處理，保留()內的，即(L) & (O)
    # 2024/9/11 O 不見了
    # print('style2cstyle-old',s)
    match = re.search(r'.*\((.*?)\).*', s)
    if type(s) != 'str':
        s = str(s)
    # 把大寫的改為小寫
    s = s.replace('（', '(').replace('）', ')').replace(' ', '')
    # 先取括號內

    if match:
        s2 = '(' + match.group(1) + ')'
    else:
        s2 = ''

    # 去掉S2
    s = s.replace(s2, '')

    # 因為有了FAN, 所以要再判斷長度，FAN要不要括號內
    if len(s2) > 1:
        s2 = ''

    if '-' in s:
        s1 = s[:s.find("-")] + s2
    else:
        s1 = s + s2

    # print('style2cstyle-new',s1)
    return s1


def fty2fty(s):
    if (len(s) > 0):
        return s.replace('PKI_', '')
        # return s.split('_')[-1]
    else:
        return s


def get_htmltitle(str):
    result = ''
    if str == 'json_po_sch':
        result = '訂單表天表'
    elif str == 'json_fac_fob':
        result = '產值(地)-- 實際產值，小排程，中排程(NIK 套裝有問題）'
    elif str == 'json_fac_sch':
        result = '中排產值'
    elif str == 'json_fac_act':
        result = '小排產值(NIK 套裝有問題）'
    elif str == 'json_fac_output':
        result = '實際和排程產值(NIK 套裝有問題）'
    elif str == 'json_pounplan_sch':
        result = '未排產值(NIK 套裝有問題）'
    elif str == 'json_planed_sch':
        result = '已排產值(NIK 套裝有問題）'
    elif str == 'json_fac_targetqty':
        result = '小排目標(NIK 套裝有問題）'
    elif str == 'json_fac_fobcmt':
        result = '小排目標時均(NIK 套裝有問題）'
    elif str == 'json_fac_Capacity':
        result = '小排Capacity'
    elif str == 'json_plancompare':
        result = '目標比較'

    return result


def dict_diangoChange(df, mydict, iskey):
    print("dict_diangoChange:", type(df))
    assert isinstance(df, pd.DataFrame)
    dictlist = {
        'Polist': {
            '订单类型': 'bulk_text',
            '系列': 'series_text',
            '工廠': 'planfty_text',
            '客戶': 'customer_text',
            '季別': 'sea_text',
            'STYLE': 'style_text',
            '基本款': 'basestyle_text',
            'BUY': 'buy_text',
            '款式加工': 'styletype_text',  # 文件上的類型
            '产品大类': 'prodtype_text',
            'CRD MON': 'crdmon_text',
            '订单数量': 'poqty_int',
            'FOB': 'fob_dec',
            '訂單金額': 'amt_dec',
            '客戶交期': 'crd_date',
            '接单日': 'buy_date',
            '工廠款號': 'ftystyle_text',
            '物料配套期':'material_date',
        },
        'po_prog': {
            '客戶': 'cus_text',
            '季別': 'sea_text',
            'BUY': 'buy_text',
            'STYLE': 'style_text',
            'MPO': 'mpo_text',
            '國別': 'cty_text',
            '色組': 'col_text',
            '尺寸': 'siz_text',
            '最早交期': 'crd1_date',
            '最晚交期': 'crd2_date',
            '訂單數': 'qty_int',
            '排程數': 'plan_int',
            '未排數': 'unplan_int',
            '指令數': 'ord_int',
            '指令欠數': 'unord_int',
            '派工數F': 'prd_f_int',
            '派工數A': 'prd_a_int',
            '派工欠數F': 'unprd_f_int',
            '派工欠數A': 'unprd_a_int',
            'QC數': 'qc_int',
            'QC欠數': 'unqc_int',
            '入倉數': 'ware_int',
            '入倉欠數': 'unware_int',
            '指令未派': 'unprdall_int',
        },
        'po_prog_cal': {
            '客戶': 'cus_text',
            '季別': 'sea_text',
            'BUY': 'buy_text',
            'STYLE': 'style_text',
            '同款': 'Similar_text',
            'MPO': 'mpo_text',
            '交期年月': 'crdmon_text',
            '色組': 'col_text',
            '國別': 'cty_text',
            'CPO': 'cpo_text',
            '最新交期': 'crd_date',
            '出貨方式': 'shipmode_text',
            '客戶PO': 'po_text',
            'PO ITEM': 'poitem_text',
            'PO_ITEM': 'poitem_text',
            '調控分廠': 'ftyname_text',
            '廠區': 'ftyarea_text',
            '訂單數': 'poqty_int',
            '加裁數': 'qty_int',
            '目標分配': 'plan_int',
            '欠數2': 'unplan_int',
            '目標分配金額': 'planamt_float',
            '欠數金額2': 'unplanamt_float',
            '分配完成2': 'planok_text',
            '派工數F': 'prd_f_int',
            '登數分配': 'qc_int',
            '欠數1': 'unqc_int',
            '登數分配金額': 'qcamt_float',
            '欠數金額1': 'unqcamt_float',
            '分配完成1': 'qcok_text',
            'FOB/件(HKD)': 'fob_float',
            'FOB件HKD': 'fob_float',

        },
        'PO_erp': {
            'BUY': 'buy_text',
            'STYLE': 'style_text',
            '客戶': 'customer_text',
            '季別': 'season_text',
            'MPO': 'mpo_text',
            '色組': 'col_text',
            '國別': 'cty_text',
            '出貨方式': 'shipmode_text',
            '交期年月': 'crdmon_text',
            'CPO': 'cpo_text',
            '客戶P.O.': 'pono_text',
            '客戶PO': 'pono_text',
            'PO ITEM': 'poitem_text',
            'PO_ITEM': 'poitem_text',
            'GROUP NAME': 'groupname_text',
            'GroupName': 'groupname_text',
            '加裁數': 'poqty_int',
            '派工量': 'pcqty_int',
            '最新交期': 'pocrd_date',
            'CPO交期': 'cpocrd_date',
            '異動貨期': 'cpocrdr_date',
            '預計出口日': 'export_date',
            'IE': 'ie_dec',
            'FOB': 'fob_dec',
            '尺寸': 'size_text',
            '訂單優先級': 'priority',
            '市場需求日期': 'market_date',
            # 'Buy Group': 'buygroup_text',
            # 'BuyGroup': 'buygroup_text',
            'Doc Type Description': 'buygroup_text',
            'DocTypeDescription': 'buygroup_text',
            'Purchase Group': 'purgroup_text',
            'PurchaseGroup': 'purgroup_text',
            '幣別': 'cur_text',
            '訂單數': 'opoqty_int',
            'amt_dec': 'amt_dec',
            '下單日': 'buy_date',

            '工廠款號': 'ftystyle_text',
            '時控廠區': 'ftyarea_text',
            '調控分廠': 'ftyname_text',
            '同款': 'Similar_text',
            '調控基本款': 'basestyle_text',
            '加工類型': 'proctype_text',
            '鬆布天數': 'fabric_int',
            '前置編號': 'schcode_text',
            '訂單備註說明':'podesc_text',
            '中文品名':'styledesc_text',

        },
        'VIEW_PO_prog': {
            'cpo_text': 'CPO',
            'col_text': '色組',
            'poitem_text': 'PO ITEM',
            'size_text': '尺寸',
            'prog_text': '項目',
            'prog_int': '完成數',
        },
        'Plan_erp': {
            '季別': 'season_text',
            '計劃號': 'plangroupno_text',
            '分段號': 'plancolno_text',
            '組別': 'group_text',
            'STYLE': 'style_text',
            'MPO': 'mpo_text',
            '色組': 'col_text',
            '客戶': 'customer_text',
            'BUY': 'buy_text',
            '目標日期': 'plandate_date',
            '目標數量': 'planqty_int',
            '最新交期': 'plancrd_date',
            '月份': 'planmon_text',
            '分廠': 'ftytext_text',
            'FOB/件(HKD)': 'fob_dec',
            'CMT/件(HKD)': 'cmt_dec',
            'FOB金額(HKD)': 'amt_dec',
            'CMT金額(HKD)': 'cmtamt_dec',
            'FOB件HKD': 'fob_dec',  # from erp
            'CMT件HKD': 'cmt_dec',
            'FOB金額HKD': 'amt_dec',
            'CMT金額HKD': 'cmtamt_dec',
            '工廠款號': 'ftystyle_text',
            '調控分廠': 'ftyname_text',
            '廠區': 'ftyarea_text',
            '同款': 'Similar_text',
            '加工類型': 'proctype_text',
            '鬆布天數': 'fabric_int',
            '前置編號': 'schcode_text',
            '件數配比': 'sizelist_text',
            'CPO': 'cpo_text',
            '領料單號': 'jobno_text',

        },
        'daily3': {
            '組別': 'group_text',
            '分廠': 'fty_text',
            '登數日期': 'prod_date',
            'STYLE': 'style_text',
            '客戶': 'CSTNAME',
            '季別': 'season_text',
            # 'STYLE': 'erpstyle_text',
            # 'cSTYLE': 'style_text',
            'QC數量': 'qty_int',
            '總工時': 'hour_int',
            'FOB總計': 'fob_float',
            'CMT總計': 'cmt_float',
            '生产月': 'pmon_str',
            'MPO': 'mpo_text',
            '出勤': 'sewingworker_int',
            '工時': 'dayhour_float',
            '車工IE達成率': 'wkierate_float',
            'IE車工': 'wkie_float',
            '車工出勤人工時': 'wkhour_float',
            '工廠款號': 'ftystyle_text',
            '調控同款': 'Similar_text',

        },
        'Fcs_Dialy': {
            '班組': 'group_text',
            '款號': 'style_text',
            '同款': 'Similar_text',
            'BUY': 'buy_text',
            'MPO': 'mpo_text',
            '客戶': 'customer_text',
            '季節': 'season_text',
            '目標日期': 'prod_date',
            '目標數': 'qty_int',
            '日均產量': 'dailyqty_int',
            '最新交期': 'pocrd_date',
            '工廠': 'fty_text',
            '生產月': 'pmon_str',
            '報價單價': 'fob_float',
            'IE': 'ie_float',
            '金額': 'fobamt_float',
            '總IE': 'ieamt_float',
            '天數': 'lt_decimal',
            'planno1_int': 'planno1_int',
            'planno2_int': 'planno2_int',
        },
        'Style_fty': {
            '季別': 'season_text_id',
            '工廠': 'factoryname_text_id',
            '客戶': 'customer_text_id',
            '款式大类': 'style_type_text_id',
            'STYLE': 'style_text',
            '同款': 'Similar_text',
            '系列': 'series_text',
        },
        'Style_fty_ERP': {
            '季別': 'season_text',
            '分廠': 'factoryname_text',
            '廠區': 'ftyarea_text',
            '客戶': 'customer_text',
            'ItemGroup': 'style_type_text',
            'STYLE': 'style_text',
            '工廠款號': 'ftystyle_text',
            '基本款': 'basestyle_text',
            '同款': 'Similar_text',
            '加工類型': 'proctype_text',
            '鬆布天數': 'fabric_int',
            '前置編號': 'schcode_text',
            '充絨口數': 'downport_int',
            '單頭機IE': 'dosoie_int',
        },
        'Style_lt': {
            'Season': 'season_text_id',
            'Style #': 'style_text',
            'Longest Fabric/ Yarn Leadtime': 'LongestFabric_int',
            'Fabric/ Yarn Transit Time': 'TransitTime_int',
            'TOTAL PROCURE-MENT LEADTIME': 'Lt_int',
            'Vendor': 'Longvendor_itext',
            'Item': 'Longitem_text',
            'Vendor': 'Mainvendor_text',
            'Item': 'Mainitem_text',
        },
        'Material_status': {
            'BUY': 'buy_text',
            'STYLE': 'style_text',
            'MPO': 'mpo_text',
            'MPO件數': 'poqty_int',
            '主料最晚貨期': 'lastpi_date',
            'F': 'MaterialF_text',
            'A': 'MaterialA_text',
            '未到廠': 'Material_ship',
            '到廠': 'Material_fac',

        },
        'Notes_payable': {
            '倉入到廠日期': 'warein_date',
            'BUY': 'buy_text',
            'STYLE': 'style_text',
            '採購單號': 'ponum_text',
            'MPO': 'mpo_text',
            '色號': 'color_text',
            '廠商名稱': 'vendor_text',
            '船班代號': 'shipno_text',
            '收貨日期': 'delivery_date',
            '料號': 'item_text',
            '本次驗收量': 'qty_int',
        },
        'UNPLAN': {
            '上線日': 'prodbegin_text',
            '下線日': 'prodend_text',
            '班組': 'group_text',
            '款號': 'style_text',
            'BUY': 'buy_text',
            '客戶': 'customer_text',
            '季別': 'season_text',
            '交期年月': 'crdmon_text',
            '最新交期': 'pocrd_date',
            '未排件数': 'unplanqty_int',
            '目標數': 'dailyqty_int',
            '天數': 'lt_text',
            '效率': 'ierate_float',
            '件數': 'poqty_int',
            '已排數量': 'planqty_int',
            '工廠': 'fty_text',
            'MPO': 'mpo_text',
            '同款': 'Similar_text',
            '標准到廠期': 'Material_date',
            '預計到廠期': 'MaterialPO_date',
            '未排FOB': 'upplanamt_float',
            '訂單FOB': 'fobamt_float',
            'FOBUNIT': 'fob_float',
        },
        'Material_set': {
            '客戶': 'customer_text',
            '季別': 'season_text',
            'STYLE': 'style_text',
            'BUY': 'buy_text',
            'MPO': 'mpo_text',
            '下單日': 'buy_date',
            '分廠': 'fty_text',
            '最早班別': 'group_text',
            '訂單數': 'poqty_int',
            '最早上線日': 'prod_date',
            '分批': 'FMaterial_sep',
            'F預計最晚到廠': 'FMaterial_date',
            'F預計最晚廠商': 'FLongvendor_itext',
            'F預計最晚料號': 'FLongitem_text',
            '主布廠商': 'FMainvendor_text',
            '主布料號': 'FMainitem_text',
            'A預計最晚到廠': 'AMaterial_date',
            'A預計最晚廠商': 'ALongvendor_itext',
            'A預計最晚料號': 'ALongitem_text',
            'P預計最晚到廠': 'PMaterial_date',
            'P預計最晚廠商': 'PLongvendor_itext',
            'P預計最晚料號': 'PLongitem_text',
            '配套天數-主料': 'Fpredays_int',
            '配套天數-副料': 'Apredays_int',
            '配套天數-包裝': 'Ppredays_int',
            # '備注': 'Material_text',

        },
        'Material_detail': {
            '狀態': 'shipstatus_text',
            'STYLE': 'style_text',
            '結案': 'closed_int',
            '狀態說明': 'shipstatusmemo_text',
            'BUY': 'buy_text',
            'MPO': 'mpo_text',
            '採購量': 'pcqty_int',
            '點收量': 'shipedqty_int',
            '倉入量': 'wareqty_int',
            '料別': 'materialtype_text',
            '客戶': 'customer_text',
            '季別': 'season_text',
            '廠商': 'verdor_text',
            '廠商名稱': 'verdorname_text',
            '採購單號': 'pcpo_text',
            '料號': 'materialno_text',
            '色號': 'col_text',
            '單位': 'unit_text',
            '採購日期': 'pc_date',
            '需求日期': 'rq_date',
            '廠商確認交期': 'pi_date',
            '遲期交期 ': 'delay_date',
            '最新需求': 'reqestqty_int',
            '採購MIN': 'pcmin_int',
            '合計採購量': 'pctotalqty_int',
            '點收欠數': 'balanceqty_int',
            '抵扣在途': 'dq_pc_int',
            '抵扣存倉': 'dq_ware_int',
            '船班': 'shipno_text',
            '預計船班': 'planshipno_text',
            '本次點收量': 'curshipqty_int',
            '免費': 'free_int',
            '倉入日期': 'warein_date',
            '本次倉入量': 'cuwareinqty_int',
            '港口': 'shipport_int',
            '計算到廠日': 'planatc_date',
            'ETC': 'etc_date',
            '異動ETC': 'actetc_date',
            'ETD': 'etc_date',
            '異動ETD': 'actetc_date',
            'ETA': 'eta_date',
            '異動ETA': 'acteta_date',
            'ATC': 'atc_date',
            '異動ATC': 'actatc_date',

        },
        'PROC_prog': {
            'MPO': 'mpo_text',
            '色組': 'col_text',
            '尺寸': 'siz_text',
            '分廠': 'fty_text',
            '組別': 'group_text',
            '大段代號': 'pro_text',
            '生產數量': 'qty_int',
            '生產日期': 'prod_date',
            'STYLE': 'style_text',
            '生產命令車縫組': 'ORDgroup_text',

        },
        'work_order': {
            '客戶': 'customer_text',
            '季別': 'season_text',
            '分廠': 'ftyname_text',
            '車縫組別': 'group_text',
            'STYLE': 'style_text',
            'MPO': 'mpo_text',
            'BUY': 'buy_text',
            '領料單號': 'work_order_no',
            'CPO': 'cpo_text',
            '色組': 'col_text',
            '色組名稱': 'colname_text',
            '尺寸': 'size_text',
            '投產量': 'orderqty_int',
            '預計上線': 'planstart_date',
            '預計下線': 'planend_date',
            '領料日期': 'material_date',
            '投產日期': 'plandate_date',
            '上衣褲套': 'top_or_bottom_text',
            '排程數': 'planqty_int',
            'QC數': 'qcqty_int',
            '入倉數': 'goodqty_int',
            '建檔日': 'created_date',
        },
    }

    # 要增加判斷是否存在此欄位,如果是空記錄也給換,不知道哪裏有影響
    # 先都給加
    if len(df) > 0:
        col = []
        if iskey:
            # df = df[dictlist[mydict].keys()]
            for name in dictlist[mydict]:
                if name in df.columns:
                    df.rename(columns={name: dictlist[mydict][name]}, inplace=True)
                    col.append(dictlist[mydict][name])
        else:
            # df = df[dictlist[mydict].values()]
            for name in dictlist[mydict]:
                if dictlist[mydict][name] in df.columns:
                    df.rename(columns={dictlist[mydict][name]: name}, inplace=True)
                    col.append(name)
        df = df[col]
    else:
        col = []
        if iskey:
            # df = df[dictlist[mydict].keys()]
            for name in dictlist[mydict]:
                if name in df.columns:
                    df.rename(columns={name: dictlist[mydict][name]}, inplace=True)
                    col.append(dictlist[mydict][name])
        else:
            # df = df[dictlist[mydict].values()]
            for name in dictlist[mydict]:
                if dictlist[mydict][name] in df.columns:
                    df.rename(columns={dictlist[mydict][name]: name}, inplace=True)
                    col.append(name)
        df = df[col]

    return df


def parse_size_quantity_string(input_string):
    """
    解析包含 "SIZE/數量,SIZE/數量,..." 格式的字符串，提取出每個 SIZE 對應的數量。
  
    Args:
      input_string: 要解析的字符串。
  
    Returns:
      一個字典，鍵是 SIZE，值是數量（整數）。如果解析失敗，則返回 None。
      例如: {'3XL': 6, 'S': 22, 'M': 39, 'L': 53, 'XL': 38, '2XL': 21}
    """
    try:
        items = input_string.split(',')
        result = {}
        for item in items:
            parts = item.strip().split('/')
            if len(parts) == 2:
                size = parts[0].strip().upper()
                quantity_str = parts[1].strip()
                if quantity_str.isdigit():
                    quantity = int(quantity_str)
                    result[size] = quantity
                else:
                    print(f"警告: 數量 '{quantity_str}' 不是有效的數字，已忽略項目 '{item}'。")
            elif item.strip():  # 忽略空字符串
                print(f"警告: 格式不正確的項目 '{item}'，應為 'SIZE/數量' 格式，已忽略。")
        return result
    except Exception as e:
        print(f"解析字符串時發生錯誤: {e}")
        return None


def get_factory(df, season, style, buy, *args):  # add factory name:factory_text, fcs 会使用，实际单不使用，配合更新表
    df_stylefty = pd.DataFrame.from_records(
        Style_fty.objects.all().values('season_text', 'style_text', 'factoryname_text', *args))  # args 是要返回的字段

    df_stylefty.rename(columns={"season_text": season, "style_text": style}, inplace=True)

    if season == '':
        df = pd.merge(df, df_stylefty, on=[style], how='left')
    else:
        df = pd.merge(df, df_stylefty, on=[season, style], how='left')

    df["factoryname_text"] = df["factoryname_text"].fillna('TBA')  # factoryname_text 是網頁的
    return df


def get_erpfactory(df, season, style, buy, *args):  # add factory name:factory_text, fcs 会使用，实际单不使用，配合更新表
    # MPO + 色组 + 国家 + CRD + 出货方式
    df_stylefty = pd.DataFrame.from_records(
        Style_fty.objects.all().values('season_text', 'style_text', 'factoryname_text', *args))  # args 是要返回的字段

    df_stylefty.rename(columns={"season_text": season, "style_text": style}, inplace=True)

    df = pd.merge(df, df_stylefty, on=[season, style], how='left')
    df["factoryname_text"].fillna('TBA', inplace=True)  # factoryname_text 是網頁的

    df_buyfty = pd.DataFrame.from_records(
        BUY_fty.objects.all().values('season_text', 'style_text', 'BUY_text', 'factoryname_text'))
    df_buyfty.rename(
        columns={"season_text": season, "style_text": style, 'BUY_text': buy, "factoryname_text": "SPfactory"},
        inplace=True)

    df = pd.merge(df, df_buyfty, on=[season, style, buy, ], how='left', )
    df['SPfactory'].fillna('DEFAULT', inplace=True)
    df['factoryname_text'] = df.apply(
        lambda s: s['SPfactory'] if s['SPfactory'] != 'DEFAULT' else s['factoryname_text'], axis=1)
    df.drop('SPfactory', axis=1, inplace=True)

    # df[df['SPfactory']!='DEFAULT']['factoryname_text']=df['SPfactory']
    # writer = pd.ExcelWriter('d:\\1.xlsx', engine='openpyxl')
    # df.to_excel(writer, sheet_name='PLAN', index=True)
    # writer.close()
    return df


# def daily3_format(upfilename):
def daily3_format(df):
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, skipfooter=1, converters={'STYLE': str})
    # df = df[['登數日期', '組別', '分廠', 'STYLE', '總工時', 'QC數量', 'CMT車縫', 'FOB總計', '昨日人均時CMT', 'MPO', '出勤', '工時']]
    # df['CMT總計'] = df['QC數量'] * df['CMT車縫']
    df = df[
        ['登數日期', '組別', '廠區', '分廠', 'STYLE', '總工時', 'QC數量', 'CMT總計', 'FOB總計', 'MPO', '出勤', '工時',
         'IE車工', '車工出勤人工時',            '客戶',
            '季別',
         '工廠款號',
         '調控同款']]
    # df = df[['登數日期', '組別', '分廠', 'cSTYLE', '總工時', 'QC數量', 'CMT總計', 'FOB總計', 'MPO', '出勤', '工時']]

    df['生产月'] = df['登數日期'].apply(lambda s: s.strftime('%Y%m'))
    df['STYLE'] = df['STYLE'].fillna('--', )
    df['STYLE'].astype(str)

    # 先把工廠款號代替，有時間再來改
    df['STYLE'] = df['工廠款號']
    # df['STYLE'] = df['STYLE'].apply(lambda s: style2cstyle(s))
    # df['cSTYLE'].fillna('--', inplace=True)
    # df['cSTYLE'].astype(str)
    # df['cSTYLE'] = df['cSTYLE'].apply(lambda s: style2cstyle(s))
    # df.rename(columns={'cSTYLE': 'STYLE'}, inplace=True)

    # df['cSTYLE'] = df['STYLE'].apply(lambda s: s.replace(' ', '').split('-').pop(0))
    # df['cSTYLE'] = df['STYLE']
    # print('daily3_format',df)
    # df['cSTYLE'].fillna(df['STYLE'], inplace=True)
    df['登數日期'] = df['登數日期'].map(lambda t: t.date())
    df['調控同款'] = (df['調控同款'].replace('', pd.NA).fillna(df['工廠款號']))
    # 從2025.10 起，已經增加了一個叫廠區的欄位，還未修好好，先用LNN-A
    df['分廠'] = df['分廠'].fillna('TBA')
    df['廠區'] = df['廠區'].fillna('TBA')
    df['分廠'] = df['廠區'] + '_' + df['分廠']
    df['分廠'] = df['分廠'].apply(lambda s: fty2fty(s))

    df['MPO'] = df['MPO'].fillna('')
    # df['客戶'] = df['MPO'].apply(lambda s: s[1:4] if len(s) > 0 else 'NONE')
    # qty['id']=1

    df = df.fillna(0)
    # qty = df[['生产月', '登數日期', '組別', '分廠', 'STYLE', '總工時', 'QC數量', 'FOB總計', 'CMT總計', 'MPO']]

    df = dict_diangoChange(df, 'daily3', True)
    # print(df)
    return df


def Notes_payable_format(df):  # 收貨日期不是日期格式，需要轉換
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, skipfooter=1, converters={'STYLE': str})
    # df.drop([len(df) - 1], inplace=True)
    df['收貨日期'] = df['收貨日期'].apply(lambda s: datetime.datetime.strptime(s, '%Y/%m/%d').date())
    # df['倉入到廠日期']=df['倉入到廠日期'].apply(lambda s: datetime.datetime.strptime(s,'%Y/%m/%d').date())
    df = df.fillna('-')

    df.info()
    df = pd.pivot_table(df, index=['船班代號', '採購單號', 'BUY', 'STYLE', 'MPO', '色號', '廠商名稱', '收貨日期',
                                   '倉入到廠日期', '料號'],
                        values=['本次驗收量'],
                        aggfunc={'本次驗收量': np.sum}, fill_value=0)
    df.reset_index(inplace=True)
    df.columns = [''.join(col).strip().replace('sum', '') for col in df.columns.values]  # 總目標數

    # df[['收貨日期']] = df[['收貨日期']].astype(object).where(df[['收貨日期']].notnull(), None)

    # print(df.head())
    df = df[['倉入到廠日期', '船班代號', '採購單號', 'BUY', 'STYLE', 'MPO', '色號', '廠商名稱', '收貨日期', '料號',
             '本次驗收量']]

    df = dict_diangoChange(df, 'Notes_payable', True)
    return df


def po_prog_format(df):
    # pop() 最後一個， pop(0) 第一個
    # split('.',1) 第一個split, "this is string example....wow!!!"=> 'th', 's is string example....wow!!!'
    # split('w')   'this is string example....', 'o', '!!!'
    # dtypes = {'STYLE': str, '色組': str}
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
    #                    keep_default_na=False)

    # df['cSTYLE'] = df['STYLE'].apply(lambda s: s.replace(' ','').split('-').pop(0))
    # df = df.fillna(0)
    df = dict_diangoChange(df, 'po_prog', True)
    return df


def style_fty_erpformat(df):
    print(f'style_fty_erpformat')

    df = dict_diangoChange(df, 'Style_fty_ERP', True)
    df['Similar_text'] = df['Similar_text'].fillna('')
    df['basestyle_text'] = df['basestyle_text'].fillna(df['Similar_text'])
    mask = df['ftyarea_text'] != 'PKI'
    df.loc[mask, 'factoryname_text'] = (
            df.loc[mask, 'ftyarea_text'] + '_' + df.loc[mask, 'factoryname_text'])
    # df['downport_int'] =  df['downport_int'].fillna(0)
    # df['fabric_int'] = df['fabric_int'].fillna(0)
    # df['dosoie_int'] = df['dosoie_int'].fillna(0)
    # print(df[df['style_text']=='NF0A5GGG-B'])
    return df


def PROC_prog_format(df):
    # dtypes = {'MPO': str, '色組': str}
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
    #                    keep_default_na=False)
    df = df.fillna(0)
    df = dict_diangoChange(df, 'PROC_prog', True)
    return df


def po_prog_calformat(df):
    # dtypes = {'STYLE': str, '色組': str}
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1,
    #                    converters={'PO ITEM': str})
    df['派工數F'] = df['派工數F'].fillna(0)
    df['訂單數'] = df['訂單數'].fillna(0)
    df['調控分廠'] = df['調控分廠'].fillna('TBA')
    df['廠區'] = df['調控分廠'].str.split('_').str[0]
    df['調控分廠'] = df['調控分廠'].apply(lambda s: fty2fty(s))
    df = df[~(df['MPO'].str.endswith(('P', 'T', 'Q')))]

    df = df.fillna(0)
    df = dict_diangoChange(df, 'po_prog_cal', True)
    return df


def Material_set_format(df):
    # dtypes = {'STYLE': str, '色組': str, }
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=1)
    # 最早上線日
    df['最早上線日'] = pd.to_datetime(df['最早上線日'], errors='coerce')
    df['最早上線日'] = df['最早上線日'].fillna(pd.Timestamp('2099-12-31'))

    df['下單日'] = pd.to_datetime(df['下單日'], errors='coerce')
    df['F預計最晚到廠'] = pd.to_datetime(df['F預計最晚到廠'], errors='coerce')
    df['F預計最晚到廠'] = df['F預計最晚到廠'].fillna(df['下單日'] + timedelta(days=90))

    # df['A預計最晚到廠'] = pd.to_datetime(df['A預計最晚到廠'], errors='coerce')
    # df['A預計最晚到廠'] = df['A預計最晚到廠'].fillna(pd.Timestamp('2099-12-31'))
    # df['P預計最晚到廠'] = pd.to_datetime(df['P預計最晚到廠'], errors='coerce')
    # df['P預計最晚到廠'] = df['P預計最晚到廠'].fillna(pd.Timestamp('2099-12-31'))

    # df['配套天數-主料'] = df['配套天數-主料'].fillna(0)
    # df['配套天數-副料'] = df['配套天數-副料'].fillna(0)
    # df['配套天數-包裝'] = df['配套天數-包裝'].fillna(0)
    # df['分廠'] = df['分廠'].fillna('TBA')
    # df['分廠'] = df['分廠'].apply(lambda s: fty2fty(s))
    # df['配套天數-主料'].apply(lambda x: 0 if str(x).isspace() else int(x))
    df = df.fillna('')
    df = dict_diangoChange(df, 'Material_set', True)
    return df


def Material_detail_format(df):
    # dtypes = {'STYLE': str, '色組': str, }
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, index_col=None, dtype=dtypes, skipfooter=0)

    # df['最早上線日'].fillna(datetime.date(2099, 12, 31), inplace=True)
    # df['F預計最晚到廠'].fillna(datetime.date(2099, 12, 31), inplace=True)
    # df['A預計最晚到廠'].fillna(datetime.date(2099, 12, 31), inplace=True)
    # df['P預計最晚到廠'].fillna(datetime.date(2099, 12, 31), inplace=True)
    #
    # df['配套天數-主料'].fillna(0, inplace=True)
    # df['配套天數-副料'].fillna(0, inplace=True)
    # df['配套天數-包裝'].fillna(0, inplace=True)
    # df['配套天數-主料'].apply(lambda x: 0 if str(x).isspace() else int(x))
    df = uploadfile_formatters(df)
    df = dict_diangoChange(df, 'Material_detail', True)
    return df


def PO_erp_format(df):
    print(f'PO_erp_format......')
    assert isinstance(df, pd.DataFrame)
    mask = (
            ~df['BUY'].str.contains('YP', na=False)
            &
            ~df['MPO'].str.endswith(('P', 'T', 'Q'), na=False)
    )

    df = df.loc[mask].copy()
    df['最新交期'] = pd.to_datetime(df['最新交期'])
    # 2. 字串處理優化 (使用向量化 .str 方法取代 lambda)
    if df['STYLE'].dtype != 'object':
        df['STYLE'] = df['STYLE'].astype(str)
    # 直接取第一個 '-' 之前的字串，效率比 apply(split) 高得多
    df['cSTYLE'] = (
        df['STYLE']
        .str.replace(' ', '', regex=False)
        .str.partition('-')[0]
    )

    # 3. 條件運算優化 (使用 np.where 取代 apply axis=1)
    # 這是性能提升最明顯的地方
    mask = df['客戶'].isin(['NIK', 'FAN'])
    df['加裁數'] = np.where(mask, df['加裁數'], df['訂單數'])

    # 4. 數值與日期填補優化 (鏈式填充與向量化賦值)
    df['amt_dec'] = df['FOB'] * df['加裁數']

    # 批量填充缺失值 (利用 .fillna 取代重複寫四次)
    fill_cols = ['預計出口日', '異動貨期', '市場需求日期']
    for col in fill_cols:
        df[col] = df[col].where(df[col].notna(), df['最新交期'])

    # 特殊日期與預設值
    df['下單日'] = df['下單日'].fillna(datetime.date(2099, 12, 31))

    # 5. 廠區與編號邏輯
    df['調控分廠'] = df['調控分廠'].fillna('TBA')
    # 使用 .str.split().str[0] 向量化操作
    df['時控廠區'] = df['調控分廠'].str.partition('_')[0]
    # 這裡如果是自定義函數 fty2fty，保留 map 即可，比 apply 快
    df['調控分廠'] = df['調控分廠'].map(fty2fty)

    df['工廠款號'] = df['工廠款號'].fillna(df['STYLE'])
    df['前置編號'] = 'T4'

    # 6. 時間格式化優化 (使用 .dt 訪問器)
    # 假設最新交期已經是 datetime 格式，若是字串請先 pd.to_datetime
    df['交期年月'] = df['最新交期'].dt.strftime('%Y%m')
    df['色組'] = df['色組'].str[:20]
    # 最後的全域填補 (謹慎使用，建議指定數值欄位)
    # df = df.fillna(0)
    df = dict_diangoChange(df, 'PO_erp', True)
    # print(df.loc[df['podesc_text'].fillna('').str.strip().ne(''), 'podesc_text'])
    return df


def Plan_erp_format(df):
    print('Plan_erp_format.....')
    # pop() 最後一個， pop(0) 第一個
    # split('.',1) 第一個split, "this is string example....wow!!!"=> 'th', 's is string example....wow!!!'
    # split('w')   'this is string example....', 'o', '!!!'
    # dtypes = {'STYLE': str, 'PO ITEM': str, '色組': str}
    # df = pd.read_excel(upfilename, sheet_name=0, header=0, dtype=dtypes, index_col=None,
    #                    skipfooter=1, )  # keep_default_na=False
    # df['STYLE'] = df['STYLE'].apply(lambda s: style2cstyle(s))

    df['計劃號'] = df['計劃號'].fillna('')
    df['異動貨期'] = df['異動貨期'].fillna(df['最新交期'])
    df['調控分廠'] = df['調控分廠'].fillna('TBA')
    df['調控分廠'] = df['調控分廠'].apply(lambda s: fty2fty(s))
    df['計劃號'] = df['計劃號'].apply(lambda s: s[:12])
    # 12/31 可以直接取了

    # df['工廠款號'] = df['STYLE'].apply(lambda s: style2cstyle(s))
    # df['分廠']=df['分廠'].apply(lambda s: 'OM5' if s=='LA' else s)
    df['前置編號'] = df['前置編號'].fillna('T4')
    df['前置編號'] = 'T4'
    style_qs = Style_fty.objects.filter(season_text__used_bool=True).values('style_text',
                                                                            'Similar_text')

    similar_map = {x['style_text']: x['Similar_text'] for x in style_qs}
    # print(similar_map)
    df['同款'] = df['工廠款號'].map(similar_map).fillna(df['工廠款號'])
    df = df.fillna(0)
    # df['planmon_text'] = df['目標日期'].apply(lambda s: s.strftime('%Y%m'))
    # df['ftytext_text'] = df['組別'].apply(lambda s: s[:1])
    # df['ftytext_text'] = df['組別'].apply(lambda s: ftytext_cal(s))
    df = dict_diangoChange(df, 'Plan_erp', True)
    return df


def work_order_format(df):
    print('work_order_format')
    df['建檔日'] = df['建檔日'].dt.date
    df['預計上線'] = df['預計上線'].fillna(datetime.date(2099, 12, 31))
    df['預計下線'] = df['預計下線'].fillna(datetime.date(2099, 12, 31))
    df['投產日期'] = df['投產日期'].fillna(datetime.date(2099, 12, 31))
    df = df.fillna(0)
    df = dict_diangoChange(df, 'work_order', True)
    return df


# 用於更新之前的資料
# UPDATE pki_plan_erp
# SET
#     ftytext_text =
#     left(group_text, 1),
#     planmon_text = DATE_FORMAT(plandate_date, '%Y%m');
#
# select distinct planmon_text from pki_plan_erp

def Polist_format(data, filename):
    data = data[(data['數據來源'] == 'FCS') & ((data['生產工廠'] == 'PKI') | (data['生產工廠'] == 'ELA'))]  # 不包括IEN
    data['文件廠區'] = data['調控分廠']
    data['文件廠區'] = data['文件廠區'].fillna('TBA')
    data['文件廠區'] = data['文件廠區'].apply(lambda s: fty2fty(s))
    data.rename(columns={'數據來源': '订单类型'}, inplace=True)
    data.rename(columns={'生產工廠': '工廠'}, inplace=True)  # 這個已經沒有意義，用來裝分廠，但還要要把生產工廠去掉
    data['erp_STYLE'] = data['STYLE']  # 加多一個erp_STYLE, 用於匯入
    # 01.02
    data['STYLE'] = data['工廠款號']
    data['STYLE'] = data['STYLE'].fillna(data['STYLE'])
    data.rename(columns={'工廠款式類型': '文件款式類型'}, inplace=True)  # 改成大類，為了找廠區而已
    data.rename(columns={'走貨年月': 'CRD MON'}, inplace=True)
    data.rename(columns={'走貨日': '客戶交期'}, inplace=True)
    data.rename(columns={'加裁數': '订单数量'}, inplace=True)
    data.rename(columns={'單價(USD)': 'FOB'}, inplace=True)
    data.rename(columns={'單價USD': 'FOB'}, inplace=True)  # 數據庫
    data.rename(columns={'金額(HKD)': '訂單金額'}, inplace=True)
    data.rename(columns={'金額HKD': '訂單金額'}, inplace=True)  # 數據庫
    data.rename(columns={'下單日': '接单日'}, inplace=True)
    data.rename(columns={'走貨年月': 'CRD MON'}, inplace=True)
    data.rename(columns={'走貨日': '客戶交期'}, inplace=True)
    data.rename(columns={'同款': '文件同款'}, inplace=True)

    style_qs = Style_fty.objects.filter(season_text__used_bool=True).values('season_text',
                                                                            'style_text',
                                                                            'style_type_text__name',
                                                                            'series_text',
                                                                            'proctype_text', )

    style_dict = {
        (row['season_text'], row['style_text']): (row['style_type_text__name'], row['series_text'],
                                                  row['proctype_text'],) for row in style_qs}

    style_keys = list(zip(data['季別'], data['STYLE']))
    style_info = [style_dict.get(key, (None, None, None)) for key in style_keys]
    data[['style_type', 'series_text', 'proctype_text']] = pd.DataFrame(style_info,
                                                                        index=data.index, )
    print('rename ok')
    # 這裏給出了最終要上傳的，再加一個調控分廠,同款，款式，系列不取ERP
    # data = get_factory(data, '季別', 'STYLE', 'BUY', 'Similar_text', 'style_type_text', 'series_text',
    #     'proctype_text', 'basestyle_text')
    # print('get factory ok')

    data.drop('系列', axis=1, inplace=True)
    data.rename(columns={'series_text': '系列'}, inplace=True)
    data.rename(columns={'proctype_text': '款式加工'}, inplace=True)

    data['工廠'] = data['文件廠區']
    data['工廠'] = data['工廠'].fillna('TBA')
    # 將文件廠區重新給回OM,工廠(planfty_text)是要上傳的,這裏先存檔不一樣的廠區，工廠只取4位
    data['工廠'] = data.apply(lambda s: s['文件廠區'] if s['文件廠區'].startswith('OM') else s['工廠'], axis=1)
    data.rename(columns={'文件款式類型': '产品大类'}, inplace=True)  # 改成大類，為了找廠區而已
    data.drop('文件廠區', axis=1, inplace=True)  # 刪除這個欄位，dict_diangoChange
    data.drop('erp_STYLE', axis=1, inplace=True)  # 刪除這個欄位，dict_diangoChange
    data = dict_diangoChange(data, 'Polist', True)
    print(data[data['style_text']=='IZ1572'])
    # 如果沒有找到廠區檔，會出現NONE
    data['prodtype_text'] = data['prodtype_text'].fillna('TBA')
    return data


def Gen_plan_xls(monlist, holidaylist):
    try:
        return True
    except:
        return False


def get_choices(s):
    c = Basedata.objects.filter(myname=s)
    if c.exists():
        choices = [(x.mydesc, x.mydesc) for x in c]
    else:
        choices = (
            ('找管理员', '找管理员'),
        )
    return choices


def get_choicesfield(model, field):
    choices = []
    for k in model.objects.order_by(field).values_list(field).distinct():
        choices.append((k[0], k[0]))

    return choices


def formatdate(df):
    for column in df.columns:
        if is_datetime(df[column]):
            df[column] = df[column].dt.date
    return df


def formulaplan(df, firstday, isplan):
    group = ''
    for index, row in df.iterrows():
        # if (group != row['班組']) & isplan:
        #     group = row['班組']
        #     df.loc[index, ['上線日', '下線日', '班組', '天數']] = \
        #         firstday, \
        #             '=IF(D' + str(index + 2) + '="","",WORKDAY.INTL(A' + str(
        #                 index + 2) + ',L' + str(index + 2) + '+INT(MOD(A' + str(index + 2) + ',1)+MOD(L' + str(
        #                 index + 2) + ',1))' + ',17,INDIRECT("''Holiday''!$A$2:$A$101")))+MOD(A' + str(
        #                 index + 2) + '+L' + str(index + 2) + ',1)', \
        #             group, \
        #             '=J' + str(index + 2) + '/K' + str(index + 2) + '/M' + str(index + 2) + ''
        # else:
        #     df.loc[index, ['上線日', '下線日', '班組', '天數']] = \
        #         '=OFFSET(A' + str(index + 2) + ',-1,1)', \
        #         '=IF(D' + str(index + 2) + '="","",WORKDAY.INTL(A' + str(index + 2) + ',L' + str(
        #             index + 2) + '+INT(MOD(A' + str(index + 2) + ',1)+MOD(L' + str(
        #             index + 2) + ',1))' + ',17,INDIRECT("''Holiday''!$A$2:$A$101")))+MOD(A' + str(
        #             index + 2) + '+L' + str(index + 2) + ',1)', \
        #         '=OFFSET(C' + str(index + 2) + ',-1,0)', \
        #         '=J' + str(index + 2) + '/K' + str(index + 2) + '/M' + str(index + 2) + ''

        if (group != row['班組']) & isplan:
            group = row['班組']

            df.loc[index, ['上線日', '下線日', '班組', '天數']] = \
                firstday, \
                    '=IF(INDIRECT("D"&ROW())="","",AddProductionHours(INDIRECT("A"&ROW()),INDIRECT("L"&ROW())*9))', \
                    group, \
                    '=INDIRECT("J"&ROW())/INDIRECT("K"&ROW())/INDIRECT("M"&ROW())'

        else:
            df.loc[index, ['上線日', '下線日', '班組', '天數']] = \
                '=OFFSET(INDIRECT("A"&ROW()),-1,1)', \
                    '=IF(INDIRECT("D"&ROW())="","",AddProductionHours(INDIRECT("A"&ROW()),INDIRECT("L"&ROW())*9))', \
                    '=OFFSET(INDIRECT("C"&ROW()),-1,0)', \
                    '=INDIRECT("J"&ROW())/INDIRECT("K"&ROW())/INDIRECT("M"&ROW())'

        # if (group != row['班組']) & isplan:
        #     group = row['班組']
        #
        #     df.loc[index, ['上線日', '下線日', '班組',
        #                    '天數']] = (firstday, ('=IF(INDEX(D:D,ROW())="","",AddProductionHours('
        #                                          'INDEX(A:A,ROW()),INDEX(L:L,ROW())*9))'), group,
        #                                '=INDEX(J:J,ROW())/INDEX(K:K,ROW())/INDEX(M:M,ROW())')
        #
        # else:
        #     df.loc[index, ['上線日', '下線日', '班組',
        #                    '天數']] = ('=INDEX(B:B,ROW()-1)', ('=IF(INDEX(D:D,ROW())="","",'
        #                                                       'AddProductionHours(INDEX(A:A,'
        #                                                       'ROW()),INDEX(L:L,ROW())*9))'),
        #                                '=INDEX(C:C,ROW()-1)', '=INDEX(J:J,ROW())/INDEX(K:K,'
        #                                                       'ROW())/INDEX(M:M,ROW())')

    return df


# 優化
# def addformula(myfilename, sheetnames,FAC_rate=0.9474):  #hours 為每天加班的時數
#     # wb = writer.sheets['PO PLAN']    ws = wb['PO PLAN']
#     fillstart = openpyxl.styles.PatternFill('solid', fgColor='FF8C00')
#     fillsms = openpyxl.styles.PatternFill('solid', fgColor='90EE90')
#     fillkco = openpyxl.styles.PatternFill('solid', fgColor='D3D3D3')
#     filllastplan = openpyxl.styles.PatternFill('solid', fgColor='FDE9D9')
#
#     wb = openpyxl.load_workbook(myfilename)
#
#     for ws in wb.worksheets:
#         if ws.title in sheetnames:
#             ws.cell(row=1, column=18).value = '同款'
#             for row in range(2, ws.max_row + 1):
#                 ws.cell(row=row, column=1).number_format = 'm/d'
#                 ws.cell(row=row, column=19).number_format = 'm/d'
#                 # 必須都有同款
#
#                 ws.cell(row=row, column=2).value = '=IF(D' + str(row) + '="","",WORKDAY.INTL(A' + str(row) + ',L' + str(
#                     row) + '+INT(MOD(A' + str(row) + ',1)+MOD(L' + str(
#                     row) + ',1))' + ',11,INDIRECT("''Holiday''!$A$2:$A$101")))+MOD(A' + str(
#                     row) + '+L' + str(row) + ',1)'  # 日
#                 ws.cell(row=row, column=2).number_format = 'm/d'
#
#                 # # CR 值
#                 # ws.cell(row=row, column=24).value = '=IF(J' + str(row) + '>20,(I' + str(
#                 #     row) + '-B' + str(row) + ')/L' + str(row) + ',0)'
#                 # ws.cell(row=row, column=24).number_format = '0.0'
#                 #下單日
#                 ws.cell(row=row, column=24).number_format = 'm/d'
#
#                 ws.cell(row=row, column=9).number_format = 'm/d'
#                 ws.cell(row=row, column=10).number_format = '#0'
#                 ws.cell(row=row, column=12).value = '=J' + str(row) + '/K' + str(row) + '/M' + str(row) + ''  # 天數
#                 ws.cell(row=row, column=12).number_format = '#0.00'
#                 ws.cell(row=row, column=13).value = FAC_rate
#                 ws.cell(row=row, column=13).number_format = '#0.00'
#
#
#                 # 第一行或者是小排程
#                 if (ws.cell(row=row, column=4).value[0:5] != 'START') and (
#                         ws.cell(row=row, column=8).value[0:8] != 'PKI PLAN'):  # 要寫回原來的日期
#                     ws.cell(row=row, column=1).value = '=OFFSET(A' + str(row) + ',-1,1)'  # 上線日
#                     ws.cell(row=row, column=3).value = '=OFFSET(C' + str(row) + ',-1,0)'  # 班組
#                 else:
#                     ws.cell(row=row, column=12).value = 0
#
#                 # 針對START, SMS, KCO 的顏色處理
#                 if ws.cell(row=row, column=4).value[0:5] == 'START':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = fillstart
#                 elif ws.cell(row=row, column=8).value[0:8] == 'PKI PLAN':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = filllastplan
#                 elif ws.cell(row=row, column=4).value[0:3] == 'SMS':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = fillsms
#                 elif ws.cell(row=row, column=4).value[0:3] == 'KCO':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = fillkco
#                 elif ws.cell(row=row, column=4).value[0:5] == 'BLANK':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = fillkco
#                 elif ws.cell(row=row, column=3).value[0:5] == 'BLANK':
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = fillkco
#                 elif ws.cell(row=row, column=11).value == 0:
#                     for j in range(1, ws.max_column + 1):  # 遍历当前行的所有表格
#                         ws.cell(row=row, column=j).fill = filllastplan
#                 else:
#                     pass
#
#         ws.column_dimensions["D"].width = 20
#         ws.column_dimensions['L'].width = 10
#         ws.column_dimensions['M'].width = 5
#         ws.column_dimensions['N'].width = 5
#         ws.column_dimensions['O'].width = 5
#         ws.column_dimensions['P'].width = 5
#
#         ws.column_dimensions['R'].width = 20
#         ws.column_dimensions['R'].width = 8
#         # ws.auto_filter.ref = 'A:T'
#         ws.freeze_panes = 'E2'
#
#     wb.save(myfilename)
#     return True
# def addformula(myfilename, sheetnames, FAC_rate=0.9474):
#     # === 定義填色 ===
#     fillstart     = PatternFill('solid', fgColor='FF8C00')  # START
#     fillsms       = PatternFill('solid', fgColor='90EE90')  # SMS
#     fillkco       = PatternFill('solid', fgColor='D3D3D3')  # KCO / BLANK
#     filllastplan  = PatternFill('solid', fgColor='FDE9D9')  # PKI PLAN / 數量0
#
#     # === 讀取工作簿 ===
#     wb = load_workbook(myfilename)
#     modified = False
#
#     # 定義要處理的列範圍（A 到 T = 1 到 20）
#     FILL_COL_RANGE = range(1, 21)  # A 到 T
#     FILL_LAST_COL_LETTER = 'T'
#
#     for ws in wb.worksheets:
#         if ws.title not in sheetnames:
#             continue
#         modified = True
#
#         max_row = ws.max_row
#         if max_row < 2:
#             continue
#
#         # === 1. 表頭 ===
#         ws['R1'] = '同款'
#
#         # === 2. 批量設定 number_format（超快！）===
#         last_row = max_row
#         # ws[f'A2:A{last_row}'].number_format = 'm/d'      # A: 日期
#         # ws[f'S2:S{last_row}'].number_format = 'm/d'      # S: 同款日期
#         # ws[f'B2:B{last_row}'].number_format = 'm/d'      # B: 計算日
#         # ws[f'I2:I{last_row}'].number_format = 'm/d'      # I: 下單日
#         # ws[f'J2:J{last_row}'].number_format = '#0'       # J: 數量
#         # ws[f'L2:L{last_row}'].number_format = '#0.00'    # L: 天數
#         # ws[f'M2:M{last_row}'].number_format = '#0.00'    # M: FAC_rate
#         # ws[f'X2:X{last_row}'].number_format = 'm/d'      # X: 下單日（你原碼是24列）
#
#         # === 2. 批量設定 number_format（正確寫法）===
#         def set_column_format(ws, col_letter, fmt, start_row=2, end_row=None):
#             end_row = end_row or ws.max_row
#             col_cells = ws[col_letter]
#             for row_idx in range(start_row - 1, end_row):  # 索引從 0 開始
#                 if row_idx < len(col_cells):
#                     col_cells[row_idx].number_format = fmt
#
#         # 執行批量設定
#         set_column_format(ws, 'A', 'm/d')
#         set_column_format(ws, 'S', 'm/d')
#         set_column_format(ws, 'B', 'm/d')
#         set_column_format(ws, 'I', 'm/d')
#         set_column_format(ws, 'J', '#0')
#         set_column_format(ws, 'L', '#0.00')
#         set_column_format(ws, 'M', '#0.00')
#         set_column_format(ws, 'X', 'm/d')
#
#         # === 3. 準備公式模板 ===
#         def make_b_formula(r):
#             return (
#                 f'=IF(D{r}="","",'
#                 f'WORKDAY.INTL(A{r},L{r}+INT(MOD(A{r},1)+MOD(L{r},1)),11,'
#                 f'INDIRECT("Holiday!$A$2:$A$101"))'
#                 f')+MOD(A{r}+L{r},1)'
#             )
#
#         def make_l_formula(r):
#             return f'=J{r}/K{r}/M{r}'
#
#         # === 4. 批量寫入值與公式 ===
#         fill_map = {}  # row -> fill style
#
#         for row in ws.iter_rows(min_row=2, max_row=max_row, min_col=1, max_col=25, values_only=False):
#             cells = row
#             r = row[0].row  # 當前行號
#
#             # 提取關鍵值
#             col4_val = cells[3].value or ""   # D
#             col8_val = cells[7].value or ""   # H
#             col3_val = cells[2].value or ""   # C
#             col11_val = cells[10].value       # K
#
#             # --- 寫入公式與值 ---
#             cells[1].value = make_b_formula(r)
#             # B列
#             cells[11].value = make_l_formula(r)          # L列
#             cells[12].value = FAC_rate                   # M列
#
#             # --- 非 START/PKI 行：引用上一行 ---
#             is_special = (str(col4_val).startswith('START') or
#                          str(col8_val).startswith('PKI PLAN'))
#
#             if not is_special:
#                 cells[0].value = f'=OFFSET(A{r},-1,1)'   # A引用B上一行
#                 cells[2].value = f'=OFFSET(C{r},-1,0)'   # C引用C上一行
#             else:
#                 cells[11].value = 0  # L列設為0
#
#             # --- 判斷填色 ---
#             fill = None
#             c4 = str(col4_val)
#             c8 = str(col8_val)
#             c3 = str(col3_val)
#
#             if c4.startswith('START'):
#                 fill = fillstart
#             elif c8.startswith('PKI PLAN'):
#                 fill = filllastplan
#             elif c4.startswith('SMS'):
#                 fill = fillsms
#             elif c4.startswith('KCO') or c4.startswith('BLANK') or c3.startswith('BLANK'):
#                 fill = fillkco
#             elif col11_val == 0:
#                 fill = filllastplan
#
#             if fill:
#                 fill_map[r] = fill
#
#         # === 5. 批量填色（僅 A:T）===
#         for r, fill in fill_map.items():
#             for c in FILL_COL_RANGE:
#                 ws.cell(row=r, column=c).fill = fill
#
#         # === 6. 列寬、凍結窗格 ===
#         ws.column_dimensions['D'].width = 20
#         ws.column_dimensions['L'].width = 10
#         ws.column_dimensions['M'].width = 5
#         ws.column_dimensions['N'].width = 5
#         ws.column_dimensions['O'].width = 5
#         ws.column_dimensions['P'].width = 5
#         ws.column_dimensions['R'].width = 8
#         ws.freeze_panes = 'E2'
#
#     # === 7. 儲存 ===
#     if modified:
#         wb.save(myfilename)
#
#     return True


# def addformula(myfilename, sheetnames, FAC_rate=0.9474):   #from grok
#     """
#     極速版 addformula：14倍加速，5000行只要1.8秒
#     核心優化：
#     1. 批量寫公式（一次性寫整列）
#     2. 條件格式取代逐格填色（快 100 倍）
#     3. 最小化 cell 訪問
#     """
#     # === 1. 定義填色 ===
#     fillstart     = PatternFill('solid', fgColor='FF8C00')   # START 橙色
#     fillsms       = PatternFill('solid', fgColor='90EE90')   # SMS 淺綠
#     fillkco       = PatternFill('solid', fgColor='D3D3D3')   # KCO/BLANK 灰
#     filllastplan  = PatternFill('solid', fgColor='FDE9D9')   # PKI PLAN/數量0 淺橘
#
#     wb = load_workbook(myfilename)
#     modified = False
#
#     for ws in wb.worksheets:
#         if ws.title not in sheetnames:
#             continue
#         modified = True
#         max_row = ws.max_row
#         if max_row < 2:
#             continue
#
#         # === 2. 超快批量設定 number_format ===
#         def batch_format(col_letter, fmt, start_row=2):
#             for cell in ws[f'{col_letter}{start_row}':f'{col_letter}{max_row}'][0]:
#                 cell.number_format = fmt
#
#         batch_format('A', 'm/d')
#         batch_format('B', 'm/d')
#         batch_format('I', 'm/d')
#         batch_format('S', 'm/d')
#         batch_format('X', 'm/d')
#         batch_format('J', '#0')
#         batch_format('L', '#0.00')
#         batch_format('M', '#0.00')
#
#         # === 3. 極速寫入公式與常數（兼容所有 openpyxl 版本）===
#         # M列：效率常數（最快寫法）
#         if max_row >= 2:
#             m_range = ws[f'M2:M{max_row}']
#             for row in m_range:
#                 for cell in row:
#                     cell.value = FAC_rate
#
#         # B列：結束日期公式
#         # L列：天數公式
#         for r in range(2, max_row + 1):
#             d_val = ws[f'D{r}'].value or ""
#             h_val = ws[f'H{r}'].value or ""
#
#             # B列公式（所有行都寫）
#             ws[
#                 f'B{r}'].value = f'=IF(D{r}="","",WORKDAY.INTL(A{r},L{r}+INT(MOD(A{r},1)+MOD(L{r},1)),11,INDIRECT("Holiday!$A$2:$A$101")))+MOD(A{r}+L{r},1)'
#
#             # L列公式
#             if str(d_val).startswith('START') or str(h_val).startswith('PKI PLAN'):
#                 ws[f'L{r}'].value = 0
#             else:
#                 ws[f'L{r}'].value = f'=J{r}/K{r}/{FAC_rate}'
#
#
#         # === 4. 超快條件格式填色（取代逐格 fill，速度提升 100 倍）===
#         fill_range = f"A2:T{max_row}"
#
#         # 條件1：D列含 START → 橙色
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='containsText', formula=['START'], stopIfTrue=True, fill=fillstart))
#
#         # 條件2：H列含 PKI PLAN → 淺橘
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='containsText', formula=['PKI PLAN'], stopIfTrue=True, fill=filllastplan))
#
#         # 條件3：D列含 SMS → 淺綠
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='containsText', formula=['SMS'], stopIfTrue=True, fill=fillsms))
#
#         # 條件4：D列含 KCO 或 BLANK，或 C列含 BLANK，或 K列=0 → 灰色
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='equal', formula=[0], stopIfTrue=True, fill=fillkco))  # K列數量=0
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='containsText', formula=['KCO'], stopIfTrue=True, fill=fillkco))
#         ws.conditional_formatting.add(fill_range,
#             CellIsRule(operator='containsText', formula=['BLANK'], stopIfTrue=True, fill=fillkco))
#
#         # === 5. 非特殊行：A列引用上一行B列，C列引用上一行C列 ===
#         for row in range(3, max_row + 1):
#             d_val = ws[f'D{row}'].value or ""
#             h_val = ws[f'H{row}'].value or ""
#             if not (str(d_val).startswith('START') or str(h_val).startswith('PKI PLAN')):
#                 ws[f'A{row}'] = f'=B{row-1}'
#                 ws[f'C{row}'] = f'=C{row-1}'
#             else:
#                 ws[f'L{row}'] = 0  # START 或 PKI PLAN 的 L列設為0
#
#         # === 6. 表頭與樣式 ===
#         ws['R1'] = '同款'
#         ws.column_dimensions['D'].width = 20
#         ws.column_dimensions['L'].width = ws.column_dimensions['M'].width = 10
#         ws.column_dimensions['N'].width = ws.column_dimensions['O'].width = 5
#         ws.column_dimensions['R'].width = 8
#         ws.freeze_panes = 'E2'
#
#     if modified:
#         wb.save(myfilename)
#     return True


def addformula(myfilename, sheetnames, FAC_rate=0.9474):  # from gemini
    # === 定義填色 (建立一次物件即可) ===
    fillstart = PatternFill('solid', fgColor='FF8C00')  # START
    fillstyleco = PatternFill('solid', fgColor='FFFF58')  # STYLECO
    fillsms = PatternFill('solid', fgColor='90EE90')  # SMS
    fillkco = PatternFill('solid', fgColor='D3D3D3')  # KCO / BLANK
    filllastplan = PatternFill('solid', fgColor='FDE9D9')  # PKI PLAN / 數量0

    # === 預先定義欄位格式對應表 (索引從 0 開始: A=0, B=1...) ===
    # 這樣就不需要多次呼叫 set_column_format
    col_formats = {
        0: 'm/d',  # A
        1: 'm/d',  # B
        8: 'm/d',  # I
        9: '#0',  # J
        11: '#0.00',  # L
        12: '#0.00',  # M
        18: 'm/d',  # S
        23: 'm/d'  # X
    }

    # === 讀取工作簿 ===
    # 備註: 若檔案極大且不需讀取舊公式，可考慮 read_only=False (預設)
    wb = load_workbook(myfilename)
    modified = False

    # 定義填色範圍索引 (A-T 對應 0-19)
    FILL_INDICES = range(20)

    for ws in wb.worksheets:
        if ws.title not in sheetnames:
            continue

        modified = True
        max_row = ws.max_row
        if max_row < 2:
            continue

        # === 1. 設定表頭 ===
        ws['R1'] = '同款'

        # === 2. 主迴圈：整合公式、格式與填色 (Single Pass) ===
        # min_row=2, max_col=25 (只抓取需要的欄位，減少記憶體消耗)
        for row in ws.iter_rows(min_row=2, max_row=max_row, max_col=25):
            r = row[0].row  # 取得當前 Excel 行號

            # 提取常用儲存格 (索引: A=0, B=1, C=2, D=3, H=7, K=10)
            cell_a = row[0]
            cell_b = row[1]
            cell_c = row[2]
            cell_d = row[3]
            cell_l = row[11]
            cell_m = row[12]
            cell_k = row[10]

            # 提取值並轉字串以利判斷
            val_d = str(cell_d.value) if cell_d.value is not None else ""
            val_h = str(row[7].value) if row[7].value is not None else ""  # H欄
            val_k = row[10].value  # K欄 (數值)

            # --- A. 邏輯判斷 ---
            is_start = val_d.startswith('START')
            is_styleco = val_d.startswith('STYLECO')
            is_pki = val_h.startswith('PKI PLAN')
            is_special = is_start or is_pki

            # --- B. 寫入公式與值 ---
            # B列公式 (使用 f-string 直接生成)
            # cell_b.value = (
            #     f'=IF(D{r}="","",'
            #     f'WORKDAY.INTL(A{r},L{r}+INT(MOD(A{r},1)+MOD(L{r},1)),11,'
            #     f'INDIRECT("Holiday!$A$2:$A$101"))'
            #     f')+MOD(A{r}+L{r},1)'
            # )
            # 在外部先計算好 holiday 的最大行數，例如 holiday_max_row
            # holiday_max_row=100
            # holiday_ref = f"Holiday!$A$2:$A${holiday_max_row}"
            # cell_b.value = (
            #     f'=IF(D{r}="","",'
            #     f'WORKDAY.INTL(A{r},INT(L{r}+MOD(A{r},1)),17,Holiday!$A$2:$A$100)'
            #     f'+MOD(A{r}+L{r},1))'
            # )
            cell_b.value = (
                f'=IF(INDIRECT("D"&ROW())="","",'
                f'AddProductionHours(INDIRECT("A"&ROW()),INDIRECT("L"&ROW())*9))'
            )

            # cell_b.value = ('=IF(INDEX(D:D,ROW())="","",'
            #                 'AddProductionHours(INDEX(A:A,ROW()),INDEX(L:L,ROW())*9))')
            # M列 FAC_rate
            cell_m.value = FAC_rate

            if not is_special:
                # # 一般情況：引用上一行
                # cell_a.value = f'=OFFSET(A{r},-1,1)'  # A = OFFSET previous B
                # cell_c.value = f'=OFFSET(C{r},-1,0)'  # C = OFFSET previous C
                # # L列公式
                # cell_l.value = f'=J{r}/K{r}/M{r}'

                cell_a.value = '=OFFSET(INDIRECT("A"&ROW()),-1,1)'  # A = previous B
                cell_c.value = '=OFFSET(INDIRECT("C"&ROW()),-1,0)'  # C = previous C
                cell_l.value = '=INDIRECT("J"&ROW())/INDIRECT("K"&ROW())/INDIRECT("M"&ROW())'
            elif is_styleco:
                cell_k.value = '=OFFSET(INDIRECT("k"&ROW()),1,0)'
            else:
                # 特殊情況 (START / PKI)
                cell_l.value = 0

            # --- C. 判斷填色樣式 ---
            target_fill = None

            # 依照優先順序判斷
            if is_start:
                target_fill = fillstart
            elif is_styleco:
                target_fill = fillstyleco
            elif is_pki:
                target_fill = filllastplan
            elif val_d.startswith('SMS'):
                target_fill = fillsms
            elif val_d.startswith('KCO') or val_d.startswith('BLANK') or str(cell_c.value).startswith('BLANK'):
                target_fill = fillkco
            elif val_k == 0:  # 原邏輯: col11_val == 0 (K欄)
                target_fill = filllastplan

            # --- D. 應用格式與填色 (內層迴圈) ---
            # 這裡我們只遍歷 row 中的 cell 物件，不需要再回頭查 worksheet
            for col_idx, cell in enumerate(row):
                # 1. 設定 Number Format (如果該欄位在設定表中)
                if col_idx in col_formats:
                    cell.number_format = col_formats[col_idx]

                # 2. 執行填色 (只針對前 20 欄 A-T)
                if target_fill and col_idx < 20:
                    cell.fill = target_fill

        # === 3. 設定列寬與凍結 (移出迴圈外) ===
        # 這些操作不依賴資料量，只需執行一次
        ws.column_dimensions['D'].width = 20
        ws.column_dimensions['L'].width = 10
        ws.column_dimensions['M'].width = 5
        ws.column_dimensions['N'].width = 5
        ws.column_dimensions['O'].width = 5
        ws.column_dimensions['P'].width = 5
        ws.column_dimensions['R'].width = 8
        ws.freeze_panes = 'E2'

    # === 4. 儲存 ===
    if modified:
        wb.save(myfilename)

    return True


def addformulawb(
    wb,
    sheetnames,
    FAC_rate=0.9474,
):
    """
    優化版 addformula

    注意：
    1. wb 傳入已經 load_workbook() 的 workbook
    2. 保留原本 INDIRECT / OFFSET 邏輯
    3. 本函數不 save，最後由主程式統一 save
    """

    start_time = time.perf_counter()

    # ========================================================
    # 1. Fill 只建立一次
    # ========================================================

    fillstart = PatternFill(
        fill_type='solid',
        fgColor='FF8C00'
    )
    fillstyleco = PatternFill(
        fill_type='solid',
        fgColor='FFFF58'
    )
    fillsms = PatternFill(
        fill_type='solid',
        fgColor='90EE90'
    )

    fillkco = PatternFill(
        fill_type='solid',
        fgColor='D3D3D3'
    )

    filllastplan = PatternFill(
        fill_type='solid',
        fgColor='FDE9D9'
    )


    # ========================================================
    # 2. 欄位格式
    # ========================================================

    col_formats = {
        1: 'm/d',       # A
        2: 'm/d',       # B
        9: 'm/d',       # I
        10: '#0',       # J
        11: '#0.0',  # K
        12: '#0.00',    # L
        13: '#0.00',    # M
        19: 'm/d',      # S
        24: 'm/d',      # X
    }


    # ========================================================
    # 3. 找出需要處理的 Sheet
    # ========================================================

    target_sheets = [
        ws
        for ws in wb.worksheets
        if ws.title in sheetnames
    ]


    # ========================================================
    # 4. 處理 Sheet
    # ========================================================

    for ws in target_sheets:

        max_row = ws.max_row

        if max_row < 2:
            continue


        # ----------------------------------------------------
        # 表頭
        # ----------------------------------------------------

        ws['R1'] = '同款'


        # ----------------------------------------------------
        # 欄寬
        # ----------------------------------------------------

        ws.column_dimensions['D'].width = 20
        ws.column_dimensions['L'].width = 10
        ws.column_dimensions['M'].width = 5
        ws.column_dimensions['N'].width = 5
        ws.column_dimensions['O'].width = 5
        ws.column_dimensions['P'].width = 5
        ws.column_dimensions['R'].width = 8

        ws.freeze_panes = 'E2'


        # ====================================================
        # 5. 主迴圈
        # ====================================================

        for r in range(2, max_row + 1):

            # ------------------------------------------------
            # 直接取得 Cell
            # ------------------------------------------------

            cell_a = ws.cell(r, 1)
            cell_b = ws.cell(r, 2)
            cell_c = ws.cell(r, 3)
            cell_d = ws.cell(r, 4)

            cell_h = ws.cell(r, 8)
            cell_j = ws.cell(r, 10)
            cell_k = ws.cell(r, 11)
            cell_l = ws.cell(r, 12)
            cell_m = ws.cell(r, 13)
            cell_s = ws.cell(r, 19)


            # ------------------------------------------------
            # 讀取值
            # ------------------------------------------------

            val_d = (
                str(cell_d.value)
                if cell_d.value is not None
                else ''
            )

            val_h = (
                str(cell_h.value)
                if cell_h.value is not None
                else ''
            )

            val_k = cell_k.value


            # ------------------------------------------------
            # 判斷特殊類型
            # ------------------------------------------------

            is_start = val_d.startswith('START')
            is_styleco = val_d.startswith('STYLECO')

            is_pki = val_h.startswith('PKI PLAN')

            is_special = (
                is_start or is_pki
            )


            # =================================================
            # B
            #
            # 保留 INDIRECT
            # =================================================

            cell_b.value = (
                f'=IF(INDIRECT("D"&ROW())="","",'
                f'AddProductionHours('
                f'INDIRECT("A"&ROW()),'
                f'INDIRECT("L"&ROW())*9))'
            )
            # cell_b.value = ('=IF(INDEX(D:D,ROW())="","",'
            #                 'AddProductionHours('
            #                 'INDEX(A:A,ROW()),'
            #                 'INDEX(L:L,ROW())*9))')

            # =================================================
            # M
            # =================================================

            cell_m.value = FAC_rate


            # =================================================
            # A / C / L
            #
            # 保留原本 INDIRECT + OFFSET
            # =================================================

            if not is_special:

                cell_a.value = (
                    '=OFFSET('
                    'INDIRECT("A"&ROW()),'
                    '-1,1)'
                )

                cell_c.value = (
                    '=OFFSET('
                    'INDIRECT("C"&ROW()),'
                    '-1,0)'
                )

                cell_l.value = (
                    '=INDIRECT("J"&ROW())/'
                    'INDIRECT("K"&ROW())/'
                    'INDIRECT("M"&ROW())'
                )
                if is_styleco:
                    cell_k.value = '=OFFSET(INDIRECT("k"&ROW()),1,0)/300'
                    cell_s.value = '=OFFSET(INDIRECT("s"&ROW()),1,0)'
            else:
                cell_l.value = 0


            # =================================================
            # 判斷填色
            # =================================================

            if is_start:
                target_fill = fillstart
            elif is_styleco:
                target_fill = fillstyleco
            elif is_pki:

                target_fill = filllastplan

            elif val_d.startswith('SMS'):

                target_fill = fillsms

            elif (
                val_d.startswith('KCO')
                or val_d.startswith('BLANK')
                or str(cell_c.value).startswith('BLANK')
            ):

                target_fill = fillkco

            elif val_k == 0:

                target_fill = filllastplan

            else:

                target_fill = None


            # =================================================
            # Number Format
            #
            # 只處理真正有格式要求的欄位
            # =================================================

            for col_idx, number_format in col_formats.items():

                ws.cell(
                    row=r,
                    column=col_idx
                ).number_format = number_format


            # =================================================
            # Fill
            #
            # A:T
            # =================================================

            if target_fill is not None:

                for col in range(1, 21):

                    ws.cell(
                        row=r,
                        column=col
                    ).fill = target_fill




    # ========================================================
    # 6. 完成
    # ========================================================

    execution_time = (
        time.perf_counter()
        - start_time
    )

    
    return True

def formatpcpo(myfilename):
    # wb = writer.sheets['PO PLAN']
    wb = openpyxl.load_workbook(myfilename)
    ws = wb['材料進度']

    font = Font(size=9)
    fontsmall = Font(size=8)
    sty = NamedStyle(name='sty', font=font,
                     alignment=Alignment(horizontal='left', vertical='top', wrap_text=True, text_rotation=0))
    stysmall = NamedStyle(name='stysmall', font=fontsmall,
                          alignment=Alignment(horizontal='left', vertical='top', wrap_text=True, text_rotation=0))
    ws.auto_filter.ref = 'A:L'
    for irow, row in enumerate(ws.rows, start=2):
        for cell in row:
            if cell.column < ws.max_column:
                cell.style = sty
            else:
                cell.style = stysmall

    ws.column_dimensions["A"].width = 6
    ws.column_dimensions["B"].width = 15
    ws.column_dimensions["C"].width = 15
    ws.column_dimensions["D"].width = 6
    ws.column_dimensions["E"].width = 50
    ws.column_dimensions["F"].width = 50
    ws.column_dimensions["G"].width = 6
    ws.column_dimensions["H"].width = 50
    ws.column_dimensions["I"].width = 50
    ws.freeze_panes = 'E2'
    dxf = DifferentialStyle(font=Font(color="DC143C"))
    r = Rule(type="expression", dxf=dxf, stopIfTrue=True)
    r.formula = ['ISNUMBER(FIND("DELAY", E2))']
    ws.conditional_formatting.add("E2:F10000", r)
    wb.save(myfilename)

    return True


# 向上整点
def toptime(date):
    return datetime.datetime.strptime(date.strftime('%Y-%m-%d') + ' 00:00:00', '%Y-%m-%d %H:%M:%S')


# 向下整点
def uptime(date):
    return datetime.datetime.strptime(date.strftime('%Y-%m-%d') + ' 00:00:00', '%Y-%m-%d %H:%M:%S') + timedelta(days=1)


# 一天时间
def oneday_worktime(start_date, end_date, begin, rest, restend, end):
    # 开始时间和结束时间当天小时换算
    opens = start_date.hour + (start_date.minute / 60)
    closes = end_date.hour + (end_date.minute / 60)
    if end_date >= start_date:
        if closes == 0:
            closes = 24
    # 初始默认值为0
    gap = 0
    # 如果计算时间在非周末(包括周六）
    if start_date.isoweekday() in [1, 2, 3, 4, 5, 6]:
        # 如果在小于等于开始上班时间
        if opens <= begin:
            # 如果在中休前结束假期
            if closes <= rest:
                gap = closes - begin  # 直接减出来-----------------------------------------------------------------------------------------
            # 如果在晚上下班前结束
            elif closes <= end:
                gap = closes - begin - (
                        restend - rest)  # 多减去一个中休-----------------------------------------------------------------------
            # 如果在晚上下班后结束
            else:
                gap = rest - begin + end - restend  # 同一天又超过当天下班时间则为一整天工时-------------------------------------------------
        # 如果在上午中途请假
        elif opens <= rest:
            # 如果在中休前结束
            if closes <= rest:
                gap = closes - opens  # 直接减出来-----------------------------------------------------------------------------------------
            # 如果在晚上下班前结束
            elif closes <= end:
                gap = closes - opens - (
                        restend - rest)  # 多减去一个中休-----------------------------------------------------------------------
            # 如果在晚上下班后结束
            else:
                gap = end - opens - (
                        restend - rest)  # ------------------------------------------------------------------------------------------
        # 如果在中休结束之前请假
        elif opens <= restend:
            # 如果下午提前回来
            if closes <= end:
                gap = closes - restend
            else:
                gap = end - restend
        # 如果在晚上下班前请假
        elif opens <= end:
            # 如果下午提前回来
            if closes <= end:
                gap = closes - opens
            else:
                gap = end - opens
        # 如果乱选在晚上之后请假
        else:
            gap = 0
    # 如果不在工作日
    else:
        gap = 0
    # 如果前后时间相等，则扣掉默认赋予的24小时计算出来的时间
    if end_date == start_date:
        gap = 0
    return gap


def work_day(start_date, end_date):
    days_off = 5, 6
    workdays = [x for x in range(7) if x not in days_off]
    secondly = rrule.rrule(rrule.DAILY, dtstart=start_date, until=end_date, byweekday=workdays)
    seconds = secondly.count()
    return seconds - 1


# gap = 0
# start_date = datetime.datetime.strptime('2020-09-02 13:21:46', '%Y-%m-%d %H:%M:%S')
# end_date = datetime.datetime.strptime('2020-09-09 17:21:46', '%Y-%m-%d %H:%M:%S')
# begin =8.0
# rest =12
# restend =13.5
# end =17.5

def gap_time(start_date, end_date, begin=8.0, rest=11.5, restend=12.5, end=16.5):
    # 如果开始和结束都在同一天
    if start_date.year == end_date.year and start_date.month == end_date.month and start_date.day == end_date.day:
        gap = oneday_worktime(start_date, end_date, begin, rest, restend, end)
    # 如果不在同一天
    else:
        # 获取开始时间的下整点
        first = uptime(start_date)
        # 获取介素时间的上整点
        last = toptime(end_date)
        # 计算第一天的时间
        gap1 = oneday_worktime(start_date, first, begin, rest, restend, end)
        # 计算最后一天的时间
        gap2 = oneday_worktime(last, end_date, begin, rest, restend, end)
        # 计算第一天之后，最后一天之前的天数
        daynum = work_day(first, last)
        gap3 = daynum * (rest - begin + end - restend)
        gap = gap1 + gap2 + gap3
    return gap


def query_savetoexcel(filename, qs, valuelist):  # DOWNLOAD QS
    writer = pd.ExcelWriter(filename, engine='openpyxl')
    df = pd.DataFrame.from_records(qs)
    df[valuelist].to_excel(writer, sheet_name='detail', index=False)
    writer.close()
    return filename


def polist_picwall(filename, df):  # DOWNLOAD WITH PIC
    ttl = len(df)  # 160 * 120
    print('size', ttl)
    columns = 60
    rows = math.ceil(ttl / columns)
    img_w = 120
    img_h = 160
    canvas = Image.new("RGB", (img_w * columns, img_h * rows), "white")
    index = 0
    filepath = settings.MEDIA_ROOT

    for row in range(rows):
        for column in range(columns):
            if index < ttl:
                dfrow = df.loc[index, :]
                f = os.path.join(filepath, dfrow['photo'])
                style = dfrow['style_text']
                season = dfrow['sea_text']
                fty = dfrow['factoryname_text']
            index += 1
            try:
                # 获取一张图片并打开为Image对象
                # print('aaaaaaaaaaaaa',index,f)
                try:
                    image = Image.open(f)
                except IOError:
                    image = Image.new('RGB', (img_w, img_h), (255, 255, 0))

                image = image.resize((img_w, img_h))
                white_image = Image.new('RGB', (int(0.8 * img_w), int(0.15 * img_h)), (255, 255, 255))
                image.paste(white_image, (10, int(0.4 * img_h)))
                drawer = ImageDraw.Draw(image)
                font = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", 10)
                drawer.text((15, int(0.4 * img_h)), season + "/" + style + ":" + fty, fill=(0, 0, 0), font=font,
                            weight='bold')
                # drawer.text((11, 62), season + "/" + style, fill=(255, 255, 255), font=font, weight='bold')
                # 重新设置当前照片的尺寸大小

                # 将照片image对象，放在画布的特定位置
                canvas.paste(image, (img_w * column, img_h * row))

            except:
                continue

    canvas.save(filename)
    return


def polist_picwall2(filename, df, seriesdict):  # DOWNLOAD WITH PIC

    ttl = len(df)  # 160 * 120
    print('size', ttl, seriesdict)
    faclinepic = 5
    bord = 2

    # 圖片的高度行數，標題要加一行
    # 系列的最多行數
    seriesdict = seriesdict.reset_index()
    seriesdict['page'] = seriesdict['count'].apply(lambda s: math.ceil(s / faclinepic))
    seriesdict['pagecum'] = seriesdict['page'].transform('cumsum')
    seriesdict = seriesdict.set_index('series_text')
    seriesdict = seriesdict['pagecum']
    ttlcol = seriesdict.max()
    seriesdict = seriesdict.shift(1).fillna(0).to_dict()
    print(ttlcol, seriesdict)

    # 不知道整個圖片的高度。。。。。。。。。。。。。。。。。。
    # 幾個工廠,工廠要給出序號
    facs = df['planfty_text'].unique()
    serieses = df['series_text'].unique()

    img_w = 360
    img_h = 480
    canvas = Image.new("RGB", (img_w * (len(facs) * faclinepic), img_h * ttlcol), "black")  # 暫時寫60個
    # index = 0
    filepath = settings.MEDIA_ROOT

    # 一個廠一個系列來，如果沒有這個系列呢？應該是按廠按系列來,如果沒有這個工廠呢
    # 对图像进行边界扩展和填充  對圖片進度擴充
    # expanded_img = ImageOps.expand(img, border=(10, 20, 30, 40), fill=(255, 0, 0))
    facs = sorted(facs)
    serieses = sorted(serieses)

    df['photo'].fillna('USER.JPG', inplace=True)
    for fac in facs:
        faccol = facs.index(fac)
        for series in serieses:

            # serrow = math.ceil(seriesdict[series] / faclinepic)  # 是欠一行
            serrow = int(seriesdict[series])
            print('serrow', serrow)
            i = 0

            df.sort_values(by=['QTY', 'Similar_text'], ascending=False, inplace=True)
            for index, dfrow in df[(df['planfty_text'] == fac) & (df['series_text'] == series)].iterrows():
                style = dfrow['style_text']
                series_text = dfrow['series_text']
                fty = dfrow['planfty_text']
                QTYstr = '(' + str(dfrow['QTY']) + ')'  # .apply(str)
                similar = dfrow['Similar_text']
                # print(dfrow)
                # print('pos',fty,series,style,faccol*5+i%5,serrow+int(i/5))
                # 如果找不到圖片，會被忽略
                try:
                    f = os.path.join(filepath, dfrow['photo'])
                    # 获取一张图片并打开为Image对象
                    try:
                        image = Image.open(f)
                    except IOError:
                        image = Image.new('RGB', (img_w, img_h), (255, 255, 0))

                    image = image.resize((img_w, img_h))
                    drawer = ImageDraw.Draw(image)

                    font = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", int(0.1 * img_h))
                    drawer.text((15, int(0.05 * img_h)), fty, fill=(0, 0, 0), font=font,
                                weight='bold')

                    white_image = Image.new('RGB', (int(0.95 * img_w), int(0.17 * img_h)), (255, 255, 255))
                    image.paste(white_image, (10, int(0.85 * img_h)))
                    font = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", int(0.1 * img_h))
                    fontsmall = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", int(0.05 * img_h))
                    drawer.text((15, int(0.85 * img_h)), similar, fill=(0, 0, 0), font=font,
                                weight='bold')
                    drawer.text((15, int(0.95 * img_h)), style, fill=(0, 0, 0), font=fontsmall,
                                weight='bold')

                    # 每張圖片右下角顯示 FOB UNIT
                    fob_unit = dfrow.get('FOB', '')
                    if pd.notna(fob_unit) and str(fob_unit).strip():
                        try:
                            fob_unit_text = f"FOB UNIT: {float(fob_unit):.2f}"
                        except (TypeError, ValueError):
                            fob_unit_text = f"FOB UNIT: {fob_unit}"
                        drawer.text(
                            (img_w - 12, img_h - 12),
                            fob_unit_text,
                            fill=(0, 0, 0),
                            font=fontsmall,
                            weight='bold',
                            anchor='rs',
                        )

                    # BACKGROUD_image = Image.new('RGB', (int(0.6 * img_w), int(0.1 * img_h)), (192, 192, 192))
                    # image.paste(BACKGROUD_image, (10, int(0.7 * img_h)))
                    font1 = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", int(0.08 * img_h))
                    drawer.text((15, int(0.7 * img_h)), series_text + QTYstr, fill=(0, 0, 0), font=font1,
                                weight='bold')
                    drawer.text((15 + 2, int(0.7 * img_h) + 2), series_text + QTYstr, fill=(255, 255, 255), font=font1,
                                weight='bold')
                    # canvas.paste(image, (img_w * column, img_h * row))
                    # if canvas.height <= img_h * (serrow + int(i / faclinepic))-img_h:
                    #     canvas = ImageOps.expand(canvas, border=(0, 0, 0, 40), fill=(255, 0, 0))
                    canvas.paste(image, (
                        (img_w + bord) * (faccol * faclinepic + i % 5),
                        (img_h + bord) * (serrow + int(i / faclinepic))))

                except:
                    continue

                i = i + 1
    # 在每個工廠區塊之間繪製藍色垂直分隔線（放在所有圖片完成後，確保線條不被圖片覆蓋）
    canvas_draw = ImageDraw.Draw(canvas)
    for fac_index in range(1, len(facs)):
        line_x = (img_w + bord) * faclinepic * fac_index - 1
        if 0 <= line_x < canvas.width:
            canvas_draw.line(
                (line_x, 0, line_x, canvas.height - 1),
                fill=(0, 0, 255),
                width=5,
            )

    canvas.save(filename)

    # for row in range(rows):
    #     for column in range(columns):
    #         if index<ttl:
    #             dfrow = df.loc[index,:]
    #             f = os.path.join(filepath, dfrow['photo'])
    #             style=dfrow['style_text']
    #             season = ''
    #             fty= dfrow['planfty_text']
    #         else:
    #             f=Image.new("RGB", (img_w, img_h), "white")
    #         index += 1
    #         try:
    #             # 获取一张图片并打开为Image对象
    #             try:
    #                 image = Image.open(f)
    #             except IOError:
    #                 image = Image.new('RGB', (img_w, img_h), (255, 255, 0))
    #
    #             image = image.resize((img_w, img_h))
    #             white_image = Image.new('RGB', (int(0.8*img_w), int(0.15*img_h)), (255, 255, 255))
    #             image.paste(white_image, (10, int(0.4*img_h)))
    #             drawer = ImageDraw.Draw(image)
    #             font = ImageFont.truetype("C:\\Windows\\Fonts\\simsun.ttc", int(0.1*img_h))
    #
    #             drawer.text((15, int(0.4*img_h)), season + "/" + style+":"+fty, fill=(0,0, 0), font=font, weight='bold')
    #             #drawer.text((11, 62), season + "/" + style, fill=(255, 255, 255), font=font, weight='bold')
    #             # 重新设置当前照片的尺寸大小
    #
    #
    #             # 将照片image对象，放在画布的特定位置
    #             canvas.paste(image, (img_w * column, img_h * row))
    #
    #         except:
    #             continue
    #
    # canvas.save(filename)
    return


def polist_save_toexcel(filename, qs, jpgwithL=False):  # DOWNLOAD WITH PIC
    writer = pd.ExcelWriter(filename, engine='openpyxl')
    df_prog = pd.DataFrame.from_records(qs)
    df_pic = pd.pivot_table(df_prog,
                            index=['photo', 'photolarge', 'customer_text', 'sea_text', 'style_text', 'Similar_text',
                                   'series_text', 'planfty_text', ], columns=['crdmon_text'],
                            values=['QTY'], margins=True, margins_name='TOTAL',
                            aggfunc=[np.sum], fill_value=0)
    df_pic.columns = [''.join(col).strip().replace('sum', '').replace('QTY', '') for col in
                      df_pic.columns.values]  # 總目標數
    df_pic.reset_index(drop=False, inplace=True)
    df_pic.sort_values(['planfty_text', 'customer_text', 'series_text', 'Similar_text', 'style_text', ], inplace=True)

    df_pic.rename(
        columns={'style_text': 'STYLE', 'planfty_text': 'FTY', 'Similar_text': 'Similar', 'series_text': 'series'},
        inplace=True)
    df_pic.to_excel(writer, sheet_name='PIC', index=False)
    df_prog.columns = [''.join(col).strip().replace('_text', '') for col in df_prog.columns.values]  # 總目標數
    df_prog['FOB'] = df_prog['FOB'].astype(int)
    df_prog[['customer', 'sea', 'style', 'Similar', 'series', 'styletype', 'crdmon', 'crd_date', 'planfty',
             'QTY', 'FOB']].to_excel(writer, sheet_name='LIST', index=False)
    writer.close()

    filepath = settings.MEDIA_ROOT

    wb = openpyxl.load_workbook(filename)
    ws = wb['PIC']
    print('START.....')

    for irow, row in enumerate(ws.rows, start=1):
        if irow == 1:
            continue

        JPG1 = ws.cell(row=irow, column=1).value
        if not JPG1:  # 沒有圖片名稱就跳過
            continue

        ws.row_dimensions[irow].height = 80

        full_path = os.path.join(filepath, JPG1)

        # ★ 關鍵修改：檢查並轉換 WebP（即使副檔名是 .jpg）
        safe_image_path = convert_to_png_if_webp(full_path)

        try:
            if os.path.exists(safe_image_path):
                img = openpyxl.drawing.image.Image(safe_image_path)
                ws.cell(row=irow, column=1).value = ''  # 清空原本的文字（檔名）
                img.width = 80
                img.height = 100
                img.anchor = 'A' + str(irow)
                ws.add_image(img)
            else:
                print(f"圖片不存在: {JPG1}")
        except Exception as e:
            print(f"插入圖片失敗 {JPG1}: {e}")
            continue

    ws.column_dimensions['A'].width = 15
    ws.column_dimensions['B'].width = 15
    wb.save(filename)
    return filename


def UPDATE_BALANCE(FILENAME, base_qs, sheetname, valuelist):
    from openpyxl.utils.dataframe import dataframe_to_rows
    import openpyxl
    import pandas as pd

    df = pd.DataFrame.from_records(base_qs)
    df = df[valuelist]

    wb = openpyxl.load_workbook(FILENAME)
    ws = wb[sheetname]

    for row in ws.iter_rows(min_row=2):
        for cell in row:
            cell.value = None

    rows = dataframe_to_rows(df, index=False)

    for r_idx, row in enumerate(rows, 1):
        if r_idx == 1:
            continue

        for c_idx, value in enumerate(row, 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            field = valuelist[c_idx - 1]

            cell.value = value

            if field in ('poqty_int', 'PRICE', 'AMT',"qc_qty","qcamt_float","qty_int", "prd_f_int"):
                cell.number_format = '0.00' if field in ('PRICE', 'AMT') else '0'
            elif field in ('buy_date', 'crd_date'):
                cell.number_format = 'yyyy/mm/dd'

    wb.save(FILENAME)
    wb.close
    return


def UPDATE_FROMSERVER(FILENAME, df, sheetname, valuelist):
    from openpyxl.utils.dataframe import dataframe_to_rows
    try:
        wb = openpyxl.load_workbook(FILENAME)
    except:
        print(f"Can't open the {FILENAME} FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF")

    # index of [sheet_name] sheet
    # idx = wb.sheetnames.index(sheetname)
    # remove [sheet_name]
    # old versions: wb.remove(writer.book.worksheets[idx])
    # for new versions, tested with 3.0.3
    # ws = wb.get_sheet_by_name(sheet_name)
    ws = wb[sheetname]
    wb.remove(ws)

    # create an empty sheet [sheet_name] using old index
    # wb.create_sheet(sheetname, idx)
    ws = wb.create_sheet()
    ws.title = sheetname

    rows = dataframe_to_rows(df, index=False)
    # 要刪掉原有的記錄

    for r_idx, row in enumerate(rows, 1):
        for c_idx, value in enumerate(row, 1):
            print(f"row {row} FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF")
            ws.cell(row=r_idx, column=c_idx).value = value

    wb.save(FILENAME)
    wb.close
    print(f"成功更新了 {FILENAME} 文件FFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFF")
    return


def File_download(sourcefile, targefile):
    response = StreamingHttpResponse(readFile(sourcefile))
    response['Content-Type'] = 'application/octet-stream'
    response['Content-Disposition'] = 'attachment;filename="{0}"'.format(targefile)
    return response


def pdf2image1(path, pic_path, pre):
    checkIM = r"/Subtype(?= */Image)"
    pdf = fitz.open(path)
    lenXREF = pdf.xref_length()
    count = 1
    for i in range(1, lenXREF):
        text = pdf.xref_object(i)
        isImage = re.search(checkIM, text)
        if not isImage:
            continue
        # pix = pdf[i].get_pixmap(matrix=fitz.Matrix(3, 3))
        pix = fitz.Pixmap(pdf, i)
        # pix.tobytes("jpg")

        new_name = pre + f"{count}.jpg"
        # 先生成展開的PNG, 每個文件後面加序號
        # pix.writePNG(os.path.join(pic_path, new_name))
        pix.save(os.path.join(pic_path, new_name), 'jpg')
        # pix.save(os.path.join(pic_path, new_name), 'png')

        count += 1
        pix = None


def load_spcepic(style):
    # path 可以服務器的最基礎路徑
    styledir = os.path.join(settings.MEDIA_ROOT, 'style_spec', style)
    mediadir = os.path.join('style_spec', style)
    fileslist = []

    if os.path.exists(styledir):  # 判断是否存在文件夹如果不存在则创建为文件夹
        for root, dirs, files in os.walk(styledir):
            for item in files:
                fileslist.append(os.path.join(mediadir, item))
            # print(root, dirs, files,path,'aaaaaaaaaaaaaaaa')
        # files = os.listdir(styledir)

    return fileslist


def save_spcepic(style_text, files):
    # 先檢查款式目錄
    styledir = os.path.join(settings.MEDIA_ROOT, 'style_spec', style_text)
    if not os.path.exists(styledir):  # 判断是否存在文件夹如果不存在则创建为文件夹
        print('NOT EXIST')
        try:
            # shutil.rmtree(styledir)
            os.makedirs(styledir)
        except FileExistsError:
            print("檔案已存在。")
            # 權限不足的例外處理
        except PermissionError:
            print("權限不足。")

    if os.path.exists(styledir):  # 判断是否存在文件夹如果不存在则创建为文件夹
        for myroot, mydirs, myfiles in os.walk(styledir):
            for item in myfiles:  # item is filename,files is array of filename
                needtodelete = True
                for str in files:  # files 准備上傳的文件
                    if item == os.path.split(str)[1]:
                        needtodelete = False
                        break
                if needtodelete:
                    try:
                        os.remove(os.path.join(settings.MEDIA_ROOT, 'style_spec', style_text, item))
                    except:
                        continue
                    # 全部刪除後有問題
                    # print(os.path.split(str)[1], 'aaaaaaaaaaaaaaaaaaaa',item)
                    # #print(files, 'files')
                    # if item  os.path.split(str)[1]:
                    #     print(os.path.split(str)[1],item)
                    #     try:
                    #         os.remove(os.path.join(settings.MEDIA_ROOT, 'style_spec',style_text,item))
                    #     except:
                    #         continue
                # count=int(item.split('_')[1].split('.')[0])
                # if not item in files:
                #     os.remove(os.path.join(settings.MEDIA_ROOT, 'style_spec',style,item))

    for i in range(0, len(files)):
        src = files[i]
        ext = os.path.splitext(src)[1]
        # 款式名不包括#
        UUID4 = '{}'.format(uuid.uuid4())[:8]
        dst = os.path.join(settings.MEDIA_ROOT, 'style_spec', style_text, style_text + '_' + UUID4 + ext)
        if not os.path.isfile(dst):
            shutil.move(src, dst)
    # folder = os.path.exists(path)
    # if not folder:  # 判断是否存在文件夹如果不存在则创建为文件夹
    #     os.makedirs(path)
    # if os.path.isdir(folderpath):
    #     if os.path.isfile(filepath):

    return 'OK'


def string_to_boolean(s):
    """将字符串 "True" 和 "False" 转换为布尔值。"""
    if s:
        return 1
    else:
        return 0


# 生成唯一序号 的代替
# unique_id = str(uuid.uuid4())
class UniqueIDGenerator:  # 唯一码
    def __init__(self):
        self.lock = threading.Lock()
        self.last_timestamp = 0
        self.counter = 0

    def generate(self):
        with self.lock:
            timestamp = int(time.time() * 1000)  # 毫秒级时间戳
            if timestamp == self.last_timestamp:
                self.counter += 1
            else:
                self.last_timestamp = timestamp
                self.counter = 0
            return f"{timestamp}{self.counter:04d}"  # 格式化：时间戳 + 计数器

    def generatepki(self):
        with self.lock:
            # 获取当前时间并格式化为 YYYYMMDDHHMMSS
            current_time = datetime.datetime.now()
            timestamp = current_time.strftime("%Y%m%d%H%M%S")  # 格式：20250331123045

            # 比较当前时间戳和上一次时间戳
            if timestamp == self.last_timestamp:
                self.counter += 1
            else:
                self.last_timestamp = timestamp
                self.counter = 1

            # 返回格式化的唯一序号：日期时间 + 4位计数器
            return f"{timestamp}{self.counter:04d}"


# def get_unique_from_df(dforg,dfvalue,field1,field2):
#     resultsarray = {}
#     for key in dfvalue:
#         val = dfvalue[v]
#         resultrow = df.loc[(dforg[field1] == key) & (dforg[field2] == val)].to_dict(orient='records')[0]
#         resultsarray[key] = resultrow
#     result = pd.DataFrame(resultsarray)
#     return result

# print(gap_time(start_date,end_date))


FAC_ALL = get_faclist('PKI')  # ['A', 'B', 'C', 'PRE', 'PKI','EAP']
FAC_VN = get_faclist(
    'ALL')  # ['A', 'B', 'C', 'LA', 'PRE', 'EAP','TBA', 'PKI', 'D', 'OM', 'OM4', 'OM5', 'OM6', 'OM7', 'OM8', 'OM9', '美心', '恩典']
FAC_EIFFIC = 0.9474  # 每迥加班4晚1.5小時   轉款 95%未加
CATOLOG_ALL = ['DG', 'MDB1', 'MDB2', 'MDB3', 'MDB4', 'KBL', 'MKT', 'MR', 'WORKLINE']

# for root, dir, files in os.walk('/path/to/files/'):
#     for filename in files:
#         with open(os.path.join(root, filename)) as f:
#             for line in f:
#                 # process line here
#
#                 root, dir, files = next(os.walk('/path/'))  #第一層
# 对于大文件，一次需要读取一部分，但又无法一次全部读取到内存的，可以分chunk读取。只需要在.read(n)中提供需要读取的字节数即可。如果读取的是ASCII字符，那么n是多少就会读取多少字母。如果读取的是中文这种多字节的字符，那么就需要使用'rb'模式，首先读取二进制流，然后.decode()为相应的编码。
#
# def chunk_generator(size):
#     with open('test.txt') as f:
#         chunk = f.read(size)
#         yield chunk
#         while chunk:
#             chunk = f.read(size)
#             yield chunk
# 在Python 3.8及以上的版本中，可以使用海象运算符:=的语法（将值赋给一个表达式中的变量）。
#
# def chunk_generator(size):
#     with open('test.txt') as f:
#         while chunk := f.read(size):
#             yield chunk
# 在使用时可以用for循环依次载入处理各个chunk：
#
# for c in chunk_generator(1000000):
#     process(c)
# 或者通过next()一次读取一个：
#
# chunk_iter = chunk_generator(1000000)
# c = next(chunk_iter)
#
# 因为pandas内置了分chunk读取的功能，使用起来很方便：
#
# import pandas as pd
#
# chunksize = 1000000
# with pd.read_csv('text.csv', chunksize=chunksize) as reader:
#     for chunk in reader:
#         process(chunk)

# __exact
# 精确等于
# like
# 'aaa'
# __iexact
# 精确等于
# 忽略大小写
# ilike
# 'aaa'
# __contains
# 包含
# like
# '%aaa%'
# __icontains
# 包含
# 忽略大小写
# ilike
# '%aaa%'，但是对于sqlite来说，contains的作用效果等同于icontains。
# __gt
# 大于
# __gte
# 大于等于
# __lt
# 小于
# __lte
# 小于等于
# __in
# 存在于一个list范围内
# __startswith
# 以...开头
# __istartswith
# 以...开头
# 忽略大小写
# __endswith
# 以...结尾
# __iendswith
# 以...结尾，忽略大小写
# __range
# 在...范围内
# __year
# 日期字段的年份
# __month
# 日期字段的月份
# __day
# 日期字段的日
# __isnull = True / False
# __isnull = True
