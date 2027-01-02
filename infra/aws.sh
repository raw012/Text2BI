#!/usr/bin/env bash
# Usage: infra/aws.sh deploy | spark | history | spark-scaling | user-scaling | remove | remove-old
# GitHub Actions runs this (.github/workflows/aws.yml). It needs the roles from infra/access.yml.
set -euo pipefail
export AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1 AWS_PAGER=""
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
app=text2bi-demo images=text2bi-demo-images
account="$(aws sts get-caller-identity --query Account --output text)"
role="arn:aws:iam::$account:role/text2bi-cloudformation"

output() { aws cloudformation describe-stacks --stack-name "$1" --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue" --output text; }
exists() { aws cloudformation describe-stacks --stack-name "$1" >/dev/null 2>&1; }

stack() { # name, template, parameters...
  local name="$1" template="$2"; shift 2
  aws cloudformation deploy --stack-name "$name" --template-file "$root/infra/$template" --role-arn "$role" \
    --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --tags project=text2bi ${1:+--parameter-overrides "$@"} || {
    aws cloudformation describe-stack-events --stack-name "$name" \
      --query "StackEvents[?contains(ResourceStatus,'FAILED')].[LogicalResourceId,ResourceStatusReason]" --output text | head -20
    return 1
  }
}

push() { # name, folder, address, build options...
  local name="$1" folder="$2" uri="$3"; shift 3
  aws ecr describe-images --repository-name "text2bi-$name" --image-ids "imageTag=$tag" >/dev/null 2>&1 && return
  docker build --quiet --platform linux/amd64 --tag "$uri:$tag" "$@" "$root/$folder"
  docker push --quiet "$uri:$tag"
}

deploy() {
  tag="$(git -C "$root" rev-parse HEAD)"
  stack "$images" images.yml
  local backend frontend
  backend="$(output "$images" BackendUri)" frontend="$(output "$images" FrontendUri)"
  aws ecr get-login-password | docker login --username AWS --password-stdin "${backend%%/*}" >/dev/null
  push backend backend "$backend"
  push frontend frontend "$frontend" --build-arg VITE_API_URL=/api
  stack "$app" app.yml "BackendImage=$backend:$tag" "FrontendImage=$frontend:$tag"
  python3 "$root/infra/check_site.py" "$(output "$app" Url)"
  check_keys
}

check_keys() { # inside the private network, with the same permissions as the app
  local cluster task code
  cluster="$(output "$app" Cluster)"
  task="$(aws ecs run-task --cluster "$cluster" --launch-type FARGATE --task-definition "$(output "$app" WorkerTask)" \
    --network-configuration "$(output "$app" Network)" --query 'tasks[0].taskArn' --output text \
    --overrides "$(python3 -c 'import json,sys; print(json.dumps({"containerOverrides":[{"name":"worker","command":["python","-c",open(sys.argv[1]).read()]}]}))' "$root/infra/check_keys.py")")"
  aws ecs wait tasks-stopped --cluster "$cluster" --tasks "$task"
  code="$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task" --query 'tasks[0].containers[0].exitCode' --output text)"
  [ "$code" = 0 ] || { echo "FAIL  AI keys are not locked as expected ($code). See the worker's log." >&2; return 1; }
  echo "ok    AI keys are locked by KMS and tied to their owner"
}

