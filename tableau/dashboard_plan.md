# Focused Tableau / Tableau Public dashboard plan

The three-page workbook has been built and opened locally in Tableau Public 2025.2. The current exports support purchase analysis and audience selection for one hypothetical offer. Publication is a separate manual step.

## Build and open locally

Run the [project pipeline](../docs/reproduce.md) first if the aggregate exports are missing or need refreshing. Install the tested Hyper API version in the project environment and build the workbook:

```powershell
.venv/Scripts/python.exe -m pip install tableauhyperapi==0.0.26963
.venv/Scripts/python.exe scripts/build_tableau.py
```

In Tableau, use **File → Open** and select `data/processed/portfolio/tableau/Retail Customer 360.twbx`. Press **F7** for presentation mode. The packaged workbook includes the aggregate extracts and can be reopened without refreshing the CSVs. Rebuild after refreshing the exports. Keep the generated package local unless redistribution rights have been reviewed.

The purchase page uses a two-handle **Source week** slider to select an inclusive range of source week numbers. The default range covers the full export. The CRM cards require one scenario and display blank values if **(All)** is selected. The sensitivity table covers all exported assumptions and the segment chart shows the configured default audience.

## Main pages

| Page | Content | Source/filter limits |
|---|---|---|
| 1 Purchase overview | Sales, paid baskets, AOV; weekly sales/basket trends | Public weekly_sales: week and latest-segment filters. Do not sum weekly distinct households into period unique customers. |
| 2 Households and categories | RFM sizes; category sales/reach; latest risk bands | segment_summary, category_sales, risk_distribution. RFM is a fixed 180-day snapshot. Public category data has no week grain; category filters are local. Risk is not coupon response. |
| 3 Hypothetical CRM offer | Single selected scenario, contacts, maximum budget reserve, scenario contribution; margin/uplift sensitivity | crm_scenarios; default target segment breakdown is fixed to the configured scenario. One assumed USD 2 offer, no COUPON_UPC allocation. |

Model QA can be a small supporting sheet/table, not the headline business dashboard. Retention heatmaps, K-Means profiles and contribution-value pages are excluded from the main build; their full specifications are preserved in the [extended plan](../additional/dashboard_plans/tableau_full_plan.md).

## Data and calculations

Use the [data contract](../docs/dashboard_data_contract.md). The public aggregate package is in data/processed/portfolio/bi_public. Private line-level tables are for local detailed analysis. Latest segment membership attached to historical sales is not historical segment membership.

- AOV = summed eligible retailer sales / summed paid baskets.
- Snapshot households = sum of segment household counts; independent of the historical week slider.
- Category reach is per category; household reach overlaps across categories.
- Select exactly one CRM scenario for cards; never add alternative scenarios together.
- Scenario contribution is assumption-dependent, not realised profit. The purchase model reflects historical promotion conditions rather than a verified no-offer counterfactual.

Use separate aggregate data sources and apply filters only to relevant worksheets. Do not physically join every CSV into one flat table.

```tableau
// Average Basket Value, in weekly_sales
IF SUM([paid_baskets]) > 0 THEN SUM([sales_value]) / SUM([paid_baskets]) END

// Scenario card, after filtering to one exported scenario
IF COUNTD([scenario_id]) = 1 THEN SUM([scenario_incremental_profit_usd]) END
```

Tableau Public exposes connected workbook data. Use aggregate files after reviewing source redistribution terms; never connect household-level target lists and rely on hiding a field. Publication is a manual step, not performed by this repository.

## Acceptance checks

- Full-window sales USD 8,057,443.80; paid baskets 275,539; AOV USD 29.24248037; snapshot household count 2,500.
- Changing the source week selection must leave the fixed RFM snapshot and CRM assumptions independent.
- Default CRM target breakdown stays labelled default only. Costs must respect the configured hard budget.
- Footer states source-day coverage, snapshot/lookback window, eligibility and scenario assumptions.
- No retention, cluster or CLV metric is required to complete these three pages.

## Future coupon-decision page: not implemented

Add only after a genuine household-coupon candidate dataset exists: recommended COUPON_UPC, eligible category/products, reason/ranking, known validity/cost, household contact limits and evaluation. Do not populate this page from the current generic-offer targets as if they were personalised coupon assignments.
