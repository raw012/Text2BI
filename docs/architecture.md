# Architecture

[Back to the README](../README.md)

## System overview — what connects to what?

```mermaid
%%{init: {"theme":"base","themeVariables":{"fontFamily":"Arial, sans-serif","fontSize":"15px","lineColor":"#64748b","edgeLabelBackground":"#ffffff"},"flowchart":{"htmlLabels":false,"curve":"linear","padding":16,"nodeSpacing":30,"rankSpacing":35}}}%%
flowchart LR
  SOURCES("Data sources<br/>Files · database snapshots · curated tables")
  API("Text2BI backend<br/>FastAPI · data access · AI workflow")
  UI("Analytics workspace<br/>React · ECharts · Dashboard Copilot")
  STORE[("Persistent storage<br/>Datasets · dashboards · revisions")]
  SOURCES --> API
  UI <-->|Requests and results| API
  API <--> STORE
  UI --> HTML("Export<br/>Interactive HTML report")

  classDef data fill:#ecfdf5,stroke:#0f766e,color:#134e4a;
  classDef app fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;
  class SOURCES,STORE data;
  class API,UI,HTML app;
```

The backend serves both dashboard generation and **Ask your data**. Database
snapshots become saved data sources; the governed live PostgreSQL assistant
queries allowlisted tables on demand. Local storage uses SQLite or PostgreSQL
and upload files; the AWS templates use RDS PostgreSQL and S3.

## Data processing — how does raw data become BI input?

```mermaid
%%{init: {"theme":"base","themeVariables":{"fontFamily":"Arial, sans-serif","fontSize":"15px","lineColor":"#64748b","edgeLabelBackground":"#ffffff"},"flowchart":{"htmlLabels":false,"curve":"linear","padding":16,"nodeSpacing":30,"rankSpacing":35}}}%%
flowchart LR
  FILES("CSV / Excel / database snapshot") --> PROFILE("Import and profile<br/>Validate schema · version the source")
  PROFILE --> LIBRARY("Data Sources library<br/>Reusable dashboard input")

  RAW("TLC Parquet<br/>Local files or S3") --> SPARK("Spark batch job<br/>Profile · filter · aggregate")
  SPARK --> TABLES[("PostgreSQL curated tables<br/>Daily and pickup-zone summaries")]
  TABLES -->|Register a snapshot| LIBRARY

  classDef data fill:#ecfdf5,stroke:#0f766e,color:#134e4a;
  classDef process fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;
  class FILES,RAW,TABLES,LIBRARY data;
  class PROFILE,SPARK process;
```

Spark runs separately from web requests. It prepares small serving tables so
the dashboard workflow does not load the raw taxi dataset into Pandas. The TLC
pipeline is a dedicated batch path; normal uploads do not automatically launch
Spark. Register curated results through
`POST /datasets/connect_curated_tlc?table=tlc_daily`.

**Verified locally:** three synthetic-data tests cover the real Parquet-to-CLI
path, profiling, aggregation, filtering, and missing-field rejection using
`local[2]`. This uses two local execution threads. Real TLC data, PostgreSQL
publishing, and multi-worker Glue execution still need validation.
See the [local Spark walkthrough](../spark/LOCAL_SMOKE_TEST.md) and
[pipeline guide](../spark/README.md).

## AI workflow — how is a report generated and improved?

```mermaid
%%{init: {"theme":"base","themeVariables":{"fontFamily":"Arial, sans-serif","fontSize":"15px","lineColor":"#64748b","edgeLabelBackground":"#ffffff"},"flowchart":{"htmlLabels":false,"curve":"linear","padding":16,"nodeSpacing":30,"rankSpacing":35}}}%%
flowchart LR
  REQUEST("Dataset + business request") --> PLAN("Understand and plan<br/>Data Analyst · Business Analyst")
  PLAN --> CALC("Calculate KPIs<br/>Deterministic Python tools")
  CALC --> DESIGN("Design and render<br/>Dashboard schema · chart data")
  DESIGN --> REVIEW{"Evaluate report"}
  REVIEW -->|Accepted| SAVE("Save dashboard revision")
  REVIEW -.->|Targeted correction| PLAN
  SAVE -.->|User asks Dashboard Copilot| PLAN

  classDef stage fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;
  classDef review fill:#f5f3ff,stroke:#7c3aed,color:#4c1d95;
  classDef result fill:#ecfdf5,stroke:#0f766e,color:#134e4a;
  class REQUEST,PLAN,CALC,DESIGN stage;
  class REVIEW review;
  class SAVE result;
```

The dotted arrows summarize refinement: the workflow routes each issue or user
request to the affected Data Analyst, Business Analyst, or BI Designer stage.
It does not necessarily rerun every stage shown above. Detailed typed contracts
are listed below.

Evaluation runs for at most five automatic iterations. If the fifth iteration
still has blocking issues, Text2BI publishes the best available result with
`needs_user_review`. The user can download it and start a new targeted revision
through the chat panel.

## AWS deployment — where does the application run?

**Template architecture; cloud deployment and live smoke tests are pending.**

