# User guide

[Back to the README](../README.md)

## Workspace

The React application contains four persistent work areas:

- **Home** summarizes saved dashboards, reusable data sources, available rows,
  and evaluated reports.
- **Dashboards** stores every generated multi-chart report and restores it for
  filtering, export, or AI refinement.
- **Data sources** previews real rows and supports safe file replacement. Before
  activating a replacement, the backend verifies every field referenced by an
  existing dashboard.
- **Ask your data** runs evidence-based aggregate questions against a selected
  source and can start a new dashboard workflow from the result.

Inside a dashboard, **Dashboard Copilot** is deliberately separate from the BI
canvas. It opens as a right-side conversational control surface, shows the
current report and revision, offers targeted change prompts, and creates a new
evaluated revision instead of behaving like another report card.

The workspace navigation remains visible while creating, viewing, or editing a
dashboard. The breadcrumb returns to the dashboard library without losing the
saved report. A new dashboard can start from an existing Text2BI data source, a
new CSV/Excel upload, or a PostgreSQL or MySQL/MariaDB table snapshot.

Data-source names are unique in the normal workspace view. Uploading the same
filename again updates the existing logical source and archives the previous
snapshot as a version. Likewise, the dashboard library shows only the latest
dashboard for each `(data source, title)` pair; historical database records are
preserved rather than deleted.

## Create a dashboard

1. Upload one or more CSV/XLS/XLSX files and an optional logo. The source is
   stored in the Data Sources library. Every Excel sheet
   becomes a separate table; Text2BI does not guess cross-table joins.
2. Describe the business goal in one request field.
3. Follow the live agent progress while the chat is locked during analysis, KPI
   calculation, design, Chromium render, Qwen-VL review, and up to five targeted
   refinements. Progress comes from the running LangGraph nodes rather than a
   decorative timer.
4. Review the result status and evidence-backed insights.
5. Download the result as HTML.
6. Once the result is visible, open Dashboard Copilot to request a targeted
   chart, KPI, filter, or layout revision. The Copilot locks again while the request is routed to Data Analyst,
   Business Analyst, or BI Designer and re-evaluated. Every accepted response is
   stored as a new dashboard revision.
7. Replace a source file from the Data Sources workspace when new data arrives.
   Text2BI archives the previous version and rejects replacements that would
   remove fields used by existing dashboards, preserving their general layout.

The downloaded HTML is a self-contained interactive report. It embeds the
dashboard schema, brand asset, and only the source columns required by the
dashboard's filters, component queries, and governed KPI formulas. It does not
depend on the Text2BI backend or a chart CDN after download. Filter selections
recalculate chart series and evidence-backed insights locally in the browser.
Because those selected source columns are embedded, treat the downloaded file
as data-bearing and share it under the same access rules as the uploaded
dataset.

KPI results with `insufficient_data`, `unsupported`, or `error` status are never
replaced with a base aggregate. They are removed from the published view, and
ratio/period-growth units come from the formula rather than the source field
name.

If no logo is uploaded and the request explicitly names a company, the backend
first checks the company's public HTTPS website for a usable icon. If none is
available, it creates a clearly custom, color-matched initials mark and labels
the dashboard schema with `logo_source: "custom_mark"`; it never claims that
generated mark is an official logo.
