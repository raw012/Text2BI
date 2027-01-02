"""One page that answers one question.

The AI picks the question, the columns and the advice in words. Every number, place and
time on the page is worked out from the data, in this file and in pages/answer.js.
"""

import json
import re
from pathlib import Path
from typing import Any

import pandas as pd

from ..schemas import AnswerPlan, DataAnalysisSpec

PAGES = Path(__file__).parents[1] / "pages"
MOST_ROWS = 60_000
DERIVED = ("@weekday", "@month")


def _numbers(frame: pd.DataFrame, field: str) -> pd.Series:
    return pd.to_numeric(frame[field], errors="coerce")


def _is_measure(frame: pd.DataFrame, field: str | None) -> bool:
    return bool(field) and field in frame.columns and pd.api.types.is_numeric_dtype(frame[field]) and _numbers(frame, field).notna().any()


def _groups_well(frame: pd.DataFrame, field: str | None, most: int = 25) -> bool:
    return bool(field) and field in frame.columns and 2 <= frame[field].nunique(dropna=True) <= most


def _plain(text: str | None, longest: int = 60) -> str:
    """AI wording. Words with digits are refused, because numbers must come from the data."""
    text = " ".join((text or "").split()).rstrip(".,")
    return "" if re.search(r"\d|[$€£%<>]", text) else text[:longest]


def choices(tables: dict[str, pd.DataFrame]) -> list[dict[str, Any]]:
    """The values of short columns, so the AI can name and group what really exists."""
    return [
        {"table_id": table_id, "column": str(column), "values": sorted(frame[column].dropna().astype(str).unique())}
        for table_id, frame in tables.items() for column in frame.columns if _groups_well(frame, column, 16)
    ]


def check_plan(plan: AnswerPlan | None, tables: dict[str, pd.DataFrame], request: str = "") -> AnswerPlan | None:
    """Keep what the data supports. Return None when the plan cannot give a true page."""
    if plan is None or plan.table_id not in tables:
        return None
    frame = tables[plan.table_id]
    plan = plan.model_copy(deep=True)
    for name in ("measure", "divide_by", "volume", "where", "when", "date", "year", "month", "split"):
        value = getattr(plan, name)
        if value and value not in frame.columns:  # the column list shows "table.column"
            setattr(plan, name, value.removeprefix(f"{plan.table_id}."))
    if not _is_measure(frame, plan.measure) or plan.measure == plan.divide_by:
        return None
    if plan.divide_by:
        if not _is_measure(frame, plan.divide_by) or _numbers(frame, plan.divide_by).sum() <= 0:
            return None
        plan.aggregation = "sum"
    if plan.volume and not _is_measure(frame, plan.volume):
        plan.volume = None
    if plan.date and (plan.date not in frame.columns or pd.to_datetime(frame[plan.date], errors="coerce", format="mixed").notna().mean() < 0.8):
        plan.date = None
    if not (_groups_well(frame, plan.where) and (_groups_well(frame, plan.when, 31) or (plan.date and plan.when in DERIVED))):
        return None
    for name in ("year", "month"):
        if not plan.date and not getattr(plan, name):  # a column with exactly this name needs no AI to be understood
            setattr(plan, name, next((str(item) for item in frame.columns if str(item).strip().lower() == name and item not in (plan.where, plan.when, plan.split)), None))
        if plan.date or not _groups_well(frame, getattr(plan, name), 60 if name == "year" else 12):
            setattr(plan, name, None)
    if not _groups_well(frame, plan.split, 7):
        plan.split = None
    used = [plan.where, plan.when, plan.year, plan.month, plan.split]
    if len({item for item in used if item}) != len([item for item in used if item]):
        return None
    known = {str(value) for name in (plan.where, plan.when, plan.split) if name in frame.columns for value in frame[name].dropna().unique()}
    plan.labels = {key: label for key, value in plan.labels.items() if key in known and (label := _plain(value, 40))
                   # "Manhattan" is no name for "Manhattan core" while "Upper Manhattan" exists as well.
                   and not any(label.lower() in other.lower() for other in known if other != key)}
    places = set(frame[plan.where].dropna().astype(str))
    plan.groups = [item for item in plan.groups if len(item.values) > 1 and set(item.values) <= places and _plain(item.name, 30)]
    allowed = set(re.findall(r"\d+", request))
    asked = " ".join(request.split())
    short = asked.endswith("?") and len(asked) <= 90 and not re.search(r"[.?!] ", asked)
    question = asked if short else " ".join(plan.question.split())[:90]  # a clear question needs no rewriting
    if not question or set(re.findall(r"\d+", question)) - allowed or re.search(r"[<>]", question):
        question = f"Where is {plan.measure_name or plan.measure} highest?"[:90]
    plan.question = question
    plan.emphasis = plan.emphasis.strip().rstrip("?") + "?" if question.endswith("?") and plan.emphasis else plan.emphasis
    if not question.endswith(plan.emphasis) or plan.emphasis == question:
        plan.emphasis = ""
    plan.unit = plan.unit if plan.unit in {"", "$", "€", "£", "¥"} else ""
    plan.measure_name = _plain(plan.measure_name, 40) or plan.measure.replace("_", " ")[:40]
    plan.volume_name = _plain(plan.volume_name, 30) or (plan.volume or "Records").replace("_", " ")[:30]
    for name, longest in (("per", 16), ("total_name", 30), ("where_name", 20), ("when_name", 20), ("say_best", 60), ("say_most", 60), ("say_split", 60), ("say_low", 60)):
        setattr(plan, name, _plain(getattr(plan, name), longest))
    if not plan.per and plan.divide_by and (unit := re.search(r" per (\w+)$", plan.measure_name)):
        plan.per = unit[1]
    if plan.per and " " not in plan.per:
        plan.per = ("an " if re.match(r"[aeiou]|hour", plan.per.lower()) else "a ") + plan.per
    if "{place}" not in plan.say_best:
        plan.say_best = "Highest in {place}"
    # Most of the activity is there, never all of it.
    plan.say_most = re.sub(r"\b(?:the |a |your )?(?:full|entire|whole) (\w+)", r"most of the \1", plan.say_most)
    if "{place}" not in plan.say_most:
        plan.say_most = "Most of the volume is in {place}"
    if "{split}" not in plan.say_split:
        plan.say_split = "{split} is higher"
    plan.say_low = plan.say_low if plan.say_low and "{" not in plan.say_low else "The lowest level is"
    return plan


