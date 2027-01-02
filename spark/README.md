# NYC TLC Spark pipeline

Use the [NYC TLC official Parquet downloads](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page).
The January 2024 yellow-taxi file is a useful first local input. Download it with `spark/download_data.sh data 01`, or leave out `01` for the whole year (about 690 MB). Install Java
17 and Python 3.11, then install `spark/requirements.txt` in a virtual
environment. Run from the repository root:

```powershell
python spark/tlc_pipeline.py --input data/yellow_tripdata_2024-01.parquet --year 2024 --profile-output data/profile-2024-01.json
```

The job prints input row and partition counts, daily aggregate row count, and
pickup-zone aggregate row count. Open the local Spark UI at `localhost:4040`
while it runs and confirm more than one task. Compare null counts and numeric
min/max/mean from `profile-2024-01.json` with Pandas on the same small sample.
For a single month, `curated.tlc_daily` should have one row per pickup date in
that month, after excluding dates outside the requested year and records with
null pickup zone.

To publish to local PostgreSQL, set `CURATED_DATABASE_URL` to a Postgres
connection string in your shell before running the job. The job creates
`curated.tlc_daily` and `curated.tlc_pickup_zone` and replaces only the
requested year in one transaction. Running it twice will not duplicate rows.
Call `POST /datasets/connect_curated_tlc?table=tlc_daily` on an app instance
using the same PostgreSQL database. It registers the small serving table using
server-side credentials. Select the resulting source in the dashboard workflow;
the app loads a few hundred curated rows instead of raw trip records. Reconnect
after each pipeline run until the live connector in phase 3 is configured.

To run it on four AWS machines, see the [AWS guide](../infra/README.md). The same script runs there and prints how many
machines took part.

## 14 years

`taxi_history.py` reduces every trip from 2011 to 2024 to one table: year, month, weekday or weekend, three-hour block and area. On eight AWS
machines it read 1,438,340,823 trips in 180 seconds, kept 1,419,206,297 and wrote 21,501 rows. Run it with the `history` action in the
[AWS guide](../infra/README.md). Times for 1 to 8 machines are in the [main README](../README.md#scaling-results).

## Results

[`results/`](results) holds the output for all of 2024: 366 days and 263 pickup zones from 41,169,720 trips. Each file can be
uploaded to Text2BI. Source: [NYC Taxi & Limousine Commission](https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page).
