PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS inventory (
    item_id INTEGER PRIMARY KEY AUTOINCREMENT,
    sku TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    unit TEXT NOT NULL DEFAULT 'piece',
    price REAL NOT NULL CHECK (price >= 0),
    gst_rate REAL NOT NULL DEFAULT 5.0 CHECK (gst_rate >= 0),
    stock_qty INTEGER NOT NULL DEFAULT 0 CHECK (stock_qty >= 0),
    reorder_threshold INTEGER NOT NULL DEFAULT 5 CHECK (reorder_threshold >= 0),
    reorder_qty INTEGER NOT NULL DEFAULT 20 CHECK (reorder_qty >= 1),
    supplier_name TEXT NOT NULL DEFAULT 'Sharma Wholesale Distributors',
    supplier_contact TEXT NOT NULL DEFAULT '+91-98000-11223',
    is_active INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS item_aliases (
    alias_id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES inventory(item_id) ON DELETE CASCADE,
    alias TEXT NOT NULL,
    UNIQUE(item_id, alias)
);

CREATE INDEX IF NOT EXISTS idx_item_aliases_alias ON item_aliases(alias);

CREATE TABLE IF NOT EXISTS item_substitutes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES inventory(item_id) ON DELETE CASCADE,
    substitute_item_id INTEGER NOT NULL REFERENCES inventory(item_id) ON DELETE CASCADE,
    priority INTEGER NOT NULL DEFAULT 1,
    reason TEXT NOT NULL DEFAULT 'Similar product',
    UNIQUE(item_id, substitute_item_id),
    CHECK(item_id != substitute_item_id)
);

CREATE TABLE IF NOT EXISTS customers (
    telegram_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    address TEXT NOT NULL DEFAULT '',
    profile_completed INTEGER NOT NULL DEFAULT 0,
    preferred_language TEXT NOT NULL DEFAULT 'english',
    loyalty_discount_pct REAL NOT NULL DEFAULT 0.0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    telegram_id TEXT NOT NULL REFERENCES customers(telegram_id),
    status TEXT NOT NULL DEFAULT 'confirmed',
    subtotal REAL NOT NULL DEFAULT 0.0,
    discount_amount REAL NOT NULL DEFAULT 0.0,
    tax_amount REAL NOT NULL DEFAULT 0.0,
    total_amount REAL NOT NULL DEFAULT 0.0,
    stock_deducted INTEGER NOT NULL DEFAULT 0,
    stock_restored INTEGER NOT NULL DEFAULT 0,
    customer_name_snapshot TEXT NOT NULL DEFAULT '',
    customer_phone_snapshot TEXT NOT NULL DEFAULT '',
    delivery_address TEXT NOT NULL DEFAULT '',
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS order_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id TEXT NOT NULL REFERENCES orders(order_id) ON DELETE CASCADE,
    item_id INTEGER REFERENCES inventory(item_id) ON DELETE SET NULL,
    item_name_snapshot TEXT NOT NULL,
    qty INTEGER NOT NULL CHECK (qty > 0),
    unit_price REAL NOT NULL,
    gst_rate REAL NOT NULL,
    gst_amount REAL NOT NULL,
    line_total REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS reorder_alerts (
    alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES inventory(item_id) ON DELETE CASCADE,
    stock_at_alert INTEGER NOT NULL,
    threshold INTEGER NOT NULL,
    suggested_reorder_qty INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'sent',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS notifications_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT NOT NULL,
    order_id TEXT,
    channel TEXT NOT NULL,
    status TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tool_audit_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT,
    model_used TEXT,
    tool_name TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    is_error INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS store_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_conv_messages_tid ON conversation_messages(telegram_id, id);

CREATE TABLE IF NOT EXISTS stock_movements (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id INTEGER NOT NULL REFERENCES inventory(item_id) ON DELETE CASCADE,
    item_name TEXT NOT NULL,
    delta INTEGER NOT NULL,
    previous_qty INTEGER NOT NULL,
    new_qty INTEGER NOT NULL,
    actor TEXT NOT NULL DEFAULT 'system',
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_stock_movements_item ON stock_movements(item_id, id DESC);

CREATE TABLE IF NOT EXISTS admin_sessions (
    telegram_id TEXT PRIMARY KEY,
    unlocked_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS khata_accounts (
    account_id INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_name TEXT NOT NULL,
    customer_name_lower TEXT NOT NULL UNIQUE,
    phone TEXT NOT NULL DEFAULT '',
    balance_due REAL NOT NULL DEFAULT 0.0 CHECK (balance_due >= 0),
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS khata_transactions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account_id INTEGER NOT NULL REFERENCES khata_accounts(account_id) ON DELETE CASCADE,
    tx_type TEXT NOT NULL CHECK (tx_type IN ('credit', 'payment')),
    total_amount REAL NOT NULL DEFAULT 0.0,
    paid_amount REAL NOT NULL DEFAULT 0.0,
    due_delta REAL NOT NULL,
    balance_after REAL NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    raw_input TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_khata_tx_account ON khata_transactions(account_id, id DESC);
