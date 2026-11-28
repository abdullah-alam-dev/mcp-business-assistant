"""Safe, whitelisted query builder for search / retrieval / aggregation.

The model chooses *which* whitelisted field/operator/value to use; it can never
inject identifiers or SQL. All values are bound parameters.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.core.errors import NotFound, ValidationFailed
from app.domain.entities import EntitySpec, FieldSpec, get_entity

Operator = Literal["eq", "ne", "gt", "gte", "lt", "lte", "contains", "in", "between", "is_null", "not_null"]
MAX_LIMIT = 200


class Filter(BaseModel):
    field: str = Field(max_length=64, description="Field name from the entity schema")
    op: Operator = Field(default="eq", description="Comparison operator")
    value: Any = Field(default=None, description="Value (list for 'in', [low, high] for 'between')")


def _filter_sql(spec: EntitySpec, flt: Filter, params: list[Any]) -> str:
    f = spec.field(flt.field)
    expr = f.expr
    op = flt.op
    if op == "is_null":
        return f"{expr} IS NULL"
    if op == "not_null":
        return f"{expr} IS NOT NULL"
    if op == "contains":
        if f.kind not in ("text", "email", "enum"):
            raise ValidationFailed(f"'contains' only applies to text fields, not '{f.name}'")
        needle = str(flt.value or "")[:200].replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        params.append(f"%{needle}%")
        return f"{expr} LIKE ? ESCAPE '\\'"
    if op == "in":
        if not isinstance(flt.value, list) or not 1 <= len(flt.value) <= 100:
            raise ValidationFailed("'in' requires a list of 1-100 values")
        params.extend(_coerce_filter_value(f, v) for v in flt.value)
        return f"{expr} IN ({','.join('?' * len(flt.value))})"
    if op == "between":
        if not isinstance(flt.value, list) or len(flt.value) != 2:
            raise ValidationFailed("'between' requires [low, high]")
        params.extend(_coerce_filter_value(f, v) for v in flt.value)
        return f"{expr} BETWEEN ? AND ?"
    sql_op = {"eq": "=", "ne": "!=", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
    if flt.value is None:
        raise ValidationFailed(f"Operator '{op}' requires a value")
    params.append(_coerce_filter_value(f, flt.value))
    return f"{expr} {sql_op} ?"


def _coerce_filter_value(f: FieldSpec, value: Any) -> Any:
    if f.kind == "enum":
        # Enums are validated for filters too (prevents silent no-match typos).
        return f.coerce(value)
    if f.kind in ("text", "email"):
        return str(value)[:200]
    return f.coerce(value)


def _select_list(spec: EntitySpec, fields: list[str] | None) -> list[FieldSpec]:
    if not fields:
        return list(spec.fields)
    return [spec.field(name) for name in fields[:40]]


def _present_row(row: sqlite3.Row, fspecs: list[FieldSpec]) -> dict[str, Any]:
    return {f.name: f.present(row[f.name]) for f in fspecs}


def search(
    conn: sqlite3.Connection,
    entity: str,
    *,
    query: str | None = None,
    filters: list[Filter] | None = None,
    fields: list[str] | None = None,
    sort_by: str | None = None,
    sort_dir: Literal["asc", "desc"] = "asc",
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    spec = get_entity(entity)
    fspecs = _select_list(spec, fields)
    limit = max(1, min(int(limit), MAX_LIMIT))
    offset = max(0, int(offset))
    where, params = [], []
    for flt in filters or []:
        where.append(_filter_sql(spec, flt, params))
    if query:
        q = str(query)[:200]
        searchable = [f for f in spec.fields if f.searchable]
        if searchable:
            needle = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            where.append("(" + " OR ".join(f"{f.expr} LIKE ? ESCAPE '\\'" for f in searchable) + ")")
            params.extend([needle] * len(searchable))
    sort_field = spec.field(sort_by or spec.default_sort)
    direction = "DESC" if sort_dir == "desc" else "ASC"
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""
    select_sql = ", ".join(f"{f.expr} AS \"{f.name}\"" for f in fspecs)
    # Always include sort expression via its own expression (may not be in selection)
    sql = (f"SELECT {select_sql} FROM {spec.from_sql} {where_sql} "
           f"ORDER BY {sort_field.expr} {direction}, {spec.pk_expr} {direction} LIMIT ? OFFSET ?")
    rows = conn.execute(sql, [*params, limit, offset]).fetchall()
    total = conn.execute(f"SELECT COUNT(*) FROM {spec.from_sql} {where_sql}", params).fetchone()[0]
    return {
        "entity": entity,
        "total_matches": total,
        "returned": len(rows),
        "offset": offset,
        "records": [_present_row(r, fspecs) for r in rows],
    }


def get_record(conn: sqlite3.Connection, entity: str, record_id: int) -> dict[str, Any]:
    spec = get_entity(entity)
    fspecs = list(spec.fields)
    select_sql = ", ".join(f"{f.expr} AS \"{f.name}\"" for f in fspecs)
    row = conn.execute(f"SELECT {select_sql} FROM {spec.from_sql} WHERE {spec.pk_expr} = ?", (int(record_id),)).fetchone()
    if row is None:
        raise NotFound(f"{entity} record {record_id} not found")
    return _present_row(row, fspecs)


AggMetric = Literal["count", "sum", "avg", "min", "max"]
DateBucket = Literal["day", "week", "month", "quarter", "year"]


def aggregate(
    conn: sqlite3.Connection,
    entity: str,
    *,
    metric: AggMetric,
    field: str | None = None,
    group_by: str | None = None,
    date_bucket: DateBucket | None = None,
    filters: list[Filter] | None = None,
    sort: Literal["value_desc", "value_asc", "group_asc", "group_desc"] = "value_desc",
    limit: int = 50,
) -> dict[str, Any]:
    spec = get_entity(entity)
    limit = max(1, min(int(limit), MAX_LIMIT))
    if metric == "count":
        value_expr, value_field = "COUNT(*)", None
    else:
        if not field:
            raise ValidationFailed(f"metric '{metric}' requires a numeric 'field'")
        value_field = spec.field(field)
        if value_field.kind not in ("int", "money", "float"):
            raise ValidationFailed(f"Field '{field}' is not numeric")
        value_expr = f"{metric.upper()}({value_field.expr})"
    params: list[Any] = []
    where = [_filter_sql(spec, flt, params) for flt in (filters or [])]
    where_sql = f"WHERE {' AND '.join(where)}" if where else ""

    group_label = None
    if group_by:
        g = spec.field(group_by)
        group_label = g.name
        if date_bucket:
            if g.kind != "date":
                raise ValidationFailed("date_bucket requires a date group_by field")
            fmt = {"day": "%Y-%m-%d", "week": "%Y-W%W", "month": "%Y-%m", "year": "%Y"}.get(date_bucket)
            if date_bucket == "quarter":
                gexpr = f"strftime('%Y', {g.expr}) || '-Q' || ((CAST(strftime('%m', {g.expr}) AS INTEGER)+2)/3)"
            else:
                gexpr = f"strftime('{fmt}', {g.expr})"
            group_label = f"{g.name}_{date_bucket}"
        else:
            gexpr = g.expr
        order = {"value_desc": "value DESC", "value_asc": "value ASC",
                 "group_asc": "grp ASC", "group_desc": "grp DESC"}[sort]
        sql = (f"SELECT {gexpr} AS grp, {value_expr} AS value, COUNT(*) AS n FROM {spec.from_sql} "
               f"{where_sql} GROUP BY grp ORDER BY {order} LIMIT ?")
        rows = conn.execute(sql, [*params, limit]).fetchall()
        present = value_field.present if (value_field and value_field.kind == "money" and metric != "count") else (lambda v: v)
        groups = [{"group": r["grp"], "value": _round(present(r["value"])), "record_count": r["n"]} for r in rows]
        return {"entity": entity, "metric": metric, "field": field, "group_by": group_label, "groups": groups}
    row = conn.execute(f"SELECT {value_expr} AS value, COUNT(*) AS n FROM {spec.from_sql} {where_sql}", params).fetchone()
    val = row["value"]
    if value_field and value_field.kind == "money" and metric != "count" and val is not None:
        val = value_field.present(val)
    return {"entity": entity, "metric": metric, "field": field, "value": _round(val), "record_count": row["n"]}


def _round(v: Any) -> Any:
    return round(v, 2) if isinstance(v, float) else v
