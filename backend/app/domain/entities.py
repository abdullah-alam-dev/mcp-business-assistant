"""Entity registry: the complete whitelist of what the AI may read or propose to write.

Every identifier that reaches SQL (tables, columns, expressions) comes from this
module - never from user or model input. Values are always bound parameters.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from app.core.errors import ValidationFailed
from app.core.util import MoneyError, from_cents, to_cents

Kind = Literal["int", "text", "money", "date", "bool", "enum", "email", "float"]

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,189}\.[A-Za-z]{2,24}$")
EXPENSE_CATEGORIES = (
    "Rent", "Payroll", "Marketing", "Utilities", "Software", "Travel",
    "Logistics", "Office Supplies", "Professional Services", "Maintenance",
)


@dataclass(frozen=True)
class FieldSpec:
    name: str
    expr: str                       # trusted SQL expression for reads
    kind: Kind
    description: str = ""
    writable: bool = False
    column: str | None = None       # physical column for writes (defaults to name)
    required: bool = False          # required on create
    nullable: bool = True
    choices: tuple[str, ...] | None = None
    max_length: int | None = None
    min_value: float | None = None
    max_value: float | None = None
    searchable: bool = False        # participates in free-text `query`

    @property
    def write_column(self) -> str:
        return self.column or self.name

    def coerce(self, value: Any, *, for_write: bool = False) -> Any:
        """Validate & convert an external value into its storage representation."""
        if value is None:
            if for_write and not self.nullable:
                raise ValidationFailed(f"'{self.name}' cannot be null")
            return None
        try:
            if self.kind == "money":
                v = to_cents(value)
                if self.min_value is not None and v < self.min_value * 100:
                    raise ValidationFailed(f"'{self.name}' must be >= {self.min_value}")
                if self.max_value is not None and v > self.max_value * 100:
                    raise ValidationFailed(f"'{self.name}' must be <= {self.max_value}")
                return v
            if self.kind == "int":
                if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
                    raise ValueError
                v = int(value)
                if self.min_value is not None and v < self.min_value:
                    raise ValidationFailed(f"'{self.name}' must be >= {self.min_value:g}")
                if self.max_value is not None and v > self.max_value:
                    raise ValidationFailed(f"'{self.name}' must be <= {self.max_value:g}")
                return v
            if self.kind == "float":
                return float(value)
            if self.kind == "bool":
                if isinstance(value, bool):
                    return int(value)
                if value in (0, 1, "true", "false", "0", "1"):
                    return 1 if value in (1, "true", "1") else 0
                raise ValueError
            if self.kind == "date":
                return date.fromisoformat(str(value)).isoformat()
            s = str(value).strip()
            if self.max_length and len(s) > self.max_length:
                raise ValidationFailed(f"'{self.name}' exceeds {self.max_length} characters")
            if self.kind == "enum" and self.choices and s not in self.choices:
                raise ValidationFailed(f"'{self.name}' must be one of {list(self.choices)}")
            if self.kind == "email" and s and not EMAIL_RE.match(s):
                raise ValidationFailed(f"'{self.name}' is not a valid email address")
            if for_write and self.required and not s:
                raise ValidationFailed(f"'{self.name}' cannot be empty")
            return s
        except ValidationFailed:
            raise
        except (ValueError, TypeError, MoneyError) as exc:
            raise ValidationFailed(f"Invalid value for '{self.name}' ({self.kind}): {str(value)[:60]!r}") from exc

    def present(self, stored: Any) -> Any:
        if self.kind == "money":
            return from_cents(stored)
        if self.kind == "bool" and stored is not None:
            return bool(stored)
        return stored


@dataclass(frozen=True)
class EntitySpec:
    name: str
    description: str
    from_sql: str
    pk_expr: str
    fields: tuple[FieldSpec, ...]
    default_sort: str
    table: str | None = None          # physical table for mutations
    pk_column: str = "id"
    versioned: bool = False
    operations: frozenset[str] = frozenset()
    delete_dependents: tuple[tuple[str, str], ...] = ()   # (table, fk column) blocking delete
    _by_name: dict[str, FieldSpec] = field(default_factory=dict, compare=False, repr=False)

    def __post_init__(self) -> None:
        self._by_name.update({f.name: f for f in self.fields})

    def field(self, name: str) -> FieldSpec:
        f = self._by_name.get(name)
        if f is None:
            raise ValidationFailed(
                f"Unknown field '{str(name)[:40]}' for {self.name}. Valid fields: {sorted(self._by_name)}"
            )
        return f

    @property
    def writable_fields(self) -> list[FieldSpec]:
        return [f for f in self.fields if f.writable]


def F(name: str, expr: str, kind: Kind, description: str = "", **kw: Any) -> FieldSpec:
    return FieldSpec(name=name, expr=expr, kind=kind, description=description, **kw)


INVOICE_PAID = "(SELECT COALESCE(SUM(p.amount_cents),0) FROM payments p WHERE p.invoice_id = i.id)"

ENTITIES: dict[str, EntitySpec] = {}


def _register(spec: EntitySpec) -> None:
    ENTITIES[spec.name] = spec


_register(EntitySpec(
    name="customers",
    description="Customer accounts with aggregated lifetime revenue and outstanding receivables.",
    from_sql="customers c",
    pk_expr="c.id",
    table="customers", versioned=True,
    operations=frozenset({"create", "update", "delete"}),
    delete_dependents=(("orders", "customer_id"), ("invoices", "customer_id"), ("payments", "customer_id")),
    default_sort="name",
    fields=(
        F("id", "c.id", "int", "Customer ID"),
        F("name", "c.name", "text", "Company name", writable=True, required=True, nullable=False, max_length=200, searchable=True),
        F("email", "c.email", "email", "Billing email", writable=True, max_length=254, searchable=True),
        F("phone", "c.phone", "text", writable=True, max_length=40),
        F("segment", "c.segment", "enum", "Enterprise / Mid-Market / SMB", writable=True, nullable=False,
          choices=("Enterprise", "Mid-Market", "SMB")),
        F("city", "c.city", "text", writable=True, max_length=100, searchable=True),
        F("country", "c.country", "text", writable=True, max_length=100, searchable=True),
        F("credit_limit", "c.credit_limit_cents", "money", "Credit limit", writable=True,
          column="credit_limit_cents", nullable=False, min_value=0, max_value=10_000_000),
        F("notes", "c.notes", "text", "Free-text account notes (untrusted content)", writable=True, max_length=2000),
        F("lifetime_revenue", "(SELECT COALESCE(SUM(i.total_cents),0) FROM invoices i WHERE i.customer_id=c.id AND i.status!='void')",
          "money", "Sum of non-void invoices"),
        F("outstanding_balance",
          f"(SELECT COALESCE(SUM(i.total_cents - {INVOICE_PAID}),0) FROM invoices i WHERE i.customer_id=c.id AND i.status!='void')",
          "money", "Unpaid amount across all invoices"),
        F("created_at", "c.created_at", "date"),
        F("version", "c.version", "int", "Optimistic-lock version"),
    ),
))

_register(EntitySpec(
    name="suppliers",
    description="Suppliers that provide products.",
    from_sql="suppliers s",
    pk_expr="s.id",
    table="suppliers", versioned=True,
    operations=frozenset({"create", "update", "delete"}),
    delete_dependents=(("products", "supplier_id"),),
    default_sort="name",
    fields=(
        F("id", "s.id", "int"),
        F("name", "s.name", "text", writable=True, required=True, nullable=False, max_length=200, searchable=True),
        F("email", "s.email", "email", writable=True, max_length=254, searchable=True),
        F("phone", "s.phone", "text", writable=True, max_length=40),
        F("country", "s.country", "text", writable=True, max_length=100, searchable=True),
        F("rating", "s.rating", "int", "1-5 quality rating", writable=True, min_value=1, max_value=5),
        F("payment_terms_days", "s.payment_terms_days", "int", writable=True, nullable=False, min_value=0, max_value=365),
        F("notes", "s.notes", "text", "Free-text notes (untrusted content)", writable=True, max_length=2000),
        F("product_count", "(SELECT COUNT(*) FROM products p WHERE p.supplier_id=s.id)", "int"),
        F("version", "s.version", "int"),
    ),
))

_register(EntitySpec(
    name="products",
    description="Product catalog joined with current inventory and supplier.",
    from_sql="products p LEFT JOIN inventory inv ON inv.product_id = p.id LEFT JOIN suppliers s ON s.id = p.supplier_id",
    pk_expr="p.id",
    table="products", versioned=True,
    operations=frozenset({"create", "update", "delete"}),
    delete_dependents=(("order_items", "product_id"),),
    default_sort="name",
    fields=(
        F("id", "p.id", "int"),
        F("sku", "p.sku", "text", writable=True, required=True, nullable=False, max_length=40, searchable=True),
        F("name", "p.name", "text", writable=True, required=True, nullable=False, max_length=200, searchable=True),
        F("category", "p.category", "text", writable=True, required=True, nullable=False, max_length=60, searchable=True),
        F("supplier_id", "p.supplier_id", "int", writable=True, min_value=1),
        F("supplier_name", "s.name", "text"),
        F("unit_price", "p.unit_price_cents", "money", "Selling price", writable=True, required=True,
          column="unit_price_cents", nullable=False, min_value=0, max_value=1_000_000),
        F("unit_cost", "p.unit_cost_cents", "money", "Purchase cost", writable=True, required=True,
          column="unit_cost_cents", nullable=False, min_value=0, max_value=1_000_000),
        F("margin_pct", "CASE WHEN p.unit_price_cents>0 THEN ROUND((p.unit_price_cents-p.unit_cost_cents)*100.0/p.unit_price_cents,2) END",
          "float", "Gross margin %"),
        F("is_active", "p.is_active", "bool", writable=True, nullable=False),
        F("quantity_on_hand", "inv.quantity_on_hand", "int"),
        F("reorder_level", "inv.reorder_level", "int"),
        F("version", "p.version", "int"),
    ),
))

_register(EntitySpec(
    name="inventory",
    description="Stock levels per product. Only updates are allowed (no create/delete).",
    from_sql="inventory inv JOIN products p ON p.id = inv.product_id",
    pk_expr="inv.product_id",
    table="inventory", pk_column="product_id", versioned=True,
    operations=frozenset({"update"}),
    default_sort="product_id",
    fields=(
        F("product_id", "inv.product_id", "int"),
        F("sku", "p.sku", "text", searchable=True),
        F("product_name", "p.name", "text", searchable=True),
        F("category", "p.category", "text"),
        F("quantity_on_hand", "inv.quantity_on_hand", "int", writable=True, nullable=False, min_value=0, max_value=10_000_000),
        F("reorder_level", "inv.reorder_level", "int", writable=True, nullable=False, min_value=0, max_value=1_000_000),
        F("reorder_quantity", "inv.reorder_quantity", "int", writable=True, nullable=False, min_value=0, max_value=1_000_000),
        F("warehouse", "inv.warehouse", "text", writable=True, nullable=False, max_length=40),
        F("stock_value", "inv.quantity_on_hand * p.unit_cost_cents", "money", "Quantity x unit cost"),
        F("version", "inv.version", "int"),
    ),
))

_register(EntitySpec(
    name="orders",
    description="Sales orders.",
    from_sql="orders o JOIN customers c ON c.id = o.customer_id",
    pk_expr="o.id",
    default_sort="order_date",
    fields=(
        F("id", "o.id", "int"),
        F("order_number", "o.order_number", "text", searchable=True),
        F("customer_id", "o.customer_id", "int"),
        F("customer_name", "c.name", "text", searchable=True),
        F("order_date", "o.order_date", "date"),
        F("status", "o.status", "enum", choices=("pending", "fulfilled", "cancelled")),
        F("subtotal", "o.subtotal_cents", "money"),
        F("discount", "o.discount_cents", "money"),
        F("total", "o.total_cents", "money"),
    ),
))

_register(EntitySpec(
    name="invoices",
    description="Customer invoices with computed paid / outstanding amounts and days overdue (as of today).",
    from_sql="invoices i JOIN customers c ON c.id = i.customer_id",
    pk_expr="i.id",
    default_sort="issue_date",
    fields=(
        F("id", "i.id", "int"),
        F("invoice_number", "i.invoice_number", "text", searchable=True),
        F("customer_id", "i.customer_id", "int"),
        F("customer_name", "c.name", "text", searchable=True),
        F("order_id", "i.order_id", "int"),
        F("issue_date", "i.issue_date", "date"),
        F("due_date", "i.due_date", "date"),
        F("status", "i.status", "enum", choices=("open", "partially_paid", "paid", "void")),
        F("total", "i.total_cents", "money"),
        F("amount_paid", INVOICE_PAID, "money"),
        F("outstanding", f"(i.total_cents - {INVOICE_PAID})", "money"),
        F("days_overdue",
          "CASE WHEN i.status IN ('open','partially_paid') AND date(i.due_date) < date('now') "
          "THEN CAST(julianday(date('now')) - julianday(i.due_date) AS INTEGER) ELSE 0 END", "int"),
    ),
))

_register(EntitySpec(
    name="payments",
    description="Customer payments applied to invoices.",
    from_sql="payments pay JOIN invoices i ON i.id = pay.invoice_id JOIN customers c ON c.id = pay.customer_id",
    pk_expr="pay.id",
    default_sort="payment_date",
    fields=(
        F("id", "pay.id", "int"),
        F("invoice_id", "pay.invoice_id", "int"),
        F("invoice_number", "i.invoice_number", "text", searchable=True),
        F("customer_id", "pay.customer_id", "int"),
        F("customer_name", "c.name", "text", searchable=True),
        F("payment_date", "pay.payment_date", "date"),
        F("amount", "pay.amount_cents", "money"),
        F("method", "pay.method", "enum", choices=("bank_transfer", "card", "check", "cash")),
        F("reference", "pay.reference", "text", searchable=True),
    ),
))

_register(EntitySpec(
    name="expenses",
    description="Operating expenses (excludes cost of goods sold, which is derived from order items).",
    from_sql="expenses e LEFT JOIN suppliers s ON s.id = e.supplier_id",
    pk_expr="e.id",
    table="expenses", versioned=True,
    operations=frozenset({"create", "update", "delete"}),
    default_sort="expense_date",
    fields=(
        F("id", "e.id", "int"),
        F("expense_date", "e.expense_date", "date", writable=True, required=True, nullable=False),
        F("category", "e.category", "enum", writable=True, required=True, nullable=False, choices=EXPENSE_CATEGORIES),
        F("description", "e.description", "text", writable=True, required=True, nullable=False, max_length=500, searchable=True),
        F("amount", "e.amount_cents", "money", writable=True, required=True, column="amount_cents",
          nullable=False, min_value=0.01, max_value=10_000_000),
        F("vendor", "e.vendor", "text", writable=True, max_length=200, searchable=True),
        F("supplier_id", "e.supplier_id", "int", writable=True, min_value=1),
        F("supplier_name", "s.name", "text"),
        F("version", "e.version", "int"),
    ),
))


def get_entity(name: str) -> EntitySpec:
    spec = ENTITIES.get(name)
    if spec is None:
        raise ValidationFailed(f"Unknown entity '{str(name)[:40]}'. Valid entities: {sorted(ENTITIES)}")
    return spec


def describe_entities() -> list[dict[str, Any]]:
    out = []
    for spec in ENTITIES.values():
        out.append({
            "entity": spec.name,
            "description": spec.description,
            "allowed_change_operations": sorted(spec.operations),
            "fields": [
                {
                    "name": f.name, "type": f.kind,
                    **({"description": f.description} if f.description else {}),
                    **({"choices": list(f.choices)} if f.choices else {}),
                    **({"writable": True} if f.writable else {}),
                    **({"required_on_create": True} if f.required else {}),
                }
                for f in spec.fields
            ],
        })
    return out
