
from django.apps import apps
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Q


class Command(BaseCommand):
    help = "Diagnose abnormal DialyFob training records (read-only)."

    def handle(self, *args, **options):
        try:
            model = apps.get_model("pki", "DialyFob")
        except LookupError as exc:
            raise CommandError("Cannot find pki.DialyFob.") from exc

        qs = model.objects.filter(
            prod_date__gte="2025-01-01",
            qty_int__gt=0,
        )

        total = qs.count()

        zero_hours = qs.filter(wkhour_float=0).count()
        nonpositive_ie = qs.filter(wkie_float__lte=0).count()
        blank_mpo = qs.filter(
            Q(mpo_text__isnull=True) | Q(mpo_text="")
        ).count()

        fields = (
            "pk",
            "fty_text",
            "group_text",
            "prod_date",
            "mpo_text",
            "style_text",
            "ftystyle_text",
            "qty_int",
            "wkie_float",
            "wkhour_float",
        )

        anomalies = []

        for row in qs.values(*fields).iterator(chunk_size=3000):
            reasons = []

            hours = float(row["wkhour_float"] or 0)
            ie = float(row["wkie_float"] or 0)
            mpo = str(row["mpo_text"] or "").strip()

            if hours == 0:
                reasons.append("ZERO HOURS")

            if ie <= 0:
                reasons.append("IE <= 0")

            if not mpo:
                reasons.append("BLANK MPO")

            if reasons:
                anomalies.append((row, reasons))

        self.stdout.write(self.style.SUCCESS(
            "=== DIALYFOB ANOMALY DIAGNOSTIC (READ ONLY) ==="
        ))

        self.stdout.write(
            "Filter: prod_date >= 2025-01-01 AND qty_int > 0"
        )
        self.stdout.write(f"Total production rows: {total:,}")

        self.stdout.write("\n[Anomaly counts]")
        self.stdout.write(f"Zero sewing hours: {zero_hours:,}")
        self.stdout.write(f"IE <= 0:          {nonpositive_ie:,}")
        self.stdout.write(f"Blank MPO:         {blank_mpo:,}")
        self.stdout.write(f"Unique anomaly rows: {len(anomalies):,}")

        self.stdout.write("\n[Anomaly details]")

        for row, reasons in sorted(
            anomalies,
            key=lambda item: (
                item[0]["fty_text"] or "",
                item[0]["group_text"] or "",
                item[0]["prod_date"] or "",
            ),
        ):
            self.stdout.write(
                f"ID={row['pk']} | "
                f"Reason={','.join(reasons)} | "
                f"Factory={row['fty_text']} | "
                f"GROUP={row['group_text']} | "
                f"Date={row['prod_date']} | "
                f"MPO={row['mpo_text']} | "
                f"STYLE={row['style_text']} | "
                f"FTY_STYLE={row['ftystyle_text']} | "
                f"QTY={row['qty_int']} | "
                f"WIE={row['wkie_float']} | "
                f"HOURS={row['wkhour_float']}"
            )

        self.stdout.write(self.style.SUCCESS(
            "\nCompleted. Read-only; no database records were changed."
        ))
