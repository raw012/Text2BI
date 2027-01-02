# Text2BI

Upload a CSV or Excel file, describe what you want to know, and get an interactive dashboard you can edit by chatting.

**[Try it online →](https://text2bi.buildbyray.dev)** Create an account and start with the sample data. Demo data is deleted after 7 days, so don't upload anything private.

[![A Text2BI dashboard made from sample data](docs/dashboard.png)](https://text2bi.buildbyray.dev)

## What it does

- **Understands the data first.** Before any AI plans a dashboard, code measures every column: type, range, common values and gaps. The AI then explains what each column means. See it under **Data sources → About this data**.
- **Builds dashboards from a request.** AI agents choose the KPIs, charts, filters and layout, then review the result and fix problems.
- **Calculates with code, not AI.** Every KPI and chart value comes from your data through Python. Insights keep the numbers behind them.
- **Edits by chat.** Dashboard Copilot changes only the part you ask about and saves a new revision.
- **Keeps your work.** Data sources and dashboards stay in your account. Replacing a file checks that existing dashboards still work.
- **Exports a report.** Download a single interactive HTML file that works offline.

## How it works

```mermaid
flowchart LR
  A("Data + request") --> M("Measure<br/>every column") --> B("Explain data<br/>and plan KPIs") --> C("Calculate<br/>in Python") --> D("Design charts") --> E{"Review"}
  E -->|Good| F("Dashboard")
  E -.->|Fix| B
  F -.->|Chat edit| B
```

Built with React, ECharts, FastAPI and LangGraph. Under **AI settings**, use your own key for OpenAI, Claude, Gemini, OpenRouter, Qwen, DeepSeek, Groq and others. Without a key, fixed rules still build a basic dashboard.

## Run it

You need Docker.

```bash
cp .env.example .env                  # set POSTGRES_PASSWORD
cp backend/.env.example backend/.env  # optional: add a shared AI key
docker compose up --build
```

Open `http://localhost:5173` and create an account. Upload a file, or start with the made-up sample data.

## Security

Reviewed against the [OWASP Top 10 (2025)](https://owasp.org/Top10/2025/). This is a self-review, not a certification. Each account sees only its own data, and AI keys are stored encrypted. Every pull request runs negative tests, CodeQL, and package audits. [SECURITY.md](SECURITY.md) lists the checks, known limits, and how to report a problem.

## More

- [User guide](docs/guide.md)
- [Architecture](docs/architecture.md): data flow, agents, live database, Spark and AWS templates
- [Development](docs/development.md): local setup, settings, tests and API
- [AWS deployment](infra/README.md): create, test and delete a temporary copy with GitHub Actions

## License

[MIT](LICENSE)