spark() {
  local bucket job folder run state
  bucket="$(output "$app" Bucket)" job="$(output "$app" SparkJob)" folder="$(mktemp -d)"
  for month in 01 02 03 04 05 06 07 08 09 10 11 12; do
    "$root/spark/download_data.sh" "$folder" "$month" >/dev/null
    aws s3 mv --quiet "$folder/yellow_tripdata_2024-$month.parquet" "s3://$bucket/spark/raw/"
  done
  # The Spark machines have no internet access, so their one extra package comes from storage.
  python3 -m pip download --quiet --dest "$folder/wheels" --only-binary=:all: --python-version 3.11 \
    --platform manylinux_2_17_x86_64 --platform manylinux2014_x86_64 "$(grep '^psycopg' "$root/spark/requirements.txt")"
  aws s3 cp --quiet --recursive "$folder/wheels" "s3://$bucket/spark/wheels/"
  aws s3 cp --quiet "$root/spark/tlc_pipeline.py" "s3://$bucket/spark/tlc_pipeline.py"
  local wheels
  wheels="$(cd "$folder/wheels" && printf "s3://$bucket/spark/wheels/%s," *.whl)"
  run="$(aws glue start-job-run --job-name "$job" --number-of-workers 5 --worker-type G.1X --query JobRunId --output text \
    --arguments "$(python3 -c 'import json,sys; print(json.dumps({"--additional-python-modules": sys.argv[1], "--python-modules-installer-option": "--no-deps"}))' "${wheels%,}")")"
  while state="$(aws glue get-job-run --job-name "$job" --run-id "$run" --query JobRun.JobRunState --output text)"; do
    case "$state" in
      SUCCEEDED) break ;;
      FAILED|ERROR|TIMEOUT|STOPPED|EXPIRED)
        aws glue get-job-run --job-name "$job" --run-id "$run" --query JobRun.ErrorMessage --output text; return 1 ;;
    esac
    sleep 15
  done
  aws glue get-job-run --job-name "$job" --run-id "$run" --output text \
    --query "join('',['Spark finished in ',to_string(JobRun.ExecutionTime),' s on ',to_string(JobRun.NumberOfWorkers),' machines, one of them directing'])"
  aws logs filter-log-events --log-group-name /aws-glue/jobs/output --log-stream-name-prefix "$run" \
    --query 'events[].message' --output text | grep -oE '\{"[a-z_]+":.*\}' || true
  python3 "$root/infra/check_site.py" "$(output "$app" Url)" --taxi
}

remove() {
  local bucket secret left
  if exists "$app"; then
    bucket="$(output "$app" Bucket)"
    [[ "$bucket" == text2bi-demo-* ]] && aws s3 rm --quiet --recursive "s3://$bucket"
    aws cloudformation delete-stack --stack-name "$app" --role-arn "$role"
    aws cloudformation wait stack-delete-complete --stack-name "$app"
  fi
  if exists "$images"; then
    aws cloudformation delete-stack --stack-name "$images" --role-arn "$role"
    aws cloudformation wait stack-delete-complete --stack-name "$images"
  fi
  for secret in $(aws secretsmanager list-secrets --filters Key=name,Values=text2bi/connectors/ --query 'SecretList[].ARN' --output text); do
    aws secretsmanager delete-secret --secret-id "$secret" --force-delete-without-recovery >/dev/null
  done
  if exists "$app" || exists "$images"; then echo "Something is still there. Check CloudFormation in the AWS console." >&2; return 1; fi
  # The tag index can list deleted things for a while, so this is a note, not a failure.
  left="$(aws resourcegroupstaggingapi get-resources --tag-filters Key=project,Values=text2bi --query 'ResourceTagMappingList[].ResourceARN' --output text | tr '\t' '\n' | sed "s/$account/ACCOUNT/")"
  echo "Removed.${left:+ Still listed by AWS:
$left}"
}

# A safety net for a forgotten demo: remove it after KEEP_HOURS.
remove_old() {
  local created
  exists "$app" || exists "$images" || { echo "Nothing is running."; return; }
  created="$(aws cloudformation describe-stacks --stack-name "$(exists "$app" && echo "$app" || echo "$images")" --query 'Stacks[0].CreationTime' --output text)"
  if python3 -c 'import sys; from datetime import datetime, timezone, timedelta; sys.exit(datetime.now(timezone.utc) - datetime.fromisoformat(sys.argv[1]) >= timedelta(hours=float(sys.argv[2])))' \
    "$created" "${KEEP_HOURS:-6}"; then
    echo "Still within ${KEEP_HOURS:-6} hours."
    return
  fi
  remove
}

case "${1:-}" in
  deploy|spark|remove) "$1" ;;
  history|spark-scaling|user-scaling) exec "$root/experiments/run.sh" "$1" ;;
  remove-old) remove_old ;;
  *) sed -n '2p' "$0" >&2; exit 2 ;;
esac
