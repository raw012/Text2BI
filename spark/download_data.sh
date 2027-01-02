#!/usr/bin/env bash
# Download 2024 yellow-taxi trips from New York City's official files (about 690 MB for the year).
# Usage: spark/download_data.sh [folder] [month...]     for example: spark/download_data.sh data 01 02
set -euo pipefail
folder="${1:-data}"; shift || true
[[ $# -gt 0 ]] || set -- 01 02 03 04 05 06 07 08 09 10 11 12
mkdir -p "$folder"
for month in "$@"; do
  [[ "$month" =~ ^(0[1-9]|1[0-2])$ ]] || { echo "Months are 01 to 12." >&2; exit 2; }
  file="yellow_tripdata_2024-$month.parquet"
  [[ -f "$folder/$file" ]] && continue
  curl --fail --silent --show-error --retry 3 --output "$folder/$file.part" "https://d37ci6vzurychx.cloudfront.net/trip-data/$file"
  mv "$folder/$file.part" "$folder/$file"
  echo "$folder/$file"
done
