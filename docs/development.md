# Development

[Back to the README](../README.md)

## Run with Docker

Put the Qwen key in `backend/.env`. Copy `.env.example` to `.env` in the repository root and set a database
password. If you already have a PostgreSQL volume from before, use its current password (`text2bi`) or change it there first.
Then run from the repository root:

```bash
docker compose up --build
```

This starts PostgreSQL, the FastAPI/LangGraph backend (including Chromium for
screenshot evaluation), and the React frontend. Open `http://localhost:5173`.
Stop it with `docker compose down`; uploaded files and PostgreSQL data remain in
named Docker volumes.

## Native development

Requirements: Python 3.11+, Node 20+, npm.

### Backend

```bash
cd text2bi/backend
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env
uvicorn app.main:app --reload --port 8000
```

If port `8000` is already used by another local application, run Text2BI on
`8001` and set `frontend/.env` to `VITE_API_URL=http://localhost:8001`.

SQLite is the default. To use PostgreSQL:

```bash
cd text2bi
docker compose up -d postgres
```

Then set:

```dotenv
DATABASE_URL=postgresql+psycopg://text2bi:YOUR_POSTGRES_PASSWORD@localhost:5432/text2bi
```

### Frontend

```bash
cd text2bi/frontend
npm install
cp .env.example .env
npm run dev
```

Create an account when the app opens. To move data saved before accounts existed, run
`python -m app.claim_data you@example.com` in `backend`. To import from a database on your own computer, set
`ALLOWED_DATABASE_HOSTS=localhost`.

Open `http://localhost:5173`, select one or more CSV/XLS/XLSX files, optionally
add a logo, describe the dashboard goal, and select **Generate dashboard**.

## AI settings

Each person can add a key for a listed AI service under **AI settings**. To offer a shared key instead, set these in `backend/.env`:

```dotenv
QWEN_API_KEY=your-key
QWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
QWEN_MODEL=qwen-plus
QWEN_VL_MODEL=qwen-vl-max
SHARED_DAILY_TOKENS=0
```

Any service with an OpenAI-compatible address works. Leave `QWEN_VL_MODEL` empty if the service can't read images. `SHARED_DAILY_TOKENS` is the most tokens all visitors together may use in a day (UTC); 0 means no limit. When it is reached, fixed rules build dashboards until the next day, and people's own keys keep working.

The app keeps AI use low:

- Only column names, types and summary figures are sent, never whole tables. Python calculates every number.
- The analysis of a data source is reused until the data is replaced.
- Clear edits, such as "make the region chart a pie chart", are applied without AI.
- The AI returns only the changes to a dashboard, and each one is checked before use.
- The suggested request on the sample data is built once and reused, unless you use your own key.

Keep the file at `AI_KEY_FILE` (default `backend/data/ai-key.secret`) private and back it up: without it, saved keys can't be read.

## Live progress and workers

The browser follows a run over server-sent events (SSE). If the stream can't be used, it asks once a second instead.

Without `REDIS_URL`, the API does the AI work itself and a restart ends unfinished runs. With it, runs go into a Redis Stream:

```bash
REDIS_URL=redis://localhost:6379/0 python -m app.worker   # in backend, next to the API with the same settings
```

- A worker reports every few seconds that it is alive. If it is silent for `JOB_STALE_SECONDS` (30), another worker starts the job again from the beginning, up to three times in total.
- A finished run is recorded in the same database transaction as its dashboard, so a repeated job never makes a second one.
- Workers and the API must share the database, `UPLOAD_DIR` (or `UPLOAD_BUCKET`) and `AI_KEY_FILE` (or `AI_KEY_ENCRYPTION`, or the KMS key in `AI_KEY_KMS`).
- Keep Redis on a private network. It holds requests and results for up to a day, never AI keys.

Docker Compose starts Redis and one worker. To test the queue, set `REDIS_TEST_URL` to an empty Redis.

## Checks

```bash
(cd backend && python -m unittest discover -s tests -t .)
(cd frontend && npm run lint && npm run build)
```

## API

| Method | Endpoint | Purpose |
| --- | --- | --- |
| `GET` | `/datasets` | List persistent data sources |
| `GET` | `/datasets/{id}` | Retrieve a data source and semantic profile |
| `GET` | `/datasets/{id}/preview` | Preview governed source rows |
| `POST` | `/datasets/{id}/replace` | Validate and activate a new source version |
| `GET` | `/datasets/{id}/versions` | List archived dataset versions |
| `POST` | `/upload_dataset` | Profile multiple CSV/XLS/XLSX files and sheets |
| `POST` | `/connect_database` | Import a PostgreSQL or MySQL/MariaDB table snapshot without storing credentials |
| `POST` | `/datasets/connect_curated_tlc` | Import a Spark-curated TLC serving table using server-side PostgreSQL credentials |
| `GET`/`POST` | `/live_connections` | List or save live PostgreSQL connections (credentials in Secrets Manager) |
| `GET` | `/live_connections/{id}/schema` | Inspect current allowlisted table metadata |
| `POST` | `/live_connections/{id}/ask` | Generate and execute governed SQL with cited rows |
| `DELETE` | `/live_connections/{id}` | Disconnect and schedule secret deletion |
| `POST` | `/upload_logo` | Store an optional dashboard logo |
| `POST` | `/generate_dashboard` | Run the iterative multi-agent workflow |
| `POST` | `/workflow_runs/generate` | Start generation without blocking the browser |
| `GET` | `/workflow_runs/{run_id}/events` | Follow a run live: each agent step as a server-sent event |
| `GET` | `/workflow_runs/{run_id}` | Current step of a run, for browsers that can't keep a stream open |
| `POST` | `/dashboards/{id}/workflow_runs` | Start a targeted chat refinement |
| `GET` | `/dashboards/{id}` | Restore a generated dashboard in the browser |
| `GET` | `/dashboards` | List saved dashboards for the workspace library |
| `POST` | `/dashboards/{id}/chat` | Start a targeted, evaluated revision |
| `GET` | `/dashboards/{id}/messages` | Retrieve persisted chat history |
| `GET` | `/dashboards/{id}/download` | Download the current result as HTML |
| `POST` | `/modify_dashboard` | Save directly edited Dashboard JSON |
| `POST` | `/generate_insights` | Retrieve evidence-backed insights |
| `GET` | `/query` | Execute a safe schema-defined aggregation |
| `GET` | `/filter_options` | Populate interactive filter options |

Set `ENABLE_API_DOCS=true` to open the interactive API pages at `/docs`. They are off by default.
