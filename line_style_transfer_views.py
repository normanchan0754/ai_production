from __future__ import annotations

import hashlib
import json
from datetime import date
from decimal import Decimal, InvalidOperation

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from .models import ProductionLineStyle, StyleSchedulingSetting


MAX_PACKAGE_BYTES = 2 * 1024 * 1024
SCHEMA_VERSION = 1
LINE_FIELDS = {
    "fty_text", "line_name", "workers", "style_text", "Similar_text",
    "style_available_date", "capacity_per_hour", "ie_rate", "switch_time",
    "LINE_PRIORITY", "optimize",
}
SETTING_FIELDS = {
    "fty_text", "Similar_text", "IE", "STYLE_IMPORTANCE",
    "IS_CAPACITY_PRIORITY", "IS_ASCENDING", "locked_bool", "grace_period",
    "sort_order",
}


class TransferError(ValueError):
    pass


def _canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _line_row(row):
    return {
        "fty_text": row.fty_text,
        "line_name": row.line_name,
        "workers": row.workers,
        "style_text": row.style.style_text if row.style_id else "",
        "Similar_text": row.Similar_text,
        "style_available_date": row.style_available_date.isoformat() if row.style_available_date else None,
        "capacity_per_hour": str(row.capacity_per_hour),
        "ie_rate": str(row.ie_rate),
        "switch_time": row.switch_time,
        "LINE_PRIORITY": row.LINE_PRIORITY,
        "optimize": row.optimize,
    }


def _setting_row(row):
    return {
        "fty_text": row.fty_text,
        "Similar_text": row.Similar_text,
        "IE": str(row.IE) if row.IE is not None else None,
        "STYLE_IMPORTANCE": row.STYLE_IMPORTANCE,
        "IS_CAPACITY_PRIORITY": row.IS_CAPACITY_PRIORITY,
        "IS_ASCENDING": row.IS_ASCENDING,
        "locked_bool": row.locked_bool,
        "grace_period": row.grace_period,
        "sort_order": row.sort_order,
    }


def _line_key(row):
    return row["fty_text"], row["line_name"], row["Similar_text"]


def _setting_key(row):
    return row["fty_text"], row["Similar_text"]


def _package():
    payload = {
        "schema_version": SCHEMA_VERSION,
        "entity": "LINE_STYLE",
        "generated_at": date.today().isoformat(),
        "production_line_styles": [
            _line_row(row) for row in ProductionLineStyle.objects.select_related("style").all()
        ],
        "style_scheduling_settings": [
            _setting_row(row) for row in StyleSchedulingSetting.objects.all()
        ],
    }
    checksum = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    return {"payload": payload, "sha256": checksum}


def _as_int(value, label):
    if isinstance(value, bool) or not isinstance(value, int):
        raise TransferError(f"{label} 必須是整數。")
    return value


def _as_bool(value, label):
    if not isinstance(value, bool):
        raise TransferError(f"{label} 必須是布林值。")
    return value


