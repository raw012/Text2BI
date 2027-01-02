# Text2BI

Upload a CSV or Excel file, describe what you want to know, and get an interactive dashboard you can edit by chatting.

**[Try it online →](https://text2bi.buildbyray.dev)**

Sign up and explore the sample data, or upload your own file. Other users can't see your data, and it is deleted after 7 days. Column names and a few sample values are sent to the AI provider, so leave out personal or confidential information.

![Dashboard answering where a New York taxi fleet should send its cars](docs/taxi-dashboard.png)

**The question typed in:** *Where should a New York taxi fleet send its cars to earn the most per hour?*

Spark first reduced 1.4 billion public taxi trips (2011–2024) to a table of 21,501 rows on AWS. Text2BI then made this page from that table.
The AI chose which columns to use and wrote the headings; every number was calculated from the data. "Per hour" means an hour with a passenger, because
the data doesn't record waiting or driving empty.

**Try the real page:** open [taxi-dashboard.html](docs/taxi-dashboard.html), click **Download raw file** and open it in your browser. Change the year, the year to compare with, or the day, and every chart updates. It works offline.

## What it does

- **Answers a question on one page**, with filters for year and group. All the charts are one click away.
- **Calculates with code, not AI.** The AI chooses which columns to use; Python works out every value from your data.
- **Edits by chat.** Dashboard Copilot changes only the part you ask about and keeps the old version.
- **Exports a report** as one HTML file that works offline.

## How it works

```mermaid
flowchart LR
  T("Very large data") -.-> S("Spark makes<br/>a small table") -.-> A
  A("Data + question") --> Q("Queue") --> M("Measure<br/>every column") --> B("AI plans") --> C("Calculate<br/>in Python") --> E{"Review"}
  E -->|Good| F("Answer page<br/>+ all charts")
  E -.->|Fix| B
  F -.->|Chat edit| B
```

A normal upload skips Spark. It is a separate job for data too big for one computer.

Built with React, ECharts, FastAPI and LangGraph. Under **AI settings**, use your own key for OpenAI, Claude, Gemini, OpenRouter, Qwen, DeepSeek, Groq and others. Without a key, fixed rules still build a basic dashboard.

## Scaling results

Measured on AWS with the taxi data and simulated users. The AWS copy was deleted afterwards.

**1. Spark: more machines, more data.** Time to read and add up every trip, middle of three runs.

| Data | 1 machine | 2 | 4 | 8 |
| --- | --- | --- | --- | --- |
| 41 million trips (1 year) | 26 s | 15 s | 9 s | 7 s |
| 259 million (6 years) | 158 s | 85 s | 44 s | 26 s |
| 1.4 billion (14 years) | 957 s | 486 s | 236 s | 130 s |

With 14 years of data, eight machines were 7.4 times as fast as one and cost less per run ($0.14 against $0.23). With one year
they were only 3.8 times as fast, so small data doesn't need them.

**2. Website: more machines, more users.** Typical time to open a dashboard, slower of two rounds.

| Users at once | 1 machine | 2 | 4 |
| --- | --- | --- | --- |
| 100 | 0.10 s | 0.09 s | 0.09 s |
| 300 | 0.27 s | 0.11 s | 0.09 s |
| 1,000 | 11 s, over half failed | 8 s | 0.14 s |
| 2,000 | not tested | not tested | 7 s |

Four machines handled 1,000 users well, though the slowest 5% of pages took up to 2 seconds. The website's processor filled up first;
the database stayed below 25%. Beyond 2,000 users is untested.

**3. What does the work**

| Part | Technology | What the test showed |
| --- | --- | --- |
| Big data | Spark on AWS Glue, S3 | 1,438,340,823 trips became 21,501 rows in about 3 minutes |
| AI workflow | LangGraph, separate workers, Valkey queue | 60 dashboards: 96 s with one worker, 27 s with four (fixed rules, no AI) |
| Privacy | Login and owner check on every request | 52,259 pages checked, none showed another user's data |
| Deployment | GitHub Actions, Docker, CloudFormation | One action creates and tests the copy, another deletes it |

Raw numbers and scripts are in [`experiments`](experiments).

## Run it

You need Docker.

```bash
cp .env.example .env                  # set POSTGRES_PASSWORD
cp backend/.env.example backend/.env  # optional: add a shared AI key
docker compose up --build
```

Open `http://localhost:5173` and create an account. Upload a file, or start with the made-up sample data.

## Security

Each account sees only its own data. People's AI keys are encrypted before they are saved; on AWS, KMS holds the key that unlocks them. The project was reviewed against the
[OWASP Top 10 (2025)](https://owasp.org/Top10/2025/); this is a self-review, not a certification. See [SECURITY.md](SECURITY.md).

## More

- [User guide](docs/guide.md)
- [Architecture](docs/architecture.md): data flow, agents, live database, Spark and AWS templates
- [Development](docs/development.md): local setup, settings, tests and API
- [AWS deployment](infra/README.md): create, test and delete a temporary copy with GitHub Actions

## License

[MIT](LICENSE)
