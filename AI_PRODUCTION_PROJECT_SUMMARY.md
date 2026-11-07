# AI Production Prediction — Project Summary

Last updated: 2026-11-07

## 1. Project objective

Build an AI-assisted production-capacity prediction system for apparel styles, especially new styles that do not yet have reliable IE or production history.

The system should progressively estimate:

- The production capability of each GROUP.
- The effect of style construction and production difficulty.
- The learning curve as a GROUP gains experience producing a style.
- The effect of sewing and non-sewing IE components.
- Expected efficiency, daily output, and completion timing for a style assigned to a GROUP.

The design must be extensible: additional factors and IE categories must be addable later without redesigning the core model.

## 2. Development environment and boundaries

- Existing Django project: `pro_norman`.
- Python environment: `D:\\PYTHON\\webenv`.
- Existing production application: `pki`.
- New Django application: `ai_production`.
- Django application registration and URL routing have been completed; `/ai/` currently returns a simple app-running response.
- MySQL is the data source.
- The AI application will read existing PKI data. Do not modify original PKI models or production records for this analysis.
- Do not write training or analysis results into the production database unless a later requirement explicitly approves it.
- Keep code changes in the GitHub project and provide exact file paths when proposing edits.

Repository: https://github.com/normanchan0754/ai_production

## 3. Confirmed historical production data

Primary source: `pki.DialyFob`.

Important fields:

| Field | Meaning |
|---|---|
| `group_text` | Production GROUP |
| `prod_date` | Production date |
| `style_text` | Style number |
| `qty_int` | Actual daily output quantity |
| `wkie_float` | Historical sewing IE for that production record |
| `wkhour_float` | Actual sewing labor man-hours for that GROUP/style/day |
| `fty_text` | Factory |
| `pmon_str` | Production month |
| `sewingworker_int` | Sewing worker count |
| `dayhour_float` | Daily working hours |
| `ftystyle_text` | Factory style number |

**Confirmed source rule:** Historical sewing IE must come from `DialyFob.wkie_float`. Do not retrieve historical sewing IE from `Style_FOBIE.ie_float`.

The user clarified the meaning of the key production metrics:

- `wkie_float` is sewing IE in hours per piece.
- `wkhour_float` is total labor man-hours for all workers on the line for that style on that day. Example: 30 workers × 8 hours = 240 man-hours.
- `qty_int` is daily production quantity.
- `wkhour_float` already includes actual working time and stoppages/changeovers/breaks as recorded. Do not subtract these again as separate deductions.

Historical sewing efficiency formula:

```
Efficiency (%) = qty_int * wkie_float / wkhour_float * 100
```

Only calculate when actual man-hours are positive. A zero-output day with positive man-hours is meaningful and should not automatically be discarded. Invalid or conflicting source rows must be identified before aggregation.

## 4. Style classification and style master sources

### 4.1 Style_fty_ERP — active ERP style/factory-area source

Model: `pki.Style_fty_ERP`.

The source code comment says this is the actively used style/factory model (“這個才是有在用”).

Relevant fields:

| Field | Meaning / planned use |
|---|---|
| `season_text` | Season |
| `factoryname_text` | Factory |
| `ftyarea_text` | Time-control factory area |
| `customer_text` | Customer |
| `style_type_text` | Main style category |
| `style_text` | Style number |
| `ftystyle_text` | Factory style number |
| `basestyle_text` | Base style |
| `Similar_text` | Similar style |
| `proctype_text` | Processing type |
| `fabric_int` | Fabric relaxation days |
| `schcode_text` | Pre-process / scheduling code |
| `downport_int` | Number of down/feather filling ports |
| `dosoie_int` | Single-head-machine IE |

Use this model as an important source of ERP style attributes and production-related features.

### 4.2 Style_fty and Styletype — detailed style subtype

Model: `pki.Style_fty`.

Its `style_type_text` is a ForeignKey to `Styletype.name`. This is a candidate source for more detailed style subtypes, such as tops, pants, and other garment types.

Model: `pki.Styletype`, whose `name` field stores the type label.

**Confirmed join key:** The user confirmed that `Style_fty_ERP` and `Style_fty` should be matched by the combination of:

