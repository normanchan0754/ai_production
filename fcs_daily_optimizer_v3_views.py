import json
from datetime import date

from django.apps import apps
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET, require_POST


@require_GET
def fcs_daily_group_optimize_v3_api(request):
    """V3 CRD-near optimizer preview API; read-only and independent from V2."""
    from .fcs_group_optimizer_v3 import build_fcs_group_optimize_v3_preview

    try:
        result = build_fcs_group_optimize_v3_preview(
            factory=request.GET.get("fty_text", ""),
            group=request.GET.get("group_text", ""),
            style=request.GET.get("style_text", ""),
            date_from=request.GET.get("date_from", ""),
            date_to=request.GET.get("date_to", ""),
            locked_only=request.GET.get("locked_only", "") == "1",
            aps_file_id=request.GET.get("aps_file_id", ""),
            objective=request.GET.get("objective", "CRD"),
        )
        return JsonResponse(
            {"ok": True, **result},
            json_dumps_params={"ensure_ascii": False},
        )
    except ValidationError as exc:
        return JsonResponse(
            {"ok": False, "error": "；".join(exc.messages)}, status=400
        )
    except Exception as exc:
        return JsonResponse(
            {"ok": False, "error": f"GROUP OPTIMIZE V3 預覽失敗：{exc}"},
            status=500,
        )