def _validate_package(package):
    if not isinstance(package, dict) or not isinstance(package.get("payload"), dict):
        raise TransferError("資料包格式錯誤，缺少 payload。")
    payload = package["payload"]
    checksum = hashlib.sha256(_canonical_json(payload).encode("utf-8")).hexdigest()
    if not isinstance(package.get("sha256"), str) or package["sha256"] != checksum:
        raise TransferError("資料包校驗碼不符，檔案可能不完整或已被修改。")
    if payload.get("schema_version") != SCHEMA_VERSION or payload.get("entity") != "LINE_STYLE":
        raise TransferError("資料包版本或類型不支援。")
    lines = payload.get("production_line_styles")
    settings = payload.get("style_scheduling_settings")
    if not isinstance(lines, list) or not isinstance(settings, list):
        raise TransferError("資料包缺少產線款式或同款排程資料清單。")

    clean_lines = []
    seen_lines = set()
    for raw in lines:
        if not isinstance(raw, dict) or set(raw) != LINE_FIELDS:
            raise TransferError("產線款式資料欄位不完整或包含不支援的欄位。")
        try:
            row = {
                "fty_text": str(raw["fty_text"]),
                "line_name": str(raw["line_name"]),
                "workers": _as_int(raw["workers"], "工人人數"),
                "style_text": str(raw["style_text"] or ""),
                "Similar_text": str(raw["Similar_text"] or ""),
                "style_available_date": date.fromisoformat(raw["style_available_date"]).isoformat() if raw["style_available_date"] else None,
                "capacity_per_hour": str(Decimal(str(raw["capacity_per_hour"]))),
                "ie_rate": str(Decimal(str(raw["ie_rate"]))),
                "switch_time": _as_int(raw["switch_time"], "轉款系數"),
                "LINE_PRIORITY": _as_int(raw["LINE_PRIORITY"], "產線優先級"),
                "optimize": _as_bool(raw["optimize"], "是否參與優化"),
            }
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise TransferError(f"產線款式資料格式錯誤：{exc}")
        if not row["fty_text"].strip() or not row["line_name"].strip():
            raise TransferError("產線款式資料缺少工廠或產線名稱。")
        key = _line_key(row)
        if key in seen_lines:
            raise TransferError(f"資料包有重複產線識別值：{key}。")
        seen_lines.add(key)
        instance = ProductionLineStyle(**{k: v for k, v in row.items() if k != "style_text"})
        try:
            instance.full_clean(exclude=["style"], validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            raise TransferError(f"產線款式資料未通過欄位檢查：{exc.message_dict}")
        clean_lines.append(row)

    clean_settings = []
    seen_settings = set()
    for raw in settings:
        if not isinstance(raw, dict) or set(raw) != SETTING_FIELDS:
            raise TransferError("同款排程設定欄位不完整或包含不支援的欄位。")
        try:
            row = {
                "fty_text": str(raw["fty_text"]),
                "Similar_text": str(raw["Similar_text"]),
                "IE": str(Decimal(str(raw["IE"]))) if raw["IE"] not in (None, "") else None,
                "STYLE_IMPORTANCE": _as_int(raw["STYLE_IMPORTANCE"], "款式重要性"),
                "IS_CAPACITY_PRIORITY": _as_bool(raw["IS_CAPACITY_PRIORITY"], "產能優先"),
                "IS_ASCENDING": _as_bool(raw["IS_ASCENDING"], "正序排產"),
                "locked_bool": _as_bool(raw["locked_bool"], "鎖定狀態"),
                "grace_period": _as_int(raw["grace_period"], "寬限期"),
                "sort_order": _as_int(raw["sort_order"], "顯示順序"),
            }
        except (ValueError, TypeError, InvalidOperation) as exc:
            raise TransferError(f"同款排程設定格式錯誤：{exc}")
        if not row["fty_text"].strip() or not row["Similar_text"].strip():
            raise TransferError("同款排程設定缺少工廠或同款識別值。")
        key = _setting_key(row)
        if key in seen_settings:
            raise TransferError(f"資料包有重複同款設定識別值：{key}。")
        seen_settings.add(key)
        instance = StyleSchedulingSetting(**row)
        try:
            instance.full_clean(validate_unique=False, validate_constraints=False)
        except ValidationError as exc:
            raise TransferError(f"同款排程設定未通過欄位檢查：{exc.message_dict}")
        clean_settings.append(row)
    return {**payload, "production_line_styles": clean_lines, "style_scheduling_settings": clean_settings}


def _read_package(upload):
    if not upload:
        raise TransferError("請先選擇 LINE_STYLE 資料包。")
    if upload.size > MAX_PACKAGE_BYTES:
        raise TransferError("資料包超過 2 MB 上限。")
    try:
        package = json.loads(upload.read().decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise TransferError("資料包不是有效的 UTF-8 JSON 檔案。")
    return package, _validate_package(package)


def _target_snapshot(for_update=False):
    lines = ProductionLineStyle.objects.all()
    settings_rows = StyleSchedulingSetting.objects.all()
    if for_update:
        lines = lines.select_for_update()
        settings_rows = settings_rows.select_for_update()
    else:
        lines = lines.select_related("style")
    line_rows = [_line_row(row) for row in lines]
    setting_rows = [_setting_row(row) for row in settings_rows]
    _assert_unique(line_rows, _line_key, "目標端產線款式")
    _assert_unique(setting_rows, _setting_key, "目標端同款排程設定")
    return line_rows, setting_rows


def _assert_unique(rows, key_func, label):
    keys = [key_func(row) for row in rows]
    if len(keys) != len(set(keys)):
        raise TransferError(f"{label}有重複識別值，請先整理後再匯入。")


def _fingerprint(lines, settings_rows):
    snapshot = {
        "production_line_styles": sorted(lines, key=_line_key),
        "style_scheduling_settings": sorted(settings_rows, key=_setting_key),
    }
    return hashlib.sha256(_canonical_json(snapshot).encode("utf-8")).hexdigest()


def _diff(source_rows, target_rows, key_func):
    source = {key_func(row): row for row in source_rows}
    target = {key_func(row): row for row in target_rows}
    create_keys = source.keys() - target.keys()
    update_keys = {
        key for key in source.keys() & target.keys()
        if _canonical_json(source[key]) != _canonical_json(target[key])
    }
    return {"create": len(create_keys), "update": len(update_keys)}


def _style_ids(lines):
    names = {row["style_text"].strip() for row in lines if row["style_text"].strip()}
    if not names:
        return {}
    StyleFTY = apps.get_model("pki", "Style_fty")
    matches = {}
    for pk, name in StyleFTY.objects.filter(style_text__in=names).values_list("pk", "style_text"):
        matches.setdefault(name, []).append(pk)
    missing = sorted(names - matches.keys())
    ambiguous = sorted(name for name, pks in matches.items() if len(pks) != 1)
    if missing or ambiguous:
        details = []
        if missing:
            details.append(f"目標端找不到款號 {missing[:10]}")
        if ambiguous:
            details.append(f"目標端款號不唯一 {ambiguous[:10]}")
        raise TransferError("；".join(details) + "；未匯入任何資料。")
    return {name: pks[0] for name, pks in matches.items()}


def _preview(payload):
    style_ids = _style_ids(payload["production_line_styles"])
    lines, settings_rows = _target_snapshot()
    return {
        "production_line_styles": _diff(payload["production_line_styles"], lines, _line_key),
        "style_scheduling_settings": _diff(payload["style_scheduling_settings"], settings_rows, _setting_key),
        "target_fingerprint": _fingerprint(lines, settings_rows),
        "style_count": len(style_ids),
    }


def _apply(payload, expected_fingerprint):
    style_ids = _style_ids(payload["production_line_styles"])
    with transaction.atomic():
        target_lines, target_settings = _target_snapshot(for_update=True)
        if _fingerprint(target_lines, target_settings) != expected_fingerprint:
            raise TransferError("目標端資料在預覽後有變更；沒有匯入，請重新預覽。")
        line_diff = _diff(payload["production_line_styles"], target_lines, _line_key)
        setting_diff = _diff(payload["style_scheduling_settings"], target_settings, _setting_key)
        for row in payload["production_line_styles"]:
            key = _line_key(row)
            defaults = {
                "workers": row["workers"],
                "style_id": style_ids.get(row["style_text"].strip()),
                "style_available_date": date.fromisoformat(row["style_available_date"]) if row["style_available_date"] else None,
                "capacity_per_hour": Decimal(row["capacity_per_hour"]),
                "ie_rate": Decimal(row["ie_rate"]),
                "switch_time": row["switch_time"],
                "LINE_PRIORITY": row["LINE_PRIORITY"],
                "optimize": row["optimize"],
            }
            ProductionLineStyle.objects.update_or_create(
                fty_text=key[0], line_name=key[1], Similar_text=key[2], defaults=defaults
            )
        for row in payload["style_scheduling_settings"]:
            key = _setting_key(row)
            defaults = {
                "IE": Decimal(row["IE"]) if row["IE"] is not None else None,
                "STYLE_IMPORTANCE": row["STYLE_IMPORTANCE"],
                "IS_CAPACITY_PRIORITY": row["IS_CAPACITY_PRIORITY"],
                "IS_ASCENDING": row["IS_ASCENDING"],
                "locked_bool": row["locked_bool"],
                "grace_period": row["grace_period"],
                "sort_order": row["sort_order"],
            }
            StyleSchedulingSetting.objects.update_or_create(
                fty_text=key[0], Similar_text=key[1], defaults=defaults
            )
    return {"production_line_styles": line_diff, "style_scheduling_settings": setting_diff}


@require_GET
def line_style_transfer_page(request):
    return render(request, "ai_production/line_style_transfer.html")


@require_GET
def line_style_transfer_export(request):
    package = _package()
    filename = f"LINE_STYLE_{package['payload']['generated_at']}.json"
    response = HttpResponse(_canonical_json(package), content_type="application/json; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@require_POST
def line_style_transfer_preview(request):
    try:
        _, payload = _read_package(request.FILES.get("package"))
        result = _preview(payload)
        return JsonResponse({
            "counts": result,
            "source_generated_at": payload.get("generated_at", ""),
        }, json_dumps_params={"ensure_ascii": False})
    except TransferError as exc:
        return JsonResponse({"error": str(exc)}, status=400, json_dumps_params={"ensure_ascii": False})


@require_POST
def line_style_transfer_apply(request):
    try:
        _, payload = _read_package(request.FILES.get("package"))
        expected = request.POST.get("target_fingerprint", "")
        if len(expected) != 64:
            raise TransferError("預覽資料遺失或無效，請重新預覽。")
        counts = _apply(payload, expected)
        return JsonResponse({"ok": True, "counts": counts}, json_dumps_params={"ensure_ascii": False})
    except TransferError as exc:
        return JsonResponse({"error": str(exc)}, status=400, json_dumps_params={"ensure_ascii": False})
    except Exception:
        return JsonResponse({"error": "匯入失敗，資料交易已回滾；請確認欄位與目標端款號。"}, status=400, json_dumps_params={"ensure_ascii": False})
