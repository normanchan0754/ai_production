from django.apps import apps
from django.core.management.base import BaseCommand
from django.db import connection
from django.db.models.fields import NOT_PROVIDED
import re


def _norm_type(value):
    """Normalize equivalent MySQL type spellings while preserving real differences."""
    value = str(value or "").lower().strip()
    value = re.sub(r"\b(smallint|mediumint|int|bigint)\(\d+\)", r"\1", value)
    value = re.sub(r"\binteger\b", "int", value)
    value = re.sub(r"\bnumeric\b", "decimal", value)
    value = re.sub(r"\bdouble precision\b", "double", value)
    value = re.sub(r"\bbool(?:ean)?\b", "tinyint(1)", value)
    # Normalize formatting differences inside parameterized types.
    value = re.sub(r"\s*,\s*", ",", value)
    value = re.sub(r"\(\s+", "(", value)
    value = re.sub(r"\s+\)", ")", value)
    # AUTO_INCREMENT is a column attribute, not part of its SQL data type.
    value = re.sub(r"\s+auto_increment\b", "", value)
    return " ".join(value.split())


def _expects_auto_increment(field):
    """Whether Django expects this field to be backed by AUTO_INCREMENT."""
    return (
        field.primary_key
        and field.get_internal_type() in {"AutoField", "BigAutoField", "SmallAutoField"}
    )


def _index_signatures(constraints):
    """Return comparable (columns, unique, primary) signatures."""
    result = set()
    for info in constraints.values():
        columns = info.get("columns") or []
        if not columns:
            continue
        if info.get("index") or info.get("unique") or info.get("primary_key"):
            result.add((
                tuple(columns),
                bool(info.get("unique")),
                bool(info.get("primary_key")),
            ))
    return result


