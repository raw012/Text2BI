// Works out every number on the page. Takes totals per year, month, place, split and time.
function answer(data) {
  const { plan, lists, rows, ratio } = data, MONTHS = lists.month.length > 1 ? lists.month : [];
  const label = (value) => plan.labels[value] || value;
  const total = (test) => {
    let volume = 0, top = 0, bottom = 0;
    for (const r of rows) if (test(r)) { volume += r[5]; top += r[6]; bottom += r[7]; }
    return { volume, top, bottom, value: ratio ? (bottom ? top / bottom : 0) : top };
  };
  const short = (v, money) => {
    const a = Math.abs(v), u = money ? plan.unit : "";
    const text = a >= 1e9 ? (a / 1e9).toFixed(2) + "B" : a >= 1e6 ? (a / 1e6).toFixed(money && a >= 1e8 ? 0 : 1) + "M"
      : a >= 1e4 ? (a / 1e3).toFixed(a >= 1e5 ? 0 : 1) + "K" : a >= 20 || Number.isInteger(a) ? Math.round(a).toLocaleString("en") : a.toFixed(a < 1 ? 2 : 1);
    return (v < 0 ? "-" : "") + u + text;
  };
  const percent = (v) => Math.round(v * 100) + "%";

  // Hours such as "06-09 h" read as clock times, and the day starts in the morning.
  const hours = lists.when.map((v) => /^(\d{1,2})\s*[-–]\s*(\d{1,2})\s*h?$/.exec(v)).map((m) => m && [+m[1], +m[2]]);
  const clock = hours.every((h) => h && h[0] < h[1] && h[1] <= 24);
  const ordered = clock || /^@/.test(plan.when) || lists.when.every((v) => /^\d/.test(v));
  const say = (h) => (h % 24 === 0 ? "midnight" : h === 12 ? "noon" : (h % 12) + (h < 12 ? " am" : " pm"));
  const tick = (h) => (h % 12 || 12) + (h % 24 < 12 ? " am" : " pm");
  const bare = (v) => label(v).replace(/^\d+\s+(?=\D)/, "");
  const order = lists.when.map((_, i) => i);
  if (clock) order.sort((a, b) => ((hours[a][0] + 18) % 24) - ((hours[b][0] + 18) % 24));
  const columns = order.map((i) => (clock ? tick(hours[i][0]) : bare(lists.when[i])));
  const during = (from, to) => {
    if (clock) {
      const a = say(hours[from][0]), b = say(hours[to][1]), [x, y] = [a.split(" "), b.split(" ")];
      return "from " + (x[1] && x[1] === y[1] ? x[0] : a) + " to " + b;
    }
    const a = bare(lists.when[from]), b = bare(lists.when[to]);
    return (/^@weekday/.test(plan.when) ? "on " : "in ") + (from === to ? a : a + " to " + b);
  };

  // The places that earn the most over the latest year, and the busiest place to compare them with.
  const last = lists.year.length - 1, all = total((r) => r[0] === last);
  const places = lists.where.map((name, i) => ({ i, name, ...total((r) => r[0] === last && r[2] === i) }))
    .filter((p) => p.volume > all.volume * 0.01 && !/^(other|unknown|n\/a)$/i.test(p.name)).sort((a, b) => b.value - a.value);
  const best = places.length ? places.filter((p) => ratio ? p.value >= places[0].value * 0.95 : p === places[0]) : [];
  const group = new Set(best.map((p) => p.i));
  const named = plan.groups.find((g) => g.values.length === best.length && best.every((p) => g.values.includes(p.name)));
  const join = (names) => names.length > 2 ? names.slice(0, -1).join(", ") + " and " + names.at(-1) : names.join(" and ");
  
  // "JFK Airport" and "LaGuardia Airport" read better as "JFK and LaGuardia airports".
  const full = best.map((p) => p.name), kind = full.length > 1 && full.every((n) => / /.test(n) && n.split(" ").at(-1) === full[0].split(" ").at(-1)) ? full[0].split(" ").at(-1) + "s" : "";
  const tail = " " + kind.slice(0, -1).toLowerCase(), cut = kind && best.every((p) => label(p.name).toLowerCase().endsWith(tail));
  const groupWords = join(best.map((p) => (cut ? label(p.name).slice(0, -tail.length) : label(p.name))).sort()) + (cut ? tail + "s" : ""), groupName = kind || (named ? named.name : groupWords);
  const rest = places.filter((p) => !group.has(p.i)).sort((a, b) => b.volume - a.volume)[0];
  const fill = (text, key, value) => text.replaceAll(`{${key}}`, value);

  function view(Y, C, D) {
    const now = (test = () => true, y = Y, d = D) => total((r) => r[0] === y && (d < 0 || r[3] === d) && test(r));
    const inGroup = (r) => group.has(r[2]), a = now(), g = now(inGroup);
    // A year that is still running is compared with the same months of the other year.
    const months = new Set(rows.filter((r) => r[0] === Y).map((r) => r[1])), same = (r) => months.has(r[1]);
    const change = (key, test) => { if (C < 0) return null; const c = now((r) => same(r) && test(r), C)[key], n = now(test)[key]; return c ? n / c - 1 : null; };
    const every = () => true, few = a.volume * 0.00013;
    const kpis = [{ name: plan.measure_name, value: short(a.value, true), change: change("value", every) }];
    if (best.length) kpis.push({ name: `${groupName}: ${plan.measure_name.toLowerCase()}`, value: short(g.value, true), change: change("value", inGroup) });
    kpis.push({ name: plan.volume_name, value: short(a.volume), change: change("volume", every) });
    if (plan.divide_by) kpis.push({ name: plan.total_name || plan.measure.replaceAll("_", " "), value: short(a.top, true), change: change("top", every) });

    const heat = lists.where.map((name, i) => ({
      i, name: label(name), value: now((r) => r[2] === i).value,
      cells: order.map((t) => { const x = now((r) => r[2] === i && r[4] === t); return x.volume > few && x.bottom ? x.value : null; }),
    })).filter((p) => p.cells.some((c) => c !== null) && !/^(other|unknown|n\/a)$/i.test(lists.where[p.i])).sort((x, y) => y.value - x.value).slice(0, 8);

    // The group's best time: the longest run at least a fifth above its own level.
    const level = order.map((t) => now((r) => inGroup(r) && r[4] === t)), insights = [];
    let run = null;
    if (ratio && best.length) {
      const high = level.map((x) => x.value >= g.value * 1.2 && x.volume > few);
      if (ordered) for (let i = 0; i < high.length; i++) { let j = i; while (high[j]) j++; if (j > i && (!run || j - i > run[1] - run[0] + 1)) run = [i, j - 1]; i = Math.max(i, j - 1); }
      if (!run) { const top = level.reduce((m, x, i) => (x.volume > few && x.value > (level[m]?.value ?? -Infinity) ? i : m), -1); run = top < 0 ? null : [top, top]; }
      if (run) {
        const slots = new Set(order.slice(run[0], run[1] + 1)), then = (r) => slots.has(r[4]);
        const x = now((r) => inGroup(r) && then(r)), other = rest && now((r) => r[2] === rest.i && then(r));
        if (other?.value && x.value > other.value) insights.push({ value: short(x.value, true), unit: plan.per, text: fill(plan.say_best, "place", groupWords), time: during(order[run[0]], order[run[1]]), note: `${percent(x.value / other.value - 1)} more than ${label(rest.name)}` });
        else run = null;
      }
      const shares = lists.where.map((name, i) => ({ i, name, volume: now((r) => r[2] === i).volume })).sort((x, y) => y.volume - x.volume);
      if (a.volume) insights.push({ value: percent(shares[0].volume / a.volume), unit: `of ${plan.volume_name.toLowerCase()}`, text: fill(plan.say_most, "place", label(shares[0].name)), time: clock ? "all day" : "",
        note: group.has(shares[0].i) ? "" : `${groupName}: ${percent(g.volume / a.volume)} of ${plan.volume_name.toLowerCase()}` });
    } else if (best.length && a.top) {
      insights.push({ value: short(g.value, true), unit: plan.per, text: fill(plan.say_best, "place", groupWords), time: "", note: `${percent(g.value / a.top)} of the total` });
    }

    // Where the split matters most, over all of its values.
    if (plan.split) {
      const whole = now(every, Y, -1);
      let top = null;
      lists.split.forEach((name, s) => (ratio ? order : [-1]).forEach((t) => {
        const at = (r) => t < 0 || r[4] === t, x = now((r) => r[3] === s && at(r), Y, -1), y = now((r) => r[3] !== s && at(r), Y, -1);
        const gap = ratio ? (y.value ? x.value / y.value - 1 : 0) : x.value / (whole.value || 1);
        if (x.volume >= whole.volume * 0.01 && gap > (top?.gap ?? 0)) top = { gap, name, t, x };
      }));
      if (top) insights.push({ value: short(top.x.value, true), unit: plan.per, text: fill(plan.say_split, "split", label(top.name).toLowerCase()), time: top.t < 0 ? "" : during(top.t, top.t),
        note: !ratio ? `${percent(top.gap)} of the total` : lists.split.length === 2 ? `${percent(top.gap)} more than ${label(lists.split.find((n) => n !== top.name)).toLowerCase()}s`.replace(/ss$/, "s") : `${percent(top.gap)} more than the rest` });
    }
    const slots = order.map((t) => ({ t, ...now((r) => r[4] === t) })).filter((x) => x.volume > a.volume * 0.005);
    if (slots.length > 1) {
      const low = slots.reduce((m, x) => (x.value < m.value ? x : m));
      insights.push({ value: short(low.value, true), unit: plan.per, text: plan.say_low, time: during(low.t, low.t), note: `The average is ${short(ratio ? a.value : a.value / slots.length, true)}` });
    }
    insights.forEach((x) => { x.text = x.text[0].toUpperCase() + x.text.slice(1); });

    const line = (key, count) => [[groupName, inGroup, true], ...(rest ? [[label(rest.name), (r) => r[2] === rest.i, false]] : [])]
      .map(([name, test, main]) => ({ name, main, values: Array.from({ length: count }, (_, i) => key === 0 ? total((r) => r[0] === i && (D < 0 || r[3] === D) && same(r) && test(r)).value : now((r) => r[key] === i && test(r)).value) }));
    const bars = (key, names) => ({ names, values: names.map((_, i) => now((r) => r[key] === i).value) });
    const time = { names: columns, values: order.map((t) => now((r) => r[4] === t).value) };
    const byMonth = MONTHS.length && { title: "month", ...bars(1, MONTHS.map(bare)) };
    return {
      kpis, heat, insights, columns, few, run: run && [run[0], run[1]], group,
      lines: lists.year.length > 2 ? { title: `${lists.year[0]} to ${lists.year[last]}`, names: lists.year, mark: Y, series: line(0, lists.year.length) }
        : byMonth ? { title: "by month", names: MONTHS.map(bare), mark: -1, series: line(1, MONTHS.length) } : null,
      bars: lists.year.length > 2 && byMonth ? byMonth : plan.split && lists.split.length > 1 ? { title: plan.split, names: lists.split.map(label), values: lists.split.map((_, s) => now((r) => r[3] === s, Y, -1).value) } : { title: plan.when_name || "time", ...time },
    };
  }
  return { view, short, label, groupName, last };
}
if (typeof module !== "undefined") module.exports = { answer };
