#!/usr/bin/env bash
# Build the pushed main branch and start it on one Linux server as the online demo.
# Usage: DEPLOY_HOST=user@server PUBLIC_URL=https://example.com bash scripts/deploy.sh
set -euo pipefail

root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
host="${DEPLOY_HOST:?Set DEPLOY_HOST=user@server}"
url="${PUBLIC_URL:?Set PUBLIC_URL=https://your-address}"
commit="$(git -C "$root" rev-parse HEAD)"
release="$(date -u +%Y%m%d%H%M%S)-${commit:0:12}"
[[ "$url" =~ ^https://[a-z0-9.-]+$ ]] || { echo "PUBLIC_URL must be an https address without a path." >&2; exit 1; }

git -C "$root" fetch --quiet origin main
if [[ "$commit" != "$(git -C "$root" rev-parse origin/main)" || -n "$(git -C "$root" status --porcelain)" ]]; then
  echo "Deploy only the committed, pushed main branch." >&2
  exit 1
fi

staging="$(mktemp -d "${TMPDIR:-/tmp}/text2bi-release.XXXXXX")"
trap 'rm -rf -- "$staging"' EXIT
git -C "$root" archive HEAD backend/app backend/skills backend/requirements.txt | tar -xf - -C "$staging"
(cd "$root/frontend" && VITE_API_URL="" npm run build -- --outDir "$staging/page" --emptyOutDir)
COPYFILE_DISABLE=1 tar --no-xattrs -czf "$staging/release.tar.gz" -C "$staging" backend page

ssh -o BatchMode=yes "$host" 'umask 077; mkdir -p "$HOME/text2bi/releases"'
scp -q -o BatchMode=yes "$staging/release.tar.gz" "$host:text2bi/releases/$release.tar.gz"
ssh -o BatchMode=yes "$host" bash -s -- "$release" "$url" < "$root/scripts/activate-release.sh"