```
season_text + style_text
```

Do not join by style number alone. Before using the join in analysis, check duplicate keys, missing matches, and category conflicts so that joins do not multiply production rows.

Keep the ERP main category and the detailed subtype as separate features; do not overwrite one with the other.

## 5. IE sources and extensibility

### 5.1 Historical sewing IE

- Source: `DialyFob.wkie_float`.
- This is the authoritative historical sewing IE for production-performance analysis.
- Do not replace it with the current style-master IE.

### 5.2 Other IE components

Model: `pki.Style_FOBIE`.

Do not use `Style_FOBIE.ie_float` as the historical sewing IE source. It may be inspected as a candidate source for non-sewing IE components.

Fields found in the model:

| Field | Existing verbose meaning | Stored unit indicated by field label |
|---|---|---|
| `fctie_float` | Factory IE | Needs unit/definition confirmation |
| `CuttingM_int` | Cutting | Seconds |
| `SpecialM_int` | Special machine | Seconds |
| `HT_int` | Heat transfer | Seconds |
| `laser_int` | Laser | Seconds |
| `EmbM_int` | Embroidery | Seconds |
| `BONDING_int` | Bonding | Seconds |
| `trim_int` | Trim/accessory processing | Seconds |
| `DownM_int` | Down filling | Seconds |
| `TemplateM_l_int` | Large single-head machine | Seconds |
| `TemplateM_s_int` | Small single-head machine | Seconds |
| `DG_int` | Packing | Seconds |

The field labels suggest seconds for the listed integer IE components, but confirm their business meaning and unit before conversion or modeling. Do not assume `fctie_float` is directly additive to sewing IE without confirming its definition.

### 5.3 Future design rule

Represent IE as extensible components rather than hard-coding a fixed set of columns into the prediction logic.

Keep distinct concepts separate:

- Per-operation IE (for example, sewing, cutting, embroidery, bonding, packing).
- Total/style-level IE, if the business definition is confirmed.
- Actual labor hours by process.
- GROUP capability by process or skill.

Not every style has every operation. Missing/not-applicable IE must be distinguishable from a true zero.

Never combine non-sewing IE with sewing actual man-hours to calculate sewing efficiency. If total garment/process capacity is modeled later, the corresponding process demand and actual labor/capacity data must be aligned.

## 6. GROUP skill and factory calendar

### GROUP skills

Model: `pki.FtyGroup`.

Relevant fields include factory, GROUP, and `type_text`, `type2_text`, `type3_text` references to style types. This may describe the style categories a GROUP is qualified to produce. Validate its current operational meaning and completeness before using it as a hard constraint or model feature.

### Work calendar

Model: `pki.FactoryCalendar`, table `factory_calendar`.

Relevant fields:

- `factory_text`
- `work_date`
- `work_hours`
- `ot_hours`
- `is_workday`
- `remark`

Use the calendar to distinguish actual working days from calendar days when reconstructing production sequence and learning curves.

## 7. Historical data quality findings

A previous analysis file, `Result_6.md`, contained 30,045 rows from 2026-04-01 to 2026-10-30.

Preliminary findings:

- Exact duplicate rows: 10,132.
- Rows after exact de-duplication: 19,913.
- 54 GROUPs and 428 STYLEs.
- 166 distinct production dates.
- Grouping by GROUP + production date + STYLE after exact de-duplication produced 11,519 keys.
- Many remaining variants appeared to be caused by SQL LEFT JOIN expansion and/or source conflicts.
- The user clarified that the duplication was caused by a MySQL LEFT JOIN.

Therefore:

- Do not sum duplicated rows blindly.
- Do not collapse rows with conflicting quantity or man-hours without tracing the original source keys and join logic.
- Inspect the SQL join path and the primary keys of the source records before creating the final training dataset.
- Style-type-only variants may be join-generated, but this must be verified.
- Earlier provisional efficiency rankings are not authoritative because style mix, difficulty, learning curves, sample size, and data duplication have not yet been fully controlled.

Other preliminary quality observations included zero-quantity rows, zero-hour rows, and extreme efficiency outliers. These need explicit validation rules and audit reports rather than silent deletion.

