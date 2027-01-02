#!/usr/bin/env bash
# Usage: experiments/run.sh history | spark-scaling | user-scaling
# Measures a running AWS demo with different numbers of machines. Prints one RESULT line per measurement.
# With SITE and PEOPLE set, user-scaling measures that site once instead, without AWS.
set -euo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1 AWS_PAGER=""
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
k6=grafana/k6@sha256:d41bb79cd8de5a7ad619b53570e3712633e8bff0937010a5c6c57a4747e7a276 # 2.4.0
work="$(mktemp -d)"
source_url=https://d37ci6vzurychx.cloudfront.net/trip-data

outputs() {
  aws cloudformation describe-stacks --stack-name text2bi-demo --output text --query 'Stacks[0].Outputs[].[OutputKey,OutputValue]' > "$work/outputs"
}
output() { awk -F'\t' -v key="$1" '$1==key{print $2}' "$work/outputs"; }

# ------------------------------------------------------------------ Spark
fetch() { # month like 2011-01
  local file="yellow_tripdata_$1.parquet"
  curl -sSf --retry 5 --retry-all-errors -o "$work/$file" "$source_url/$file"
  aws s3 mv --quiet "$work/$file" "s3://$bucket/spark/trips/${1%-*}/$file"
}

copy_trips() {
  [ "$(aws s3 ls --recursive "s3://$bucket/spark/trips/" | wc -l)" -ge 168 ] && return
  export bucket work source_url
  export -f fetch
  echo "Copying 14 years of public taxi files."
  for year in $(seq 2011 2024); do printf "$year-%02d\n" $(seq 1 12); done | xargs -P 6 -I{} bash -c 'set -e; fetch {}'
  aws s3 ls --recursive --summarize "s3://$bucket/spark/trips/" | tail -2
}

history() { # 8 machines do the work, one directs it
  outputs
  bucket="$(output Bucket)" job="$(output HistoryJob)"
  copy_trips
  curl -sSf "${source_url%/*}/misc/taxi_zone_lookup.csv" | aws s3 cp --quiet - "s3://$bucket/spark/zones.csv"
  aws s3 cp --quiet "$root/spark/taxi_history.py" "s3://$bucket/spark/taxi_history.py"
  spark_run 8 30
  aws s3 cp --quiet --recursive --exclude '*' --include '*.csv' "s3://$bucket/spark/output/taxi_history/" "$work/history/"
  wc -lc "$work"/history/*.csv
  # The website turns Spark's table into one page with the real AI.
  python3 "$root/experiments/taxi_page.py" "$(output Url)/api" "$work"/history/*.csv "$work/taxi_page.html"
  aws s3 cp --quiet "$work/taxi_page.html" "s3://$bucket/spark/output/taxi_page.html"
}

spark_run() { # working machines, minutes. One more machine directs the work.
  local id state
  id="$(aws glue start-job-run --job-name "$job" --number-of-workers "$(($1 + 1))" --worker-type G.1X --timeout "${2:-75}" \
    --arguments "{\"--machines\":\"$1\"}" --query JobRunId --output text)"
  while state="$(aws glue get-job-run --job-name "$job" --run-id "$id" --query JobRun.JobRunState --output text)"; do
    case "$state" in SUCCEEDED|FAILED|ERROR|TIMEOUT|STOPPED|EXPIRED) break ;; esac
    sleep 15
  done
  aws glue get-job-run --job-name "$job" --run-id "$id" --output json \
    --query 'JobRun.{machines:NumberOfWorkers,billed_seconds:ExecutionTime,state:JobRunState,error:ErrorMessage}' | tr -d '\n' | sed 's/^/JOB /;s/$/\n/'
  for _ in 1 2 3 4; do # logs can arrive a little late
    aws logs filter-log-events --log-group-name /aws-glue/jobs/output --log-stream-name-prefix "$id" \
      --query 'events[].message' --output text | grep -oE 'RESULT \{[^}]*\}' > "$work/spark-$1" && break
    sleep 10
  done
  cat "$work/spark-$1"
  [ "$state" = SUCCEEDED ]
}

spark_scaling() {
  outputs
  bucket="$(output Bucket)" job="$(output ScalingJob)"
  copy_trips
  aws s3 cp --quiet "$root/experiments/spark_scaling.py" "s3://$bucket/spark/spark_scaling.py"
  local pids=() failed=0
  for machines in 1 2 4 8; do spark_run "$machines" & pids+=($!); done
  for pid in "${pids[@]}"; do wait "$pid" || failed=1; done
  return "$failed"
}

# ------------------------------------------------------------------ users
load() { # mode, amount
  docker run --rm --network host --ulimit nofile=100000:100000 --user "$(id -u)" \
    -v "$root/experiments/load.js:/load.js:ro" -v "$PEOPLE:/people.json:ro" \
    -e PEOPLE=/people.json -e SITE="$SITE" -e MODE="$1" -e AMOUNT="$2" -e PREFIX="${PREFIX-/api}" \
    "$k6" run --quiet --no-usage-report /load.js 2>"$work/k6" | grep '^RESULT' || { tail -5 "$work/k6" >&2; return 1; }
}

climb() { # machines, amounts... stops at the first amount the site can't keep up with
  local machines="$1" line; shift
  for amount in "$@"; do
    line="$(load pages "$amount")"
    echo "RESULT {\"web\":$machines,${line#*\{}"
    python3 -c 'import json,sys; r=json.loads(sys.argv[1][7:]); sys.exit(r["p95_ms"] > 5000 or r["wrong"] > r["done"] * 0.05)' "$line" || break
  done
}

scale() { # service, machines
  aws ecs update-service --cluster "$cluster" --service "$1" --desired-count "$2" >/dev/null
  aws ecs wait services-stable --cluster "$cluster" --services "$1"
}

busiest() { # label, start time: how hard the website and the database worked, to find the bottleneck
  local end; end="$(date -u +%FT%TZ)"
  for item in "AWS/ECS ClusterName $cluster ServiceName $(output WebService)" "AWS/RDS DBInstanceIdentifier $(output Database)"; do
    # shellcheck disable=SC2086
    set -- "$1" "$2" $item
    echo "CPU $1 $3 $(aws cloudwatch get-metric-statistics --namespace "$3" --metric-name CPUUtilization --start-time "$2" --end-time "$end" \
      --period 60 --statistics Average --dimensions "Name=$4,Value=$5" ${6:+"Name=$6,Value=$7"} --query 'max(Datapoints[].Average)' --output text)%"
  done
}

make_people() {
  local task reason
  task="$(aws ecs run-task --cluster "$cluster" --launch-type FARGATE --task-definition "$(output WorkerTask)" \
    --network-configuration "$(output Network)" --query 'tasks[0].taskArn' --output text \
    --overrides "$(python3 -c 'import json,sys; print(json.dumps({"containerOverrides":[{"name":"worker","command":["python","-c",open(sys.argv[1]).read()],"environment":[{"name":"USERS","value":"10000"}]}]}))' "$root/experiments/seed.py")")"
  aws ecs wait tasks-stopped --cluster "$cluster" --tasks "$task"
  reason="$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task" --query 'tasks[0].containers[0].exitCode' --output text)"
  [ "$reason" = 0 ] || { echo "Making test accounts failed ($reason)." >&2; return 1; }
  export PEOPLE="$work/people.json"
  aws s3 cp --quiet "s3://$(output Bucket)/datasets/load-test.json" "$PEOPLE"
  chmod 644 "$PEOPLE"; chmod 755 "$work"
}

user_scaling() {
  if [ -n "${SITE:-}" ]; then climb 1 "${AMOUNT:-50}"; load jobs "${JOBS:-5}"; return; fi
  outputs
  cluster="$(output Cluster)" SITE="$(output Url)"
  export SITE
  echo "Making 10,000 test accounts."
  make_people
  local start
  for machines in 1 2 4; do
    scale "$(output WebService)" "$machines"
    start="$(date -u +%FT%TZ)"
    climb "$machines" 100 300 1000 2000 3000 5000 10000
    sleep 30
    climb "$machines" 100 300 1000 2000 3000 5000 10000 # a second round, to see whether the numbers hold
    sleep 90 # let the last minute of measurements arrive, and the site calm down
    busiest "web=$machines" "$start"
  done
  scale "$(output WebService)" 1
  for machines in 1 2 4; do
    scale "$(output WorkerService)" "$machines"
    load jobs 60 | sed "s/{/{\"workers\":$machines,/"
  done
  scale "$(output WorkerService)" 1
}

case "${1:-}" in
  history) history ;;
  spark-scaling) spark_scaling ;;
  user-scaling) user_scaling ;;
  *) sed -n '2,4p' "$0" >&2; exit 2 ;;
esac
