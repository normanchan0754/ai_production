# AI PRODUCTION — Project Handover

> Last reviewed: 2026-11-13  
> Repository: https://github.com/normanchan0754/ai_production  
> Default branch: `main`  
> Purpose: Preserve project decisions and development state so future ChatGPT sessions can continue from the current baseline.

## 1. Project purpose

AI PRODUCTION is a Django app in the existing PKI/Django environment. Its goal is to analyze historical garment production data and estimate production capability for future styles, including new styles that do not yet have an IE value.

The app is intended to read existing PKI data. It is not intended to duplicate or casually modify PKI production records.

## 2. Environment and architecture

- Local project root previously recorded: `D:\DWEB\pro_norman\ai_production`
- Existing Django project / PKI environment is shared.
- Python/Django environment previously recorded: Python 3.14.6, Django 6.0.7, MySQL.
- App structure previously established: `data/`, `training/`, `prediction/`, `reports/`, `artifacts/`, `services/`, plus Django app files such as `apps.py`, `views.py`, `urls.py`.
- `models.py` was previously recorded as empty; the design direction was to reuse PKI models rather than create duplicate business tables.
- `PKIMODELS/` contains or is intended for PKI model references.
- Confirm actual current files and imports in the latest repository/local working tree before changing code. Do not assume this document is a substitute for source inspection.

## 3. Main data sources and known fields

Historical daily production data is sourced from PKI, especially `DialyFob`. One record represents a team/group, one production day, and one style.

Known imported dataset snapshot:
- Source catalog: `日结3`
- Imported rows: 48,500
- Date range: 2024-10-01 through 2026-11-06
- Known fields: `group_text`, `fty_text`, `prod_date`, `style_text`, `qty_int`, `hour_int`, `fob_float`, `cmt_float`, `pmon_str`, `mpo_text`, `sewingworker_int`, `dayhour_float`, `wkie_float`, `wkhour_float`, `ftystyle_text`, `Similar_text`, `CSTNAME`.

Other relevant PKI data candidates discussed:
- `Style_fty` / `Style_fty_ERP`: style and classification information.
- `FtyGroup`: group skill/capability information.
- Exact model field names and the authoritative source for each feature must be checked against current PKI model definitions before implementation.

An efficiency calculation discussed as a candidate was:
`qty_int * wkie_float / wkhour_float * 100`.
Treat it as a project formula requiring validation against the current business definition before changing or reusing it.

## 4. Reports and analytical outputs

As of 2026-11-10, these reports had been generated and uploaded:
- `reports/Season_Group_Style_Capability.csv`: 2,368 rows.
- `reports/Season_Group_Learning_Curve.csv`: 905 rows.
- Coverage recorded: SP26, SU26, FA26, HO26.

The intended prediction design should consider:
- Customer
- Style category
- Factory / GROUP
- Season differences
- Historical capability
- Learning curve / production ramp-up

TBA should not be predicted.

The FA27 prediction script `predict_fa27_group_efficiency.py` was recorded as still using older capability CSVs and not yet integrating both of the above reports. This is a known follow-up, not a completed feature.

## 5. Current known UI / feature progress

Recent GitHub commits (2026-11-12) show work on the Learning Curve and filter UI:
- Season values support HO, FA, SU, SP and latest-first ordering.
- Season selection is required for Learning Curve.
- The default season was set to HO26 at one point; verify current behavior in the latest code.
- Customer, season and style-number controls were aligned with single-select behavior.
- Style-number filter options and filtering were added.

Relevant recent commits:
- `716369fe` — Add style number filter options and filtering.
- `036c38f6` — Use factory-style single selects for customer season and style number.
- `f2533009` — Make season filter single-select.
- `a9110848` — Require a season selection for Learning Curve.
- `6424834b` — Support all HO FA SU SP seasons with latest-first ordering.

## 6. Key design decisions and constraints

1. Prefer reading PKI models/data rather than creating duplicate business tables.
2. Keep PKI source data read-only unless a separately approved requirement explicitly says otherwise.
3. The central problem is predicting capacity for new styles without IE; historical style/team/day records alone do not provide a direct exact IE for a new style.
4. Use customer, style category, group skill, season, historical capability and learning-curve information as relevant explanatory dimensions.
5. Exclude TBA from prediction.
6. Do not treat an exploratory formula or proposed data source as confirmed until validated against the live model and business meaning.
7. Use the latest files from GitHub or the user's latest upload. Do not patch stale copies.
8. User's coding workflow preference: explain exact files and edit locations; do not put code changes into a database. When code is requested, provide copy/paste-ready code in chat with the precise target location.

## 7. Open work / next steps

### Priority 1 — verify the current baseline
- Inspect the latest `main` branch and local files.
- Confirm current Learning Curve page behavior, filters, default season and query logic.
- Confirm actual PKI model imports and field names.

### Priority 2 — integrate reports into FA27 prediction
- Review `predict_fa27_group_efficiency.py`.
- Integrate `Season_Group_Style_Capability.csv` and `Season_Group_Learning_Curve.csv`.
- Define and validate the weighting / fallback logic for customer, style category, group and season.
- Keep TBA excluded.
- Compare predictions against historical actuals where possible.

### Priority 3 — validate data and prediction quality
- Confirm data completeness and duplicate handling.
- Validate the efficiency definition and units.
- Report sample counts and confidence / reliability so sparse history is not presented as certainty.

## 8. Development log

| Date | Progress |
|---|---|
| 2026-11-07 | Established AI PRODUCTION as a Django app in the existing PKI environment; direction was PKI read-only integration and reuse of PKI models. |
| 2026-11-10 | Capability and Learning Curve CSV reports generated and uploaded; FA27 integration identified as unfinished. |
| 2026-11-12 | Learning Curve season selection, season ordering, single-select filters and style-number filtering updated. |
| 2026-11-13 | Handover document created to preserve current project context. |

## 9. How to continue in a future session

1. Read this file first.
2. Inspect the latest GitHub `main` branch and the user's current local/uploaded files.
3. Confirm the current code before proposing edits.
4. Update this document whenever a major decision, feature, schema, or test result changes.
5. Append a dated entry to the development log after each completed task.
6. Never claim a feature is complete unless it is confirmed in code and/or tested.

---
This document records known project context, not a guarantee that every item remains unchanged in the current code. Source code and verified runtime behavior take precedence.