## 8. Learning-curve analysis requirements

Learning curve is a required, separate analysis factor.

Do not assume the first row in a dataset is the first production day for a style/GROUP.

For each GROUP + STYLE (and where useful, each process):

1. Reconstruct actual production dates.
2. Use the factory calendar to identify working days and interruptions.
3. Establish the first known production date from available history, while marking cases where earlier history may be missing.
4. Track cumulative production quantity and/or actual production exposure.
5. Analyze efficiency changes over successive production days or cumulative output.
6. Separate learning effects from GROUP baseline capability and style difficulty.
7. Check whether experience on similar/base styles transfers to a new style.

The model should not attribute every efficiency change to learning; staffing, overtime, product mix, production interruptions, IE changes, and data quality can also affect the observed result.

## 9. Proposed AI analysis architecture

Keep the following factors separable and extensible:

1. GROUP baseline capability.
2. Style category and detailed garment subtype.
3. Style construction/difficulty features.
4. Sewing IE and non-sewing IE components.
5. Learning curve for a GROUP producing a style.
6. Experience transfer from similar/base styles.
7. Factory calendar, working hours, and overtime.
8. Other future factors added through a feature/IE-component design.

Initial prediction target: historical sewing efficiency and sewing output, because the current reliable daily actuals are in `DialyFob`.

Later phases can add non-sewing process capacity and total style-level completion prediction when matching actual process data is available.

## 10. Hardware

Development machine:

- AMD Ryzen AI 7 445
- 32 GB RAM
- AMD Radeon 840M integrated graphics
- Approximately 954 GB storage, with approximately 628 GB used at the time of reporting

This is sufficient for initial tabular-data analysis and CPU-based models such as Pandas, Scikit-learn, and XGBoost. An NVIDIA GPU is not required for the first phase.

## 11. Current implementation status

Completed:

- Created Django app `ai_production` inside the existing project.
- Registered the app in `INSTALLED_APPS`.
- Added URL routing under `/ai/`.
- Confirmed Django system check passes.
- Created private GitHub repository `normanchan0754/ai_production`.
- Inspected `PKIMODELS/models_base.py` and `PKIMODELS/models_pki01.py` for the relevant model definitions.
- Confirmed historical sewing IE source: `DialyFob.wkie_float`.
- Confirmed the style-master join key: `season_text + style_text`.

Not yet completed:

- Read-only database validation of the `Style_fty_ERP` ↔ `Style_fty` join.
- Distribution and mismatch report for main style categories and detailed subtypes.
- Verification of non-sewing IE units and business definitions.
- Trace-back of LEFT JOIN duplication in the historical production dataset.
- Final cleaned training dataset.
- Learning-curve analysis and baseline model training.

## 12. Immediate next steps

1. Build a read-only diagnostic in `ai_production` to compare `Style_fty_ERP` and `Style_fty` using `season_text + style_text`.
2. Report row counts, distinct join keys, duplicate keys, matched/unmatched keys, and category distributions.
3. Identify category mismatches and missing subtype values.
4. Inspect non-sewing IE fields in `Style_FOBIE`; confirm units and applicability.
5. Trace the SQL LEFT JOIN that created duplicated daily production rows.
6. Only after validation, create the standardized historical analysis dataset.
7. Analyze GROUP capability, style difficulty, and learning curve as separate effects before training the first model.

## 13. Core rules to preserve

- Historical sewing IE comes from `DialyFob.wkie_float`, not `Style_FOBIE.ie_float`.
- `Style_fty_ERP` is the active ERP style/factory-area source.
- Detailed subtype comes from `Style_fty.style_type_text` via `Styletype.name`, subject to validation.
- Join `Style_fty_ERP` and `Style_fty` on `season_text + style_text`.
- Preserve sewing IE and non-sewing IE as separate components.
- Do not mix process IE with unrelated actual labor hours.
- Treat learning curve as an explicit factor.
- Do not silently aggregate duplicated or conflicting production rows.
- Keep the PKI source models and production records read-only.
- Design for additional IE components and future prediction factors.
