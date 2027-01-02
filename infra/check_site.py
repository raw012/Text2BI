"""Use a deployed Text2BI like a visitor would: python3 infra/check_site.py https://address [--taxi]"""

import http.cookiejar
import json
import secrets
import sys
import time
import urllib.error
import urllib.request

site, taxi = sys.argv[1].rstrip("/"), "--taxi" in sys.argv
API = site + ("" if "--no-prefix" in sys.argv else "/api")


def browser():
    return urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))


def call(who, path, body=None, post=False):
    request = urllib.request.Request(API + path, json.dumps(body or {}).encode() if body or post else None,
                                     {"Content-Type": "application/json", "Origin": site})
    try:
        with who.open(request, timeout=90) as answer:
            return answer.status, json.loads(answer.read() or "null")
    except urllib.error.HTTPError as error:
        return error.code, None


def check(name, passed):
    print(("ok    " if passed else "FAIL  ") + name, flush=True)
    if not passed:
        sys.exit(1)


visitor, stranger = browser(), browser()
for _ in range(40):  # a new address can take a few minutes to work everywhere
    try:
        if call(visitor, "/health")[0] == 200:
            break
    except OSError:
        pass
    time.sleep(10)
check("the site answers", call(visitor, "/health")[0] == 200)
email = f"check-{secrets.token_hex(6)}@example.com"
check("an account can be made", call(visitor, "/auth/register", {"email": email, "password": secrets.token_urlsafe(24)})[0] == 201)

if taxi:
    status, data = call(visitor, "/datasets/connect_curated_tlc?table=tlc_daily", post=True)
    check("the app reads what Spark wrote to the database", status == 200 and data["row_count"] == 366)
    sys.exit()

status, data = call(visitor, "/datasets/sample", post=True)
check("data can be added", status == 200)
status, run = call(visitor, "/workflow_runs/generate", {"dataset_id": data["id"], "business_request": "Orders by channel for the sales team"})
check("a run is queued", status == 200)
events = f"/workflow_runs/{run['run_id']}/events"
check("strangers can't watch it", call(stranger, events)[0] == 401)
steps, start = [], time.monotonic()
with visitor.open(urllib.request.Request(API + events), timeout=60) as stream:
    for line in stream:
        if line.startswith(b"data: {\"") and time.monotonic() - start < 300:
            run = json.loads(line[6:])
            steps.append(run["stage"])
            if run["status"] in ("completed", "failed"):
                break
print("      " + " > ".join(dict.fromkeys(steps)))
check("a worker finished the dashboard, with live progress", run["status"] == "completed" and len(set(steps)) > 1)
