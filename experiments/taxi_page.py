"""Upload the 14-year taxi table to a running Text2BI, ask the question, and save the page the AI planned.

python experiments/taxi_page.py https://SITE/api taxi_history.csv page.html
"""

import json
import secrets
import sys
import time
import urllib.request
from http.cookiejar import CookieJar

QUESTION = "Where should a New York taxi fleet send its cars to earn the most per hour?"
site, table, page = sys.argv[1:4]
browser = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))


def call(path, body=None, kind="application/json"):
    data = body if isinstance(body, bytes) or body is None else json.dumps(body).encode()
    with browser.open(urllib.request.Request(site + path, data, {"Content-Type": kind}), timeout=120) as answer:
        return answer.read()


email, password = f"taxi-{secrets.token_hex(4)}@example.com", secrets.token_urlsafe(18)
call("/auth/register", {"email": email, "password": password})
edge = secrets.token_hex(12)
form = (f'--{edge}\r\nContent-Disposition: form-data; name="files"; filename="nyc_taxi_2011_2024.csv"\r\nContent-Type: text/csv\r\n\r\n').encode()
dataset = json.loads(call("/upload_dataset", form + open(table, "rb").read() + f"\r\n--{edge}--\r\n".encode(), f"multipart/form-data; boundary={edge}"))
print("RESULT", json.dumps({"rows": dataset["row_count"], "columns": dataset["column_count"]}))
start = time.time()
run = json.loads(call("/workflow_runs/generate", {"dataset_id": dataset["id"], "business_request": QUESTION}))["run_id"]
while (state := json.loads(call(f"/workflow_runs/{run}")))["status"] not in {"completed", "failed"}:
    time.sleep(2)
if state["status"] == "failed":
    sys.exit(f"The run failed: {state.get('error')}")
result = state["result"]
with open(page, "wb") as file:
    file.write(call(f"/dashboards/{result['dashboard_id']}/answer"))
print("RESULT", json.dumps({"seconds": round(time.time() - start, 1), "note": result.get("ai_note"), "plan": result["dashboard"]["answer"]}, ensure_ascii=False))
