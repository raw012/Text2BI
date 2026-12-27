#!/usr/bin/env bash
# Runs on the server: install one uploaded release, start it, and go back if it doesn't answer.
set -euo pipefail
umask 077

release="$1"; url="$2"
root="$HOME/text2bi"; dir="$root/releases/$release"
port=18100
mkdir -p "$dir" "$root/data/uploads" "$root/logs"
tar -xzf "$root/releases/$release.tar.gz" -C "$dir"
rm -f "$root/releases/$release.tar.gz"

# Settings and the optional shared AI key. Written once; later deployments keep your changes.
if [[ ! -f "$root/settings.env" ]]; then
  cat > "$root/settings.env" <<SETTINGS
HOSTED_DEMO=true
FRONTEND_ORIGIN=$url
BACKEND_PUBLIC_URL=$url
TRUST_PROXY=true
DATABASE_URL=sqlite:///$root/data/text2bi.db
UPLOAD_DIR=$root/data/uploads
AI_KEY_FILE=$root/data/ai-key.secret
MAX_UPLOAD_MB=10
MAX_PARALLEL_RUNS=2
# Shared AI key for visitors. Leave it empty to offer only people's own keys.
QWEN_API_KEY=
QWEN_BASE_URL=https://dashscope.aliyuncs.com/compatible-mode/v1
QWEN_MODEL=qwen-plus
QWEN_VL_MODEL=
# Most tokens all visitors together may use from that key in a day.
SHARED_DAILY_TOKENS=100000
SETTINGS
fi

cat > "$root/start.sh" <<'START'
#!/usr/bin/env bash
# Start Text2BI unless it is already running. Safe to run from cron.
set -eu
umask 077
root="$HOME/text2bi"
exec 9> "$root/start.lock"
flock -n 9 || exit 0
if [[ -f "$root/app.pid" ]] && tr '\0' ' ' < "/proc/$(cat "$root/app.pid")/cmdline" 2>/dev/null | grep -q "uvicorn app.main:app --host 127.0.0.1 --port 18100"; then exit 0; fi
cd "$root/current/backend"
set -a; . "$root/settings.env"; FRONTEND_BUILD_DIR="$root/current/page"; set +a
nohup nice -n 5 "$root/venv/bin/python" -m uvicorn app.main:app --host 127.0.0.1 --port 18100 --no-access-log >> "$root/logs/app.log" 2>&1 9>&- &
echo $! > "$root/app.pid"
START
chmod 700 "$root/start.sh"

if ! "$root/venv/bin/python" -m pip --version > /dev/null 2>&1; then
  python3 -m venv --clear "$root/venv" || { echo "Python can't create an environment with pip here. Install python3-venv, or add pip to $root/venv." >&2; exit 1; }
fi
"$root/venv/bin/python" -m pip install --quiet --no-cache-dir --disable-pip-version-check -r "$dir/backend/requirements.txt"

stop_app() {
  local pid
  pid="$(cat "$root/app.pid" 2>/dev/null || true)"
  if [[ -n "$pid" ]] && tr '\0' ' ' < "/proc/$pid/cmdline" 2>/dev/null | grep -q -- "--port $port"; then
    kill "$pid"
    for _ in {1..20}; do [[ -d "/proc/$pid" ]] || break; sleep 0.5; done
  fi
  rm -f "$root/app.pid"
}
start_and_check() {
  echo "$root/start.sh" | at now 2>/dev/null  # outside this SSH session, which ends its own jobs
  for _ in {1..60}; do
    curl --fail --silent --max-time 2 "http://127.0.0.1:$port/health" > /dev/null && return 0
    sleep 1
  done
  return 1
}

previous="$(readlink "$root/current" 2>/dev/null || true)"
stop_app
ln -sfn "$dir" "$root/current"
if ! start_and_check; then
  tail -n 20 "$root/logs/app.log" >&2
  stop_app
  if [[ -n "$previous" ]]; then ln -sfn "$previous" "$root/current"; start_and_check || true; fi
  echo "The new release did not start; the previous one was restored if there was one." >&2
  exit 1
fi
# Keep the three newest releases.
ls -1d "$root"/releases/*/ | sort | head -n -3 | while read -r old; do
  [[ "$(readlink -f "$old")" == "$(readlink -f "$root/current")" ]] || rm -rf -- "$old"
done
echo "Started $release on port $port."
