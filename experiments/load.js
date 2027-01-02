// Imitates people using Text2BI. MODE=pages: open a dashboard, look at it for about ten seconds, repeat.
// MODE=jobs: everyone asks for a new dashboard at the same moment.
import http from "k6/http";
import { check, sleep } from "k6";
import { SharedArray } from "k6/data";
import { Counter, Trend } from "k6/metrics";

const people = new SharedArray("people", () => JSON.parse(open(__ENV.PEOPLE)));
const site = __ENV.SITE;
const api = site + (__ENV.PREFIX === undefined ? "/api" : __ENV.PREFIX);
const amount = Number(__ENV.AMOUNT);
const jobs = __ENV.MODE === "jobs";
const pageTime = new Trend("page_time", true);
const jobTime = new Trend("job_time", true);
const leaks = new Counter("leaks");
const wrong = new Counter("wrong");
const pages = new Counter("pages");

export const options = {
  discardResponseBodies: false,
  summaryTrendStats: ["med", "p(95)", "max", "count"],
  scenarios: {
    main: jobs
      ? { executor: "per-vu-iterations", vus: amount, iterations: 1, maxDuration: "10m" }
      : {
          executor: "ramping-vus", startVUs: 0, gracefulStop: "15s", gracefulRampDown: "0s",
          stages: [{ duration: "20s", target: amount }, { duration: __ENV.HOLD || "50s", target: amount }],
        },
  },
};

const ask = (me, path) => ["GET", api + path, null, { headers: { Cookie: `text2bi_session=${me.token}` }, timeout: "30s" }];

function openDashboard(me) {
  if (__ITER === 0) sleep(Math.random() * 10);
  const start = Date.now();
  const answers = http.batch([
    ask(me, "/dashboards"),
    ask(me, `/dashboards/${me.dashboard}`),
    ask(me, `/query?dataset_id=${me.dataset}&table_id=sample-furniture-sales&metric=Revenue&group_by=Region&filter_field=Channel&filter_value=Online`),
  ]);
  pageTime.add(Date.now() - start);
  pages.add(1);
  const good = answers.every((answer) => answer.status === 200);
  if (!good) wrong.add(1);
  // Each answer must hold this person's private mark and nobody else's.
  if (good && answers.slice(0, 2).some((answer) => (answer.body.match(/Private [0-9a-f]{16}/g) || []).some((mark) => mark !== `Private ${me.mark}`))) leaks.add(1);
  if (good && !answers[0].body.includes(`Private ${me.mark}`)) wrong.add(1);
  if (Math.random() < 0.1) {
    const other = people[Math.floor(Math.random() * people.length)];
    if (other.dashboard !== me.dashboard) {
      const [method, url, body, settings] = ask(me, `/dashboards/${other.dashboard}`);
      if (http.request(method, url, body, settings).status === 200) leaks.add(1);
    }
  }
  sleep(8 + Math.random() * 4);
}

function makeDashboard(me) {
  const headers = { Cookie: `text2bi_session=${me.token}`, "Content-Type": "application/json", Origin: site };
  const start = Date.now();
  const made = http.post(`${api}/workflow_runs/generate`, JSON.stringify({ dataset_id: me.dataset, business_request: `Revenue by region ${me.mark}` }), { headers });
  if (!check(made, { queued: (answer) => answer.status === 200 })) return wrong.add(1);
  for (let tries = 0; tries < 550; tries++) {
    sleep(1);
    const answer = http.get(`${api}/workflow_runs/${made.json("run_id")}`, { headers });
    const status = answer.status === 200 ? answer.json("status") : "";
    if (status === "completed") {
      pages.add(1);
      return jobTime.add(Date.now() - start);
    }
    if (status === "failed") break;
  }
  wrong.add(1);
}

export default function () {
  const me = people[((Number(__ENV.SKIP) || 0) + __VU - 1) % people.length];
  if (jobs) makeDashboard(me);
  else openDashboard(me);
}

export function handleSummary(data) {
  const value = (name, stat) => (data.metrics[name] ? data.metrics[name].values[stat] || 0 : 0);
  const time = jobs ? "job_time" : "page_time";
  return {
    stdout: `RESULT ${JSON.stringify({
      mode: __ENV.MODE, amount, done: value("pages", "count"), seconds: Math.round(data.state.testRunDurationMs / 100) / 10,
      median_ms: Math.round(value(time, "med")), p95_ms: Math.round(value(time, "p(95)")),
      wrong: value("wrong", "count"), leaks: value("leaks", "count"),
    })}\n`,
  };
}
