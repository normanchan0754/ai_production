import csv
import math
import re
from pathlib import Path
from statistics import median

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


SEASON_PHASE = {"SP": 1, "SU": 2, "FA": 3, "HO": 4}


def clean(value):
    return str(value or "").strip()


def number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def positive(value):
    value = number(value)
    return value if value is not None and value > 0 else None


def season_key(value):
    match = re.fullmatch(r"(SP|SU|FA|HO)(\d{2,4})", clean(value).upper())
    if not match:
        return None
    phase, year = match.groups()
    year = int(year)
    return (year + 2000 if year < 100 else year, SEASON_PHASE[phase])


def norm_type(value):
    value = clean(value)
    aliases = {
        "防水Goretex": "防水", "防水GORETEX": "防水",
        "防水 Goretex": "防水", "羽绒": "羽絨", "仿绒": "仿絨",
    }
    return aliases.get(value, value)


def waterproof(row):
    return norm_type(row.get("STYLE_FTY_TYPE")) == "防水" or norm_type(
        row.get("STYLE_FTY_ERP_TYPE")
    ) == "防水"


def read_rows(path):
    if not path.exists():
        raise CommandError(f"Missing required CSV: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def write_rows(path, fields, rows):
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def metric_distance(test, candidate):
    distances = [
        abs(math.log(test[field] / candidate[field]))
        for field in ("CMT", "UPH")
        if test[field] is not None and candidate[field] is not None
    ]
    return sum(distances) / len(distances) if distances else 2.0


def type_match(test, candidate):
    left = [test["STYLE_FTY_TYPE"], test["STYLE_FTY_ERP_TYPE"]]
    right = [candidate["STYLE_FTY_TYPE"], candidate["STYLE_FTY_ERP_TYPE"]]
    left = [x for x in left if x]
    right = [x for x in right if x]
    return bool(left and right and set(left).intersection(right))


def summarize(pairs):
    errors = [pred - actual for actual, pred in pairs]
    ape = [abs(error) / actual * 100 for (actual, _), error in zip(pairs, errors)]
    return {
        "N": len(pairs),
        "MAE_SECONDS": round(sum(abs(x) for x in errors) / len(errors), 2),
        "MAPE_PERCENT": round(sum(ape) / len(ape), 2),
        "WITHIN_15_PERCENT": round(sum(x <= 15 for x in ape) / len(ape) * 100, 2),
        "WITHIN_25_PERCENT": round(sum(x <= 25 for x in ape) / len(ape) * 100, 2),
        "BIAS_SECONDS": round(sum(errors) / len(errors), 2),
    }


class Command(BaseCommand):
    help = (
        "Compare waterproof similar-style selection rules on the same unseen-style "
        "test cohort. Reads reports CSV only; no database writes."
    )

    def handle(self, *args, **options):
        report_dir = Path(settings.BASE_DIR) / "reports"
        dataset = read_rows(report_dir / "Sewing_IE_Training_Dataset.csv")
        backtest = read_rows(report_dir / "Sewing_IE_Paired_Feature_Ablation_Detail.csv")

        history = []
        for raw in dataset:
            sk = season_key(raw.get("SEASON"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            target = positive(raw.get("TARGET_IE_SECONDS"))
            if not sk or not style or not target:
                continue
            cmt, uph = positive(raw.get("CMT")), positive(raw.get("UPH"))
            if cmt is None and uph is None:
                continue
            history.append({
                "SEASON": clean(raw.get("SEASON")).upper(), "SEASON_KEY": sk,
                "FACTORY_STYLE": style, "CUSTOMER": clean(raw.get("CUSTOMER")),
                "CMT": cmt, "UPH": uph,
                "STYLE_FTY_TYPE": norm_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": norm_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "TARGET_IE_SECONDS": target,
            })

        tests = []
        for raw in backtest:
            if clean(raw.get("FEATURE_SET")) != "BOTH_INPUTS" or clean(
                raw.get("MODEL")
            ) != "RANDOM_FOREST" or not waterproof(raw):
                continue
            sk = season_key(raw.get("TEST_SEASON"))
            actual = positive(raw.get("ACTUAL_IE_SECONDS"))
            rf = positive(raw.get("PREDICTED_IE_SECONDS"))
            style = clean(raw.get("FACTORY_STYLE")).upper()
            if not sk or not actual or not rf or not style:
                continue
            tests.append({
                "TEST_SEASON": clean(raw.get("TEST_SEASON")).upper(),
                "SEASON_KEY": sk, "FACTORY_STYLE": style,
                "CUSTOMER": clean(raw.get("CUSTOMER")),
                "CMT": positive(raw.get("CMT")), "UPH": positive(raw.get("UPH")),
                "STYLE_FTY_TYPE": norm_type(raw.get("STYLE_FTY_TYPE")),
                "STYLE_FTY_ERP_TYPE": norm_type(raw.get("STYLE_FTY_ERP_TYPE")),
                "ACTUAL": actual, "RF": rf,
            })
        if not tests:
            raise CommandError("No waterproof test rows found in paired feature ablation detail.")

        strategies = ("CURRENT_COMBINED", "SAME_CUSTOMER", "SAME_CUSTOMER_WATERPROOF",
                      "SAME_CUSTOMER_TYPE", "SAME_CUSTOMER_WATERPROOF_FALLBACK")
        top_ks = (3, 5, 10)
        detail = []
        grouped = {(s, k): [] for s in strategies for k in top_ks}

        for test in tests:
            eligible = [
                row for row in history
                if row["FACTORY_STYLE"] != test["FACTORY_STYLE"]
                and row["SEASON_KEY"] < test["SEASON_KEY"]
            ]
            latest = {}
            for row in eligible:
                old = latest.get(row["FACTORY_STYLE"])
                if old is None or row["SEASON_KEY"] > old["SEASON_KEY"]:
                    latest[row["FACTORY_STYLE"]] = row
            candidates = list(latest.values())
            same_customer = [r for r in candidates if r["CUSTOMER"] == test["CUSTOMER"]]
            same_customer_wp = [r for r in same_customer if (
                r["STYLE_FTY_TYPE"] == "防水" or r["STYLE_FTY_ERP_TYPE"] == "防水"
            )]
            same_customer_type = [r for r in same_customer if type_match(test, r)]

            def rank(rows, categorical=False):
                return sorted(rows, key=lambda r: (
                    metric_distance(test, r)
                    + (0.5 if categorical and not type_match(test, r) else 0),
                    -r["SEASON_KEY"][0], -r["SEASON_KEY"][1],
                ))

            ranked = {
                "CURRENT_COMBINED": sorted(candidates, key=lambda r: (
                    metric_distance(test, r)
                    + (0 if r["CUSTOMER"] == test["CUSTOMER"] else 1.25)
                    + (0 if r["STYLE_FTY_TYPE"] == test["STYLE_FTY_TYPE"] else 0.5)
                    + (0 if r["STYLE_FTY_ERP_TYPE"] == test["STYLE_FTY_ERP_TYPE"] else 0.5),
                    -r["SEASON_KEY"][0], -r["SEASON_KEY"][1],
                )),
                "SAME_CUSTOMER": rank(same_customer),
                "SAME_CUSTOMER_WATERPROOF": rank(same_customer_wp),
                "SAME_CUSTOMER_TYPE": rank(same_customer_type),
                "SAME_CUSTOMER_WATERPROOF_FALLBACK": rank(
                    same_customer_wp if len(same_customer_wp) >= 3 else same_customer
                ),
            }
            for strategy in strategies:
                for k in top_ks:
                    selected = ranked[strategy][:k]
                    prediction = median(r["TARGET_IE_SECONDS"] for r in selected) if selected else None
                    if prediction is not None:
                        grouped[(strategy, k)].append((test["ACTUAL"], prediction))
                    detail.append({
                        "TEST_SEASON": test["TEST_SEASON"],
                        "FACTORY_STYLE": test["FACTORY_STYLE"],
                        "CUSTOMER": test["CUSTOMER"],
                        "CMT": test["CMT"] if test["CMT"] is not None else "",
                        "UPH": test["UPH"] if test["UPH"] is not None else "",
                        "ACTUAL_IE_SECONDS": round(test["ACTUAL"], 2),
                        "RF_PREDICTION_SECONDS": round(test["RF"], 2),
                        "RF_ABS_ERROR_PERCENT": round(abs(test["RF"]-test["ACTUAL"])/test["ACTUAL"]*100, 2),
                        "STRATEGY": strategy, "TOP_K": k,
                        "CANDIDATES_IN_SCOPE": len(ranked[strategy]),
                        "SELECTED_NEIGHBOURS": len(selected),
                        "SIMILAR_IE_MEDIAN_SECONDS": round(prediction, 2) if prediction is not None else "",
                        "SIMILAR_ABS_ERROR_PERCENT": round(abs(prediction-test["ACTUAL"])/test["ACTUAL"]*100, 2) if prediction is not None else "",
                        "NEIGHBOURS": " ; ".join(
                            f'{r["FACTORY_STYLE"]}/{r["SEASON"]}/IE={r["TARGET_IE_SECONDS"]:.1f}'
                            for r in selected
                        ),
                    })

        summary = [{
            "METHOD": "RANDOM_FOREST_BOTH_INPUTS",
            **summarize([(t["ACTUAL"], t["RF"]) for t in tests]),
        }]
        for strategy in strategies:
            for k in top_ks:
                pairs = grouped[(strategy, k)]
                if pairs:
                    summary.append({
                        "METHOD": f"{strategy}_TOP_{k}",
                        **summarize(pairs),
                    })

        summary_path = report_dir / "Sewing_IE_Waterproof_Similarity_Variants_Summary.csv"
        detail_path = report_dir / "Sewing_IE_Waterproof_Similarity_Variants_Detail.csv"
        write_rows(summary_path, ["METHOD", "N", "MAE_SECONDS", "MAPE_PERCENT",
                                  "WITHIN_15_PERCENT", "WITHIN_25_PERCENT", "BIAS_SECONDS"], summary)
        write_rows(detail_path, [
            "TEST_SEASON", "FACTORY_STYLE", "CUSTOMER", "CMT", "UPH",
            "ACTUAL_IE_SECONDS", "RF_PREDICTION_SECONDS", "RF_ABS_ERROR_PERCENT",
            "STRATEGY", "TOP_K", "CANDIDATES_IN_SCOPE", "SELECTED_NEIGHBOURS",
            "SIMILAR_IE_MEDIAN_SECONDS", "SIMILAR_ABS_ERROR_PERCENT", "NEIGHBOURS",
        ], detail)

        self.stdout.write(self.style.SUCCESS("=== WATERPROOF SIMILARITY VARIANTS ==="))
        self.stdout.write(f"Waterproof test rows: {len(tests):,}")
        self.stdout.write(f"Historical eligible styles: {len({r['FACTORY_STYLE'] for r in history}):,}")
        self.stdout.write(f"Summary: {summary_path.name}")
        self.stdout.write(f"Detail: {detail_path.name}")
        self.stdout.write("Same earlier-season unseen-style test cohort; CSV only; no database writes.")
