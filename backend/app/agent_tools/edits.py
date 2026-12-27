"""Dashboard edits: simple ones understood without AI, and the short change list the AI returns."""

import re

from pydantic import ValidationError

from ..schemas import ComponentSchema, DashboardSchema, DataAnalysisSpec, DesignChanges, FilterSchema, LayoutSchema, QuerySchema
from .business import aggregate_name
from .dashboard import _slug, _theme, normalize_layout

TYPES = {"bar": "bar", "column": "bar", "line": "line", "pie": "pie", "area": "area",
         "柱状": "bar", "柱形": "bar", "条形": "bar", "折线": "line", "饼": "pie", "饼状": "pie", "面积": "area"}
COLOURS = {
    "blue": ("#2563EB", "#14B8A6"), "green": ("#15803D", "#0EA5E9"), "red": ("#DC2626", "#475569"),
    "purple": ("#7C3AED", "#EC4899"), "orange": ("#EA580C", "#0F766E"), "black": ("#111827", "#6B7280"),
}
COLOURS |= {chinese: COLOURS[english] for chinese, english in
            (("蓝", "blue"), ("绿", "green"), ("红", "red"), ("紫", "purple"), ("橙", "orange"), ("黑", "black"))}
_EN, _ZH = "|".join(["bar", "column", "line", "pie", "area"]), "柱状|柱形|条形|折线|饼状|饼|面积"
_NAMES, _NAMES_ZH = "blue|green|red|purple|orange|black", "蓝|绿|红|紫|橙|黑"
CHART_TYPE = [re.compile(rf"(?:make|change|turn|switch|convert|show) (?:the )?(.+?)(?: (?:chart|graph))?(?: (?:to|into|as))? (?:an? )?({_EN})(?: (?:chart|graph))?"),
              re.compile(rf"(?:把|将)?(.+?)(?:的?图表|图)?(?:改成|改为|换成|变成)({_ZH})图")]
REMOVE = [re.compile(r"(?:remove|delete|drop) (?:the )?(.+?) (?:chart|graph)"),
          re.compile(r"(?:删掉|删除|去掉|移除)(.+?)(?:的?图表|图)"), re.compile(r"(?:把|将)(.+?)(?:的?图表|图)(?:删掉|删除|去掉|移除)")]
DARK = re.compile(r"(?:(?:make it|use|switch to|change to) (?:a |the )?dark(?: (?:theme|mode))?|dark (?:theme|mode)|(?:改成|换成|用|使用)?深色(?:主题|模式)?)")
COLOUR = [re.compile(rf"(?:make|change|switch|set) (?:it|the (?:theme|colou?rs?|theme colou?r|main colou?r))(?: to)? ({_NAMES})"),
          re.compile(rf"use (?:an? )?({_NAMES}) (?:theme|colou?rs?)"),
          re.compile(rf"(?:把)?(?:主题|颜色|主色|主题色|配色)(?:改成|改为|换成|变成)({_NAMES_ZH})色?")]


def _find(patterns: list[re.Pattern], text: str) -> re.Match | None:
    return next((match for pattern in patterns if (match := pattern.fullmatch(text))), None)


def _pick(dashboard: DashboardSchema, words: str) -> ComponentSchema | None:
    """The one chart these words name, or None when it could be several."""
    charts = [item for item in dashboard.components if item.type in {"bar", "line", "pie", "area"}]
    words = words.strip()
    exact = [item for item in charts if item.title.lower() == words]
    if not exact:
        def named(item: ComponentSchema) -> bool:
            title = f"{item.title} {item.query.group_by or ''}".lower()
            if re.search(r"[\u4e00-\u9fff]", words):
                return words in title
            return set(re.findall(r"\w+", words)) <= set(re.findall(r"\w+", title))
        exact = [item for item in charts if words and named(item)]
    return exact[0] if len(exact) == 1 else None


def _type_fits(chart: ComponentSchema, wanted: str, data: DataAnalysisSpec) -> bool:
    if wanted == "pie":
        column = next((item for item in data.semantic_columns
                       if (item.table_id, item.name) == (chart.query.table_id, chart.query.group_by)), None)
        return bool(column and column.unique_count <= 8)
    if wanted in {"line", "area"}:
        return any((item.table_id, item.field) == (chart.query.table_id, chart.query.group_by) for item in data.time_capabilities)
    return True


