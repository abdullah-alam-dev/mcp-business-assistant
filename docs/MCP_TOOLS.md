# MCP tool reference

_Generated from the live server via `tools/list` (22 tools)._

Every `tools/call` must carry a single-use identity assertion in `_meta["biz.assistant/identity"]` (HMAC with the identity key, 30 s TTL, bound to the tool name and a SHA-256 of the arguments). Proposal calls may carry `_meta["biz.assistant/idempotency_key"]`. Every tool returns `ToolResult[<Data>]` = `{tool, data, generated_at, data_notice}` where `data` has a strict, closed output schema (published as the tool's `outputSchema`).

| Tool | Kind | Permission | Output model | Description |
|---|---|---|---|---|
| `describe_business_schema` | read-only | `business:read` | `SchemaData` | List queryable business entities, their fields, types, enum values and which fields are writable. Call this when unsure which entity/field names to use. |
| `search_records` | read-only | `business:read` | `SearchData` | Search, filter and sort records of one entity. Supports free-text `query` over name-like fields and structured filters. Returns matching records and the total match count. |
| `get_record` | read-only | `business:read` | `RecordData` | Retrieve a single record by its ID with all fields. |
| `aggregate_records` | read-only | `business:read` | `AggregateData` | Compute count/sum/avg/min/max of a numeric field, optionally grouped by a field and (for date fields) bucketed by day/week/month/quarter/year. Use for rankings and breakdowns. |
| `get_financial_summary` | read-only | `finance:read` | `FinancialSummaryData` | Revenue, COGS, gross profit, operating expenses by category, net operating profit, margins and cash collected for a period. |
| `get_monthly_trend` | read-only | `finance:read` | `MonthlyTrendData` | Month-by-month revenue, COGS, expenses, profit, cash collected and month-over-month revenue change. The current month is flagged as partial. |
| `analyze_profit_change` | read-only | `finance:read` | `ProfitChangeData` | Explain why profit changed between a period and its comparison period using an exact variance decomposition (revenue, COGS, expense categories, product categories). Partial months are compared like-for-like with the same days of the prior month. Returns verified drivers and separately-labelled unverified hypotheses. |
| `get_overdue_invoices` | read-only | `finance:read` | `OverdueData` | Invoices past their due date with outstanding balances, days overdue and aging buckets, optionally as of a past date (historical receivables). |
| `get_customer_balances` | read-only | `finance:read` | `BalancesData` | Customers ranked by outstanding balance, with overdue amount, credit utilization and share of total accounts receivable, optionally as of a past date. |
| `get_low_stock_products` | read-only | `business:read` | `LowStockData` | Products at or below their reorder level, with sales velocity, days of cover, suggested order quantity and estimated restock cost. |
| `get_customer_history` | read-only | `business:read` | `CustomerHistoryData` | Full history of one customer: profile, lifetime value, average days to pay, top products, recent invoices and payments. |
| `get_supplier_history` | read-only | `business:read` | `SupplierHistoryData` | Supplier profile, products supplied with stock status, 12-month sales of those products and expenses paid to the supplier. |
| `detect_anomalies` | read-only | `finance:read` | `AnomalyData` | Detect unusual transactions using transparent methods (robust modified z-scores and explicit rules): expense outliers, duplicate payments that overpay an invoice, duplicate expenses, overpayments, unusual discounts, below-cost sales, order spikes. Each finding includes its evidence and method. |
| `generate_business_report` | read-only | `finance:read` | `ReportData` | Generate a structured report (financial_performance, receivables, inventory or executive_summary) with deterministic, figure-backed highlights. |
| `simulate_price_change` | read-only | `finance:read` | `PriceSimData` | What-if simulation (no data is changed): projected revenue and gross-profit impact of changing prices by a percentage for given products or a category, using recent unit sales and an optional price elasticity. |
| `simulate_restock` | read-only | `finance:read` | `RestockSimData` | What-if simulation (no data is changed): cost, supplier breakdown and inventory impact of restocking products (defaults to all low-stock products at their reorder quantity). |
| `propose_record_update` | proposal (unsealed approval request only) | `changes:propose` | `ProposalData` | PROPOSE (does not apply) an update to one record. Creates an approval request showing before/after values; a human must approve it in the Approval Center before anything changes. Writable entities: customers, suppliers, products, inventory, expenses. |
| `propose_record_creation` | proposal (unsealed approval request only) | `changes:propose` | `ProposalData` | PROPOSE (does not apply) creating a new record. A human must approve it before it is created. |
| `propose_record_deletion` | proposal (unsealed approval request only) | `changes:propose` | `ProposalData` | PROPOSE (does not apply) deleting a record. Blocked if other records reference it. Requires an administrator's approval. |
| `propose_price_adjustment` | proposal (unsealed approval request only) | `changes:propose` | `ProposalData` | PROPOSE (does not apply) a percentage price change for specific products or a whole category, as a single approval request with per-product before/after prices and projected impact. |
| `propose_workflow` | proposal (unsealed approval request only) | `changes:propose` | `ProposalData` | PROPOSE (does not apply) a multi-step business change that must succeed or fail as a whole, e.g. 'add product X from supplier Y with 50 units in stock and record the purchase expense'. Steps run in order in ONE transaction after a human approves the exact change set. A create step may set ref='p1'; later steps can use value '$p1' for supplier_id (when the ref is a supplier) or record_ref='p1' with entity 'inventory' to set the new product's stock. |
| `get_approval_status` | read-only | `business:read` | `ApprovalStatusData` | Check the status of an approval request created earlier (read-only). |

## Parameters

### `describe_business_schema`
_No parameters._

### `search_records`
- `entity` **(required)**: string.  one of customers, suppliers, products, inventory, orders, invoices, payments, expenses
- `query`: string | null. Free-text search default `null`
- `filters`: array | null.  default `null`
- `fields`: array | null. Subset of fields to return default `null`
- `sort_by`: string | null.  default `null`
- `sort_dir`: string.  one of asc, desc; default `"asc"`
- `limit`: integer.  minimum 1; maximum 200; default `25`
- `offset`: integer.  minimum 0; maximum 100000; default `0`

### `get_record`
- `entity` **(required)**: string.  one of customers, suppliers, products, inventory, orders, invoices, payments, expenses
- `record_id` **(required)**: integer.  minimum 1

### `aggregate_records`
- `entity` **(required)**: string.  one of customers, suppliers, products, inventory, orders, invoices, payments, expenses
- `metric` **(required)**: string.  one of count, sum, avg, min, max
- `field`: string | null. Numeric field (not needed for count) default `null`
- `group_by`: string | null.  default `null`
- `date_bucket`: string | null.  default `null`
- `filters`: array | null.  default `null`
- `sort`: string.  one of value_desc, value_asc, group_asc, group_desc; default `"value_desc"`
- `limit`: integer.  minimum 1; maximum 200; default `50`

### `get_financial_summary`
- `period`: string. Period preset; use 'custom' with start_date/end_date one of this_month, last_month, this_quarter, last_quarter, year_to_date, last_30_days, last_90_days, last_12_months, custom; default `"this_month"`
- `start_date`: string | null. YYYY-MM-DD default `null`
- `end_date`: string | null. YYYY-MM-DD default `null`

### `get_monthly_trend`
- `months`: integer.  minimum 1; maximum 36; default `6`
- `include_current_month`: boolean.  default `true`

### `analyze_profit_change`
- `period`: string. Period preset; use 'custom' with start_date/end_date one of this_month, last_month, this_quarter, last_quarter, year_to_date, last_30_days, last_90_days, last_12_months, custom; default `"this_month"`
- `start_date`: string | null. YYYY-MM-DD default `null`
- `end_date`: string | null. YYYY-MM-DD default `null`
- `compare_to`: string.  one of previous_period, same_period_last_year; default `"previous_period"`

### `get_overdue_invoices`
- `min_days_overdue`: integer.  minimum 0; maximum 3650; default `1`
- `customer_id`: integer | null.  default `null`
- `limit`: integer.  minimum 1; maximum 200; default `50`
- `as_of`: string | null. YYYY-MM-DD default `null`

### `get_customer_balances`
- `top_n`: integer.  minimum 1; maximum 100; default `10`
- `min_balance`: number.  minimum 0; default `0.01`
- `as_of`: string | null. YYYY-MM-DD default `null`

### `get_low_stock_products`
- `category`: string | null.  default `null`
- `coverage_days_target`: integer.  minimum 7; maximum 365; default `45`

### `get_customer_history`
- `customer_id` **(required)**: integer.  minimum 1
- `limit`: integer.  minimum 1; maximum 100; default `15`

### `get_supplier_history`
- `supplier_id` **(required)**: integer.  minimum 1

### `detect_anomalies`
- `lookback_days`: integer.  minimum 1; maximum 730; default `60`
- `sensitivity`: string.  one of low, medium, high; default `"medium"`
- `max_results`: integer.  minimum 1; maximum 200; default `30`

### `generate_business_report`
- `report_type`: string.  one of financial_performance, receivables, inventory, executive_summary; default `"financial_performance"`
- `period`: string. Period preset; use 'custom' with start_date/end_date one of this_month, last_month, this_quarter, last_quarter, year_to_date, last_30_days, last_90_days, last_12_months, custom; default `"last_month"`
- `start_date`: string | null. YYYY-MM-DD default `null`
- `end_date`: string | null. YYYY-MM-DD default `null`

### `simulate_price_change`
- `percent` **(required)**: number. e.g. 5 for +5% minimum -90; maximum 200
- `product_ids`: array | null.  default `null`
- `category`: string | null.  default `null`
- `price_elasticity`: number. 0 = demand unchanged; -1.5 = elastic minimum -5; maximum 0; default `0.0`
- `lookback_days`: integer.  minimum 7; maximum 365; default `90`

### `simulate_restock`
- `product_ids`: array | null.  default `null`
- `quantities`: array | null. Optional overrides: field=product id, value=quantity default `null`

### `propose_record_update`
- `entity` **(required)**: string.  one of customers, suppliers, products, inventory, expenses
- `record_id` **(required)**: integer.  minimum 1
- `changes` **(required)**: array.
- `reason` **(required)**: string. Business justification shown to the approver maxLength 1000

### `propose_record_creation`
- `entity` **(required)**: string.  one of customers, suppliers, products, expenses
- `values` **(required)**: array.
- `reason` **(required)**: string. Business justification shown to the approver maxLength 1000

### `propose_record_deletion`
- `entity` **(required)**: string.  one of customers, suppliers, products, expenses
- `record_id` **(required)**: integer.  minimum 1
- `reason` **(required)**: string. Business justification shown to the approver maxLength 1000

### `propose_price_adjustment`
- `percent` **(required)**: number. e.g. 5 for +5% minimum -50; maximum 100
- `reason` **(required)**: string. Business justification shown to the approver maxLength 1000
- `product_ids`: array | null.  default `null`
- `category`: string | null.  default `null`

### `propose_workflow`
- `title` **(required)**: string.  maxLength 120
- `steps` **(required)**: array.
- `reason` **(required)**: string. Business justification shown to the approver maxLength 1000

### `get_approval_status`
- `approval_id` **(required)**: string.  maxLength 64

## Resources and prompts

- `business://schema`: entities, fields and writable fields
- `business://definitions`: accounting definitions
- prompt `monthly_business_review(focus)`
