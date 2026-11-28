-- 0001: Core business schema.
-- Money is stored as INTEGER cents to avoid floating point drift.
-- Every mutable business table carries a `version` column used for
-- optimistic concurrency control by the approval executor.

CREATE TABLE users (
    id              INTEGER PRIMARY KEY,
    username        TEXT NOT NULL UNIQUE COLLATE NOCASE,
    full_name       TEXT NOT NULL,
    role            TEXT NOT NULL CHECK (role IN ('admin', 'manager', 'viewer')),
    password_hash   TEXT NOT NULL,
    is_active       INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at      TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE sessions (
    id              INTEGER PRIMARY KEY,
    user_id         INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash      TEXT NOT NULL UNIQUE,
    created_at      TEXT NOT NULL,
    expires_at      TEXT NOT NULL,
    revoked_at      TEXT
);

CREATE TABLE customers (
    id                  INTEGER PRIMARY KEY,
    name                TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    email               TEXT CHECK (email IS NULL OR length(email) <= 254),
    phone               TEXT,
    segment             TEXT NOT NULL DEFAULT 'SMB' CHECK (segment IN ('Enterprise', 'Mid-Market', 'SMB')),
    city                TEXT,
    country             TEXT,
    credit_limit_cents  INTEGER NOT NULL DEFAULT 0 CHECK (credit_limit_cents >= 0),
    notes               TEXT,
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE suppliers (
    id              INTEGER PRIMARY KEY,
    name            TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    email           TEXT,
    phone           TEXT,
    country         TEXT,
    rating          INTEGER CHECK (rating IS NULL OR rating BETWEEN 1 AND 5),
    payment_terms_days INTEGER NOT NULL DEFAULT 30 CHECK (payment_terms_days BETWEEN 0 AND 365),
    notes           TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE products (
    id                  INTEGER PRIMARY KEY,
    sku                 TEXT NOT NULL UNIQUE,
    name                TEXT NOT NULL CHECK (length(name) BETWEEN 1 AND 200),
    category            TEXT NOT NULL,
    supplier_id         INTEGER REFERENCES suppliers(id) ON DELETE RESTRICT,
    unit_price_cents    INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    unit_cost_cents     INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
    is_active           INTEGER NOT NULL DEFAULT 1 CHECK (is_active IN (0, 1)),
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE inventory (
    product_id          INTEGER PRIMARY KEY REFERENCES products(id) ON DELETE CASCADE,
    quantity_on_hand    INTEGER NOT NULL CHECK (quantity_on_hand >= 0),
    reorder_level       INTEGER NOT NULL CHECK (reorder_level >= 0),
    reorder_quantity    INTEGER NOT NULL CHECK (reorder_quantity >= 0),
    warehouse           TEXT NOT NULL DEFAULT 'MAIN',
    updated_at          TEXT NOT NULL,
    version             INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE orders (
    id              INTEGER PRIMARY KEY,
    order_number    TEXT NOT NULL UNIQUE,
    customer_id     INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    order_date      TEXT NOT NULL,
    status          TEXT NOT NULL CHECK (status IN ('pending', 'fulfilled', 'cancelled')),
    subtotal_cents  INTEGER NOT NULL CHECK (subtotal_cents >= 0),
    discount_cents  INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    total_cents     INTEGER NOT NULL CHECK (total_cents >= 0),
    created_at      TEXT NOT NULL
);

CREATE TABLE order_items (
    id                  INTEGER PRIMARY KEY,
    order_id            INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
    product_id          INTEGER NOT NULL REFERENCES products(id) ON DELETE RESTRICT,
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    unit_price_cents    INTEGER NOT NULL CHECK (unit_price_cents >= 0),
    unit_cost_cents     INTEGER NOT NULL CHECK (unit_cost_cents >= 0),
    line_total_cents    INTEGER NOT NULL CHECK (line_total_cents >= 0)
);

CREATE TABLE invoices (
    id              INTEGER PRIMARY KEY,
    invoice_number  TEXT NOT NULL UNIQUE,
    order_id        INTEGER REFERENCES orders(id) ON DELETE RESTRICT,
    customer_id     INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    issue_date      TEXT NOT NULL,
    due_date        TEXT NOT NULL,
    total_cents     INTEGER NOT NULL CHECK (total_cents >= 0),
    status          TEXT NOT NULL CHECK (status IN ('open', 'partially_paid', 'paid', 'void')),
    version         INTEGER NOT NULL DEFAULT 1,
    CHECK (due_date >= issue_date)
);

CREATE TABLE payments (
    id              INTEGER PRIMARY KEY,
    invoice_id      INTEGER NOT NULL REFERENCES invoices(id) ON DELETE RESTRICT,
    customer_id     INTEGER NOT NULL REFERENCES customers(id) ON DELETE RESTRICT,
    payment_date    TEXT NOT NULL,
    amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
    method          TEXT NOT NULL CHECK (method IN ('bank_transfer', 'card', 'check', 'cash')),
    reference       TEXT
);

CREATE TABLE expenses (
    id              INTEGER PRIMARY KEY,
    expense_date    TEXT NOT NULL,
    category        TEXT NOT NULL CHECK (category IN (
                        'Rent', 'Payroll', 'Marketing', 'Utilities', 'Software',
                        'Travel', 'Logistics', 'Office Supplies', 'Professional Services', 'Maintenance')),
    description     TEXT NOT NULL CHECK (length(description) BETWEEN 1 AND 500),
    amount_cents    INTEGER NOT NULL CHECK (amount_cents > 0),
    vendor          TEXT,
    supplier_id     INTEGER REFERENCES suppliers(id) ON DELETE SET NULL,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    version         INTEGER NOT NULL DEFAULT 1
);