def simple_edit(dashboard: DashboardSchema, instruction: str, data: DataAnalysisSpec) -> DashboardSchema | None:
    """Apply an edit whose meaning is certain. Anything else returns None and goes to the AI."""
    if len(instruction) > 160:
        return None
    text = " ".join(instruction.lower().split()).strip(" .!。！")
    text = re.sub(r"^(?:please|can you|请|帮我)\s*", "", text)
    result = dashboard.model_copy(deep=True)
    if DARK.fullmatch(text):
        result.theme = _theme("dark")
    elif match := _find(COLOUR, text):
        primary, accent = COLOURS[match[1]]
        result.theme.update(primary=primary, accent=accent)
    elif match := _find(REMOVE, text):
        chart = _pick(result, match[1])
        if not chart or sum(item.type != "kpi" for item in result.components) < 2:
            return None
        result.components.remove(chart)
    elif match := _find(CHART_TYPE, text):
        chart, wanted = _pick(result, match[1]), TYPES[match[2]]
        if not chart or not _type_fits(chart, wanted, data):
            return None
        chart.type = wanted
    else:
        return None
    result.revision += 1
    return normalize_layout(result)


def _words(text: str) -> set[str]:
    return {word.removesuffix("s") for word in re.findall(r"\w+", text.lower())}


def _true_title(title: str, query: QuerySchema, data: DataAnalysisSpec) -> str:
    """Keep the AI's title unless it names data the chart doesn't show."""
    shown = _words(f"{query.group_by} {query.metric}")
    other = [_words(item.name) - shown for item in data.semantic_columns
             if item.table_id == query.table_id and item.name not in {query.group_by, query.metric}]
    said = _words(title)
    if any(words and words <= said for words in other) or said & {"stacked", "per", "ratio", "rate"}:
        return f"{aggregate_name(query.metric, query.aggregation)} by {query.group_by}"
    return title[:120]


def _signature(item: ComponentSchema) -> tuple:
    return item.query.table_id, item.query.group_by, item.query.metric, item.query.aggregation


def apply_design_changes(
    dashboard: DashboardSchema, changes: DesignChanges, data: DataAnalysisSpec, required_kpis: set[str],
) -> DashboardSchema:
    """Apply each change the AI asked for that fits the data; skip the ones that don't."""
    fields = {(item.table_id, item.name) for item in data.semantic_columns}
    result = dashboard.model_copy(deep=True)
    result.title = (changes.title or result.title)[:120]
    result.description = (changes.description or result.description)[:500]
    result.theme.update({key: value for key, value in changes.theme.items()
                         if key in {"primary", "accent", "background", "surface", "text"} and re.fullmatch(r"#[0-9a-fA-F]{6}", value)})
    by_id = {item.id: item for item in result.components}
    for change in changes.change:
        item = by_id.get(change.id)
        if not item:
            continue
        if change.remove:
            if not (item.type == "kpi" and item.metric_id in required_kpis) and len(result.components) > 1 and item in result.components:
                result.components.remove(item)
            continue
        if item.type == "kpi":
            continue  # KPI names and values come from checked formulas
        before = _signature(item)
        item.subtitle = (change.subtitle or item.subtitle or "")[:200] or None
        if change.type and _type_fits(item, change.type, data):
            item.type = change.type
        if change.group_by and (item.query.table_id, change.group_by) in fields:
            item.query.group_by = change.group_by
        if change.metric and (item.query.table_id, change.metric) in fields:
            item.query.metric, item.metric_id, item.formula = change.metric, None, None
        if change.aggregation and change.aggregation != item.query.aggregation:
            item.query.aggregation, item.metric_id, item.formula = change.aggregation, None, None
        if change.limit:
            item.query.limit = change.limit
        if change.title or _signature(item) != before:
            item.title = _true_title(change.title or item.title, item.query, data)
    for index, chart in enumerate(changes.add[:4]):
        if not {(chart.table_id, chart.metric), (chart.table_id, chart.group_by)} <= fields:
            continue
        try:
            new = ComponentSchema(
                id=f"added-{result.revision}-{index}-{_slug(chart.group_by)}", type="bar", title=chart.title[:120],
                query=QuerySchema(table_id=chart.table_id, group_by=chart.group_by, metric=chart.metric,
                                  aggregation=chart.aggregation, limit=chart.limit or 8),
                layout=LayoutSchema(x=0, y=0, w=4, h=5))
        except ValidationError:
            continue
        if _signature(new) in {_signature(item) for item in result.components if item.type != "kpi"}:
            continue
        new.title = _true_title(new.title, new.query, data)
        new.type = chart.type if _type_fits(new, chart.type, data) else "bar"
        result.components.append(new)
    result.filters = [item for item in result.filters if item.field not in changes.remove_filters]
    for item in changes.add_filters[:6]:
        if (item.table_id, item.field) in fields and item.field not in {known.field for known in result.filters}:
            result.filters.append(FilterSchema(id=f"filter-{_slug(item.table_id)}-{_slug(item.field)}", field=item.field,
                                               table_id=item.table_id, label=item.field, type="select"))
    if changes.order:
        place = {name: index for index, name in enumerate(changes.order)}
        result.components.sort(key=lambda item: place.get(item.id, len(place)))
    return normalize_layout(result)