class Command(BaseCommand):
    help = (
        "Read-only comparison of installed Django models with database "
        "tables, columns, indexes, unique constraints and foreign keys."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--app",
            help="Only check this Django app label, e.g. ai_production.",
        )
        parser.add_argument(
            "--show-ok",
            action="store_true",
            help="Print tables whose checked schema matches.",
        )

    def handle(self, *args, **options):
        app_label = options.get("app")
        show_ok = options["show_ok"]

        models = []
        for model in apps.get_models(include_auto_created=True):
            meta = model._meta
            if not meta.managed or meta.proxy:
                continue
            if app_label and meta.app_label != app_label:
                continue
            models.append(model)

        if app_label and not any(m._meta.app_label == app_label for m in models):
            self.stderr.write(self.style.ERROR(
                f"No managed models found for app '{app_label}'."
            ))
            return

        existing_tables = set(connection.introspection.table_names())
        totals = {
            "tables": 0,
            "identical": 0,
            "different": 0,
            "missing": 0,
        }

        self.stdout.write(self.style.MIGRATE_HEADING(
            "========== DATABASE SCHEMA CHECK =========="
        ))
        self.stdout.write(f"Database vendor: {connection.vendor}")
        self.stdout.write("Mode: READ ONLY (no schema or data changes)")
        if app_label:
            self.stdout.write(f"App: {app_label}")

        for model in sorted(
            models, key=lambda m: (m._meta.app_label, m._meta.db_table)
        ):
            meta = model._meta
            table = meta.db_table
            totals["tables"] += 1

            if table not in existing_tables:
                totals["missing"] += 1
                self.stdout.write(self.style.ERROR(
                    f"\n[MISSING TABLE] {meta.app_label}.{table}"
                ))
                continue

            problems = []
            with connection.cursor() as cursor:
                description = connection.introspection.get_table_description(
                    cursor, table
                )
                actual_constraints = (
                    connection.introspection.get_constraints(cursor, table)
                )

                # MySQL column metadata provides the declared SQL type and
                # database-side default. Django's field.default is Python-side
                # and is intentionally not treated as a SQL DEFAULT.
                actual_columns = {}
                if connection.vendor == "mysql":
                    cursor.execute(f"SHOW FULL COLUMNS FROM {connection.ops.quote_name(table)}")
                    for row in cursor.fetchall():
                        actual_columns[row[0]] = {
                            "type": _norm_type(row[1]),
                            "null": row[3] == "YES",
                            "default": row[5],
                            "extra": str(row[6] or "").lower(),
                        }
                else:
                    actual_columns = {
                        item.name: {
                            "type": str(item.type_code),
                            "null": item.null_ok,
                            "default": getattr(item, "default", None),
                            "extra": "",
                        }
                        for item in description
                    }

            actual_names = set(actual_columns)
            expected_fields = {
                field.column: field
                for field in meta.local_fields
                if field.column
            }
            expected_names = set(expected_fields)

            missing_columns = sorted(expected_names - actual_names)
            extra_columns = sorted(actual_names - expected_names)
            if missing_columns:
                problems.append(("MISSING COLUMN", missing_columns))
            if extra_columns:
                problems.append(("EXTRA COLUMN", extra_columns))

            for column in sorted(expected_names & actual_names):
                field = expected_fields[column]
                actual = actual_columns[column]

                try:
                    expected_type = _norm_type(field.db_type(connection))
                except Exception:
                    expected_type = None

                if expected_type and connection.vendor == "mysql":
                    actual_type = actual["type"]
                    if expected_type != actual_type:
                        problems.append((
                            "TYPE MISMATCH",
                            [f"{column}: Django={expected_type}; DB={actual_type}"],
                        ))

                    expected_auto_increment = _expects_auto_increment(field)
                    actual_auto_increment = "auto_increment" in actual["extra"]
                    if expected_auto_increment != actual_auto_increment:
                        problems.append((
                            "AUTO_INCREMENT MISMATCH",
                            [
                                f"{column}: Django expects AUTO_INCREMENT="
                                f"{expected_auto_increment}; DB="
                                f"{actual_auto_increment}"
                            ],
                        ))

                if bool(field.null) != bool(actual["null"]):
                    problems.append((
                        "NULL MISMATCH",
                        [f"{column}: Django null={field.null}; DB null={actual['null']}"],
                    ))

                # Only db_default creates a database-level default.
                db_default = getattr(field, "db_default", None)
                if db_default is not None and db_default is not NOT_PROVIDED:
                    # Value(...) can be compared directly. SQL expressions are
                    # backend-rendered and are deliberately left for manual review.
                    if hasattr(db_default, "value"):
                        expected_default = db_default.value
                        actual_default = actual.get("default")
                        if str(expected_default) != str(actual_default):
                            problems.append((
                                "DEFAULT MISMATCH",
                                [f"{column}: Django db_default={expected_default!r}; DB default={actual_default!r}"],
                            ))

            # Primary-key comparison.
            actual_pk = set()
            for info in actual_constraints.values():
                if info.get("primary_key"):
                    actual_pk.update(info.get("columns") or [])
            expected_pk = {
                field.column for field in meta.local_fields if field.primary_key
            }
            if actual_pk != expected_pk:
                problems.append((
                    "PRIMARY KEY MISMATCH",
                    [f"Django={sorted(expected_pk)}; DB={sorted(actual_pk)}"],
                ))

            # Foreign-key comparison, using column -> referenced table/column.
            actual_fks = set()
            for info in actual_constraints.values():
                fk = info.get("foreign_key")
                columns = info.get("columns") or []
                if fk and columns:
                    actual_fks.add((columns[0], fk[0], fk[1]))

            expected_fks = set()
            for field in meta.local_fields:
                remote = getattr(field, "remote_field", None)
                if remote and remote.model and field.column:
                    expected_fks.add((
                        field.column,
                        remote.model._meta.db_table,
                        remote.model._meta.pk.column,
                    ))
            if actual_fks != expected_fks:
                problems.append((
                    "FOREIGN KEY MISMATCH",
                    [
                        f"Django={sorted(expected_fks)}",
                        f"DB={sorted(actual_fks)}",
                    ],
                ))

            # Compare indexes/unique constraints by their columns and flags,
            # not by generated constraint names.
            actual_indexes = _index_signatures(actual_constraints)
            expected_indexes = set()

            for field in meta.local_fields:
                if not field.column:
                    continue
                # A primary key is checked separately and must not be
                # expected again as an ordinary unique/index entry.
                if not field.primary_key and (field.db_index or field.unique):
                    expected_indexes.add(((field.column,), bool(field.unique), False))

            for fields in meta.unique_together:
                columns = tuple(meta.get_field(name).column for name in fields)
                expected_indexes.add((columns, True, False))

            for index in meta.indexes:
                columns = tuple(
                    meta.get_field(name).column for name in index.fields
                ) if index.fields else ()
                if columns:
                    expected_indexes.add((columns, False, False))

            for constraint in meta.constraints:
                fields = getattr(constraint, "fields", None)
                if fields and constraint.__class__.__name__ == "UniqueConstraint":
                    columns = tuple(meta.get_field(name).column for name in fields)
                    expected_indexes.add((columns, True, False))

            # Primary keys are reported separately above.
            actual_non_pk = {
                item for item in actual_indexes if not item[2]
            }
            if expected_indexes != actual_non_pk:
                missing_indexes = sorted(expected_indexes - actual_non_pk, key=str)
                extra_indexes = sorted(actual_non_pk - expected_indexes, key=str)
                if missing_indexes:
                    problems.append(("MISSING INDEX/UNIQUE", [str(x) for x in missing_indexes]))
                if extra_indexes:
                    problems.append(("EXTRA INDEX/UNIQUE", [str(x) for x in extra_indexes]))

            if problems:
                totals["different"] += 1
                self.stdout.write(self.style.ERROR(
                    f"\n[DIFF] {meta.app_label}.{table}"
                ))
                for title, items in problems:
                    self.stdout.write(f"  {title}:")
                    for item in items:
                        self.stdout.write(f"    - {item}")
            else:
                totals["identical"] += 1
                if show_ok:
                    self.stdout.write(self.style.SUCCESS(
                        f"[OK] {meta.app_label}.{table}"
                    ))

        self.stdout.write("\n========== SUMMARY ==========")
        self.stdout.write(f"Total tables:  {totals['tables']}")
        self.stdout.write(self.style.SUCCESS(
            f"Identical:     {totals['identical']}"
        ))
        self.stdout.write(self.style.WARNING(
            f"Different:     {totals['different']}"
        ))
        self.stdout.write(self.style.ERROR(
            f"Missing:       {totals['missing']}"
        ))
        self.stdout.write("Database unchanged.")

        if totals["different"] or totals["missing"]:
            self.stdout.write(self.style.WARNING(
                "Note: expression-based indexes, conditional constraints, "
                "generated columns and backend-specific options may require "
                "manual review. This report is a schema comparison, not proof "
                "that --fake is safe."
            ))