def rule_plan(request: str, data: DataAnalysisSpec, tables: dict[str, pd.DataFrame]) -> AnswerPlan | None:
    """A plain plan without AI, when the data has a measure, two groupings and nothing unusual."""
    wanted = request.lower()
    for table_id in data.table_ids:
        frame = tables[table_id]
        measures = [item for item in data.metrics if item.table_id == table_id and item.aggregation in {"sum", "avg"} and _is_measure(frame, item.field)]
        fields = [item.name for item in data.dimensions if item.table_id == table_id and _groups_well(frame, item.name)]
        dates = [item.field for item in data.time_capabilities if item.table_id == table_id and not pd.api.types.is_numeric_dtype(frame[item.field])]
        measures.sort(key=lambda item: item.field.lower().replace("_", " ") not in wanted)
        fields.sort(key=lambda item: item.lower().replace("_", " ") not in wanted)
        if not measures or not fields or (len(fields) < 2 and not dates):
            continue
        plan = check_plan(AnswerPlan(
            question="", table_id=table_id, measure=measures[0].field, aggregation=measures[0].aggregation,
            where=fields[0], where_name=fields[0], when=fields[1] if len(fields) > 1 else "@weekday", when_name=fields[1] if len(fields) > 1 else "weekday",
            date=dates[0] if dates else None, split=fields[2] if len(fields) > 2 else None,
        ), tables)
        if plan:
            return plan
    return None


def _order(values: list[str]) -> list[str]:
    days = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    return sorted(values, key=lambda value: (
        days.index(value.lower()) if value.lower() in days else 9,
        [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", value)],
    ))


def page_data(plan: AnswerPlan, tables: dict[str, pd.DataFrame]) -> dict[str, Any]:
    """Totals for each combination the page can filter by. No single record leaves the server in full."""
    frame = tables[plan.table_id]
    work = pd.DataFrame(index=frame.index)
    dates = pd.to_datetime(frame[plan.date], errors="coerce", format="mixed") if plan.date else None

    def column(field: str | None) -> pd.Series:
        if field == "@weekday":
            return dates.dt.day_name()
        if field == "@month":
            return dates.dt.strftime("%m %b")
        return frame[field].astype("string") if field else pd.Series("", index=frame.index, dtype="string")

    work["year"] = dates.dt.strftime("%Y") if plan.date else column(plan.year)
    month = "@month" if plan.date and plan.when != "@month" else plan.month
    for name, field in (("month", month), ("where", plan.where), ("split", plan.split), ("when", plan.when)):
        work[name] = column(field)
    work["top"] = _numbers(frame, plan.measure)
    if plan.divide_by:
        work["bottom"] = _numbers(frame, plan.divide_by)
    else:
        work["bottom"] = work["top"].notna().astype(int)
    work["volume"] = _numbers(frame, plan.volume) if plan.volume else 1
    keys = ["year", "month", "where", "split", "when"]
    work = work.dropna(subset=[*keys, "top", "bottom"])
    totals = work.groupby(keys, observed=True)[["volume", "top", "bottom"]].sum().reset_index()
    if len(totals) > MOST_ROWS or totals.empty:
        raise ValueError("This data is too detailed for a one-page answer.")
    lists = {name: _order(totals[name].unique().tolist()) for name in keys}
    for name in keys:
        places = {value: index for index, value in enumerate(lists[name])}
        totals[name] = totals[name].map(places)
    rows = [[*map(int, row[:5]), *(round(float(value), 2) for value in row[5:])] for row in totals.itertuples(index=False, name=None)]
    return {"plan": plan.model_dump(mode="json"), "lists": lists, "rows": rows, "ratio": bool(plan.divide_by) or plan.aggregation == "avg"}


def render_answer(plan: AnswerPlan | None, tables: dict[str, pd.DataFrame]) -> str:
    # The stored plan may have been edited, and the data replaced, so it is checked again.
    checked = check_plan(plan, tables, plan.question if plan else "")
    if not checked:
        raise ValueError("This dashboard has no one-page answer.")
    data = json.dumps(page_data(checked, tables), ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
    page = (PAGES / "answer.html").read_text(encoding="utf-8")
    return page.replace("/*LOGIC*/", (PAGES / "answer.js").read_text(encoding="utf-8")).replace("/*DATA*/", data)