@require_POST
def fcs_daily_group_optimize_v3_confirm_api(request):
    """Recalculate the V3 preview and atomically write the result to Fcs_Dialy."""
    from .fcs_group_optimizer_v3 import build_fcs_group_optimize_v3_preview

    try:
        payload = json.loads(request.body or "{}")
        factory = str(payload.get("fty_text") or "").strip()
        group = str(payload.get("group_text") or "").strip()
        style = str(payload.get("style_text") or "").strip()
        date_from = str(payload.get("date_from") or "").strip()
        date_to = str(payload.get("date_to") or "").strip()
        aps_file_id = str(payload.get("aps_file_id") or "").strip()
        objective = str(payload.get("objective") or "CRD").strip().upper()
        locked_only = bool(payload.get("locked_only", False))
        if objective not in {"CRD", "MIN_SWITCH"}:
            raise ValidationError("V3 優化目標無效。")
        if locked_only:
            raise ValidationError("ONLY LOCK 篩選模式不可執行寫入，請先取消 ONLY LOCK。")
        if not factory or not group or not date_from or not date_to or not aps_file_id:
            raise ValidationError("缺少工廠、GROUP、日期範圍或 APS FILE。")

        FcsDaily = apps.get_model("pki", "Fcs_Dialy")
        StyleSetting = apps.get_model("ai_production", "StyleSchedulingSetting")

        with transaction.atomic():
            # Lock the complete target slice before recalculating; preview data is
            # never trusted from the browser.
            source_rows = list(FcsDaily.objects.select_for_update().filter(
                fty_text=factory,
                group_text=group,
                prod_date__range=(date_from, date_to),
            ).order_by("prod_date", "sequence", "id"))
            if not source_rows:
                raise ValidationError("目前日期範圍沒有 FCS DAILY 記錄。")
            source_by_id = {row.pk: row for row in source_rows}

            result = build_fcs_group_optimize_v3_preview(
                factory=factory, group=group, style=style,
                date_from=date_from, date_to=date_to,
                locked_only=locked_only, aps_file_id=aps_file_id,
                objective=objective,
            )

            if result.get("unallocated_count", 0) or result.get("unallocated"):
                raise ValidationError(
                    f"V3 尚有 {result.get('unallocated_count', len(result.get('unallocated', [])))} 筆 PO 未排，取消確認；沒有寫入任何資料。"
                )

            if objective == "MIN_SWITCH" and result.get("po_crd_risk_count", 0):
                raise ValidationError(
                    f"換款優化結果有 {result['po_crd_risk_count']} 筆 PO 未能符合 CRD，取消確認；沒有寫入資料。"
                )

            if not result.get("lock_audit", {}).get("ok", False):
                raise ValidationError("V3 LOCK 稽核未通過，停止寫入。")

            # 最後一道寫入防線：絕不允許零工時或無效的 NEW / CO 記錄進入 FCS DAILY。
            for event in result.get("switch_events", []):
                switch_type = str(event.get("switch_type") or "").strip().upper()
                switch_hours = float(event.get("hours") or 0)
                if switch_type not in {"NEW", "CO"}:
                    raise ValidationError(
                        f"{event.get('date', '')} 的換款類型無效，停止寫入。"
                    )
                if switch_hours <= 0 or not event.get("to_style"):
                    raise ValidationError(
                        f"{event.get('date', '')} {event.get('to_style', '')} "
                        "的 NEW / CO 換款工時不大於 0 或款式資料不完整，停止寫入。"
                    )

            if result.get("after_over_capacity_days", 0):
                raise ValidationError("優化結果仍有超產能日期，停止寫入。")
            if not result.get("capacity_audit_ok", False):
                raise ValidationError("每日容量稽核不一致，停止寫入。")
            # Fixed PO / fixed switch rows are kept exactly as they are.
            fixed_ids = {
                int(item["id"])
                for item in result.get("capacity_audit", [])
                if item.get("id") not in (None, "")
                and item.get("category") in {"FIXED_PO", "FIXED_SWITCH"}
            }
            locked_style_keys = set(
                StyleSetting.objects.filter(
                    fty_text=factory, locked_bool=True
                ).values_list("Similar_text", flat=True)
            )
            protected_ids = {
                row.pk for row in source_rows
                if row.locked_bool
                or str(row.Similar_text or "").strip() in locked_style_keys
            }
            if not protected_ids.issubset(fixed_ids):
                raise ValidationError("固定排程保護檢查失敗，沒有修改任何資料。")

            moved_ids = {
                int(item["id"]) for item in result.get("moved_rows", [])
            }
            expected_movable_ids = {
                row.pk for row in source_rows
                if str(row.style_text or "").strip().upper() not in {"", "BLANK"}
                and not row.is_switch_record
                and row.pk not in fixed_ids
            }

            batches = result.get("batches", [])
            allocated_by_id = {}
            for batch in batches:
                batch_id = int(batch["id"])
                allocated_by_id.setdefault(batch_id, 0.0)
                allocated_by_id[batch_id] += float(batch.get("qty") or 0)
            unallocated_ids = {
                int(item["id"])
                for item in result.get("unallocated", [])
                if item.get("id") not in (None, "")
            }

            # moved_rows 只包含至少安排了一個批次的 PO；
            # 完全未安排的 PO 只會出現在 unallocated。
            # 兩者合併後才是完整的可移動 PO 清單。
            represented_ids = moved_ids | unallocated_ids
            if represented_ids != expected_movable_ids:
                missing_ids = sorted(expected_movable_ids - represented_ids)
                extra_ids = sorted(represented_ids - expected_movable_ids)
                raise ValidationError(
                    "優化結果 PO 清單不一致，停止寫入。"
                    f"缺少 ID：{missing_ids[:10]}；多出 ID：{extra_ids[:10]}"
                )
            if not set(allocated_by_id).issubset(expected_movable_ids):
                raise ValidationError("排產批次包含非可移動 PO，停止寫入。")

            # 所有可移動原始 PO 都要先刪除，再只寫回實際已安排的批次；
            # 完全未安排 PO 不會被寫回 FCS_DAILY。
            movable_ids = expected_movable_ids
            if movable_ids.intersection(protected_ids):
                raise ValidationError("優化結果包含 LOCK 記錄，停止寫入。")
            for row_id in movable_ids:
                original_qty = float(source_by_id[row_id].qty_int or 0)
                allocated_qty = allocated_by_id.get(row_id, 0.0)
                if allocated_qty < -0.02 or allocated_qty > original_qty + 0.02:
                    raise ValidationError(
                        f"PO 記錄 {row_id} 的已安排數量超出原數量，停止寫入。"
                    )
                if row_id in unallocated_ids and allocated_qty >= original_qty - 0.02:
                    raise ValidationError(
                        f"PO 記錄 {row_id} 的未安排清單與批次數量不一致，停止寫入。"
                    )

            # =====================================================
            # 先清除當前 GROUP + 日期 + STYLE FILTER 範圍內的舊排程
            # 只刪除可重建 PO 及未鎖定的 NEW / CO 記錄
            # =====================================================

            delete_ids = set(movable_ids)

            def matches_current_style_filter(row):
                return (
                    not style
                    or style.casefold() in str(row.style_text or "").casefold()
                )

            for row in source_rows:
                # BLANK 代表原排程中的空檔，必須清除後才能重新整理排程。
                # BLANK 沒有款式歸屬，因此不受 STYLE FILTER 限制；
                # 但仍保留明確 LOCK / STYLE LOCK 保護的記錄。
                if (
                    str(row.style_text or "").strip().upper() == "BLANK"
                    and row.pk not in protected_ids
                ):
                    delete_ids.add(row.pk)
                    continue

                # NEW / CO：只刪除目前 STYLE FILTER 範圍內、
                # 且未被 LOCK / STYLE LOCK 保護的換款記錄。
                if (
                    row.is_switch_record
                    and row.pk not in fixed_ids
                    and row.pk not in protected_ids
                    and matches_current_style_filter(row)
                ):
                    delete_ids.add(row.pk)

            # 安全檢查：所有待刪除記錄必須屬於本次鎖定的來源範圍。
            source_ids = {row.pk for row in source_rows}
            if not delete_ids.issubset(source_ids):
                raise ValidationError("刪除範圍檢查失敗，停止寫入。")

            # LOCK / STYLE LOCK 不可被刪除。
            if delete_ids.intersection(protected_ids):
                raise ValidationError(
                    "刪除範圍包含 LOCK 或 STYLE LOCK 記錄，停止寫入。"
                )

            # Sequence new records after every retained row on the same date.
            next_sequence = {}
            for row in source_rows:
                if row.pk in delete_ids or not row.prod_date:
                    continue
                next_sequence[row.prod_date] = max(
                    next_sequence.get(row.prod_date, 0), int(row.sequence or 0)
                )

            def next_seq(day):
                next_sequence[day] = next_sequence.get(day, 0) + 1
                return next_sequence[day]

            def clone_values(source):
                return {
                    field.attname: getattr(source, field.attname)
                    for field in FcsDaily._meta.concrete_fields
                    if not field.primary_key
                }

            new_objects = []
            batches_by_day = {}
            for batch in batches:
                batches_by_day.setdefault(batch["date"], []).append(batch)

            # Switch records are placed before the production batches of that day.
            for event in result.get("switch_events", []):
                day = date.fromisoformat(event["date"])
                # 跨日換款的前幾天可能只有 NEW / CO，尚未有 PO 生產批次；
                # 以同一次目標款式的實際生產 PO 作為換款記錄模板。
                matching = next((
                    batch for batch in batches
                    if str(batch.get("similar") or "").strip()
                    == str(event.get("to_style") or "").strip()
                ), None)
                if matching is None:
                    raise ValidationError(
                        f"{event['date']} 的換款記錄找不到對應生產 PO，停止寫入。"
                    )
                # 換款事件以第一筆實際生產 PO 的 order_id 為歸屬。
                # 若該 PO 仍有未安排數量，該 PO 的 NEW / CO 一併不寫入。
                if int(matching["id"]) in unallocated_ids:
                    continue
                source = source_by_id[int(matching["id"])]
                values = clone_values(source)
                switch_row = FcsDaily(**values)
                switch_row.prod_date = day
                switch_row.pmon_str = day.strftime("%Y%m")
                switch_row.sequence = next_seq(day)
                switch_row.qty_int = 0
                switch_row.dailyqty_int = 0
                switch_row.quantity_int = 0
                switch_row.aps_qty_int = 0
                switch_row.target_qty = 0
                switch_row.pcs = 0
                switch_row.fobamt_float = 0
                switch_row.ieamt_float = 0
                switch_row.hours_used = float(event.get("hours") or 0)
                switch_row.switch_time = float(event.get("hours") or 0)
                switch_row.is_switch_record = True
                switch_row.switch_type = str(event.get("switch_type") or "").upper()
                switch_row.locked_bool = False
                switch_row.locked_at = None
                switch_row.locked_by = ""
                new_objects.append(switch_row)

            for batch in batches:
                source = source_by_id[int(batch["id"])]
                original_qty = float(source.qty_int or 0)
                piece_qty = float(batch.get("qty") or 0)
                if original_qty <= 0 or piece_qty <= 0:
                    raise ValidationError("排產批次數量無效，停止寫入。")
                ratio = piece_qty / original_qty
                day = date.fromisoformat(batch["date"])
                values = clone_values(source)
                new_row = FcsDaily(**values)
                new_row.prod_date = day
                new_row.pmon_str = day.strftime("%Y%m")
                new_row.sequence = next_seq(day)
                new_row.qty_int = piece_qty
                new_row.dailyqty_int = float(source.dailyqty_int or 0) * ratio
                new_row.target_qty = float(source.target_qty or 0) * ratio
                new_row.pcs = float(source.pcs or 0) * ratio
                new_row.fobamt_float = float(source.fobamt_float or 0) * ratio
                new_row.ieamt_float = float(source.ieamt_float or 0) * ratio
                new_row.hours_used = float(batch.get("hours") or 0)
                new_row.is_switch_record = False
                new_row.switch_type = ""
                new_row.locked_bool = False
                new_row.locked_at = None
                new_row.locked_by = ""
                new_objects.append(new_row)

            # =====================================================
            # 依 APS_CONFIRM 規則，為優化後仍有剩餘產能的工作日補上 BLANK
            # BLANK 排在當日 PO / NEW / CO 之後，並填滿剩餘工時。
            # =====================================================
            template_source = source_rows[0]
            blank_efficiency = float(result.get("daily_capacity_hours") or 0) / 9 / 9.5
            blank_tolerance = 0.001

            for day_row in result.get("daily_capacity", []):
                day = date.fromisoformat(day_row["date"])
                daily_capacity = float(day_row.get("capacity_hours") or 0)
                used_hours = float(day_row.get("total_hours") or 0)
                used_hours = min(daily_capacity, max(0.0, used_hours))
                blank_hours = daily_capacity - used_hours

                if blank_hours <= blank_tolerance:
                    continue

                values = clone_values(template_source)
                blank_row = FcsDaily(**values)
                blank_row.fty_text = factory
                blank_row.group_text = group
                blank_row.style_text = "BLANK"
                blank_row.Similar_text = "BLANK"
                blank_row.buy_text = "GROUP"
                blank_row.mpo_text = ""
                blank_row.order_id = ""
                blank_row.prod_date = day
                blank_row.pmon_str = day.strftime("%Y%m")
                blank_row.pocrd_date = date(2099, 12, 31)
                blank_row.crd_month = "209912"
                blank_row.package_text = "BLANK"
                blank_row.sequence = next_seq(day)
                blank_row.qty_int = blank_hours * blank_efficiency
                blank_row.dailyqty_int = 1
                blank_row.aps_qty_int = 0
                blank_row.capacity_per_hour = 1
                blank_row.efficiency = blank_efficiency
                blank_row.pcs = 1
                blank_row.target_qty = 1
                blank_row.fob_float = 0
                blank_row.fobamt_float = 0
                blank_row.ieamt_float = 0
                blank_row.target_fob = 0
                blank_row.hours_used = blank_hours
                blank_row.switch_time = 0
                blank_row.is_switch_record = False
                blank_row.switch_type = ""
                blank_row.locked_bool = False
                blank_row.locked_at = None
                blank_row.locked_by = ""
                new_objects.append(blank_row)

            if delete_ids:
                FcsDaily.objects.filter(
                    fty_text=factory, group_text=group,
                    prod_date__range=(date_from, date_to),
                    pk__in=delete_ids,
                ).delete()
            if new_objects:
                FcsDaily.objects.bulk_create(new_objects, batch_size=500)

        return JsonResponse({
            "ok": True,
            "factory": factory,
            "group": group,
            "deleted_rows": len(delete_ids),
            "created_rows": len(new_objects),
            "production_rows": len(batches),
            "switch_rows": len(result.get("switch_events", [])),
            "allocated_qty": result.get("allocated_qty", 0),
            "allocated_hours": result.get("allocated_hours", 0),
            "after_switch_count": result.get("after_switch_count", 0),
        }, json_dumps_params={"ensure_ascii": False})
    except ValidationError as exc:
        return JsonResponse({"ok": False, "error": "；".join(exc.messages)}, status=400)
    except Exception as exc:
        return JsonResponse(
            {"ok": False, "error": f"FCS DAILY 寫入失敗：{exc}"},
            status=500,
        )