```mermaid
%%{init: {"theme":"base","themeVariables":{"fontFamily":"Arial, sans-serif","fontSize":"15px","lineColor":"#64748b","edgeLabelBackground":"#ffffff"},"flowchart":{"htmlLabels":false,"curve":"linear","padding":16,"nodeSpacing":30,"rankSpacing":35}}}%%
flowchart LR
  USER("Browser") -->|HTTPS| ALB("Application Load Balancer")
  subgraph TASK["ECS Fargate · one task"]
    WEB("Frontend container<br/>Nginx · React")
    BACKEND("Backend container<br/>FastAPI · AI workflow")
    WEB -->|/api proxy| BACKEND
  end
  ALB --> WEB
  BACKEND --> RDS[("RDS PostgreSQL<br/>Application records · curated tables")]
  BACKEND --> S3[("S3<br/>Uploads · dataset files · logos")]

  classDef app fill:#eff6ff,stroke:#2563eb,color:#1e3a8a;
  classDef data fill:#ecfdf5,stroke:#0f766e,color:#134e4a;
  class USER,ALB,WEB,BACKEND app;
  class RDS,S3 data;
  style TASK fill:#f8fafc,stroke:#94a3b8,color:#334155
```

Deployment is currently a manual sequence:

1. Prepare the VPC/subnets, HTTPS certificate, and deployment credentials.
2. Deploy [foundation.yml](../infra/foundation.yml) to create S3, ECR image
   repositories, and RDS; prepare the Qwen secret in Secrets Manager.
3. Build the frontend/backend Docker images and push commit-tagged images to ECR.
4. Deploy [application.yml](../infra/application.yml) with those image URIs,
   configure DNS, and verify the API and upload → dashboard → HTML flow.
5. For the batch pipeline, upload Parquet and the Spark script to S3, configure
   network access, then deploy [spark.yml](../infra/spark.yml) and run Glue manually.

Secrets Manager supplies credentials and CloudWatch collects application logs.
The Glue job is separate from the Fargate application. Automated scheduling
and deployment are later steps; creating or pushing a Git commit does not deploy
these stacks. See the [deployment guide](../infra/README.md) for inputs,
network prerequisites and limitations.

## Agent skills

Runtime instructions live in `backend/skills`:

- `data_analysis/SKILL.md`: dataset understanding, data quality, metric
  foundations, and time capabilities.
- `business_analysis/SKILL.md`: audience, objectives, supported KPI definitions,
  comparisons, and analytical questions.
- `bi_design/SKILL.md`: branding, logo placement, theme, layout, chart selection,
  filters, and preference-aware refinement.
- `bi_evaluation/SKILL.md`: visual, data, requirement, and usability evaluation.

The LLM reasons and plans from these skills. Deterministic code performs
calculation and validation:

- `backend/app/agent_tools/analysis.py`
- `backend/app/agent_tools/business.py`
- `backend/app/agent_tools/kpi.py`
- `backend/app/agent_tools/dashboard.py`
- `backend/app/services/visual_service.py`

## Data integrity

Every agent follows the same rules:

- Use only fields and values from the uploaded dataset.
- Do not create missing records, unsupported KPIs, or fictitious trends.
- Calculate KPI and chart values with Pandas/SQL-compatible tools, not the LLM.
- Validate every component query against the uploaded schema.
- Generate insights only from executed query results and retain their evidence.

The LLM never writes dashboard HTML. The intermediate contract is always:

```text
LLM reasoning → DesignChanges JSON → checked and applied to DashboardSchema → query execution → React/ECharts or HTML renderer
```

## Typed contracts

Pydantic models are defined in `backend/app/schemas.py`:

- `DataAnalysisSpec`
- `BusinessAnalysisSpec`
- `KPIFormulaSpec`
- `KPIResultSet`
- `DashboardSchema`
- `EvaluationResult`
- `RenderArtifact`

Each evaluation issue contains:

```json
{
  "issue_category": "visual",
  "severity": "high",
  "description": "Two cards overlap in the 12-column layout.",
  "recommended_action": "Reflow only the affected components.",
  "target_agent": "bi_designer",
  "component_id": "comparison-department"
}
```

## AWS storage and database

The backend supports private S3 upload storage when `UPLOAD_BUCKET` is set.
Dataset manifests, source files, and logos are shared between container tasks
through S3; local development still uses `backend/uploads`. `DB_HOST`,
`DB_NAME`, `DB_USERNAME`, and a secret-injected `DB_PASSWORD` connect to RDS.
The deployed frontend calls the backend through its `/api` proxy on one HTTPS
origin. See [infra/README.md](../infra/README.md) for the foundation/application
stacks, deployment order, required inputs, and current limitations. AWS
deployment and its live smoke tests remain pending a non-root deployment profile.

## Spark taxi-data pipeline

The [Spark pipeline](../spark/README.md) profiles yellow-taxi Parquet with
distributed null/stat aggregates, creates daily and pickup-zone serving
tables, and replaces one year atomically in PostgreSQL. The same script is
configured for a two-worker Glue 5.1 job in `infra/spark.yml`. The curated
tables contain hundreds of rows. Use
`POST /datasets/connect_curated_tlc?table=tlc_daily` to register them using
server-side PostgreSQL credentials, without reading the raw year into Pandas.
The [local Spark smoke tests](../spark/LOCAL_SMOKE_TEST.md) pass on synthetic
Parquet input. Live NYC TLC, PostgreSQL, and Glue validation is still pending.

## Live database assistant

**Ask your data → Live database** saves a PostgreSQL connection in AWS Secrets
Manager when `LIVE_CONNECTION_SECRET_PREFIX` is configured. PostgreSQL stores
only its secret ARN and an allowlist of schema-qualified tables. The selected
database role must have SELECT and no write privileges on those tables. Each
question re-reads column metadata, generates SQL through Qwen, checks that it
is a single SELECT against the allowlist, and runs it in a read-only transaction
with a five-second timeout. Answers include the executed SQL, returned row
count, and rows. Deleting a connection schedules credential deletion in
Secrets Manager. See [infra/README.md](../infra/README.md) for deployment and
security requirements. Without Secrets Manager configured, creation returns
503; no credentials are persisted locally.
