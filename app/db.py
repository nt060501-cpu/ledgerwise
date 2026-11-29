"""Cơ sở dữ liệu SQLite: lược đồ, kết nối, giao dịch.

Mọi bảng nghiệp vụ đều có tenant_id (mỗi doanh nghiệp là một tenant).
Số tiền lưu bằng INTEGER (đồng), không dùng số thực.
Nhật ký thao tác (audit_log) chỉ cho ghi thêm: trigger chặn sửa và xoá, mỗi dòng nối
băm với dòng trước để phát hiện can thiệp trực tiếp vào tệp dữ liệu.
"""
import contextlib
import os
import sqlite3

DEFAULT_DB = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "ketoan.db"
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS tenants(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL, tax_code TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS users(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  username TEXT NOT NULL UNIQUE COLLATE NOCASE,
  full_name TEXT NOT NULL,
  role TEXT NOT NULL CHECK(role IN ('owner','accountant','viewer')),
  pw_salt TEXT NOT NULL, pw_hash TEXT NOT NULL,
  pw_changed_at TEXT NOT NULL,
  must_change_pw INTEGER NOT NULL DEFAULT 0,
  totp_secret TEXT, totp_enabled INTEGER NOT NULL DEFAULT 0,
  totp_last_step INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions(
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  created_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL,
  last_seen INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS login_failures(
  key TEXT PRIMARY KEY,
  fails INTEGER NOT NULL, locked_until INTEGER NOT NULL, updated_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS settings(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  key TEXT NOT NULL, value TEXT NOT NULL,
  PRIMARY KEY(tenant_id, key)
);
CREATE TABLE IF NOT EXISTS accounts(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL, parent_code TEXT,
  normal_side TEXT NOT NULL CHECK(normal_side IN ('D','C')),
  postable INTEGER NOT NULL DEFAULT 1,
  tracks_partner INTEGER NOT NULL DEFAULT 0,
  active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS partners(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL,
  kind TEXT NOT NULL CHECK(kind IN ('customer','supplier','employee','other')),
  tax_code TEXT NOT NULL DEFAULT '', address TEXT NOT NULL DEFAULT '', phone TEXT NOT NULL DEFAULT '',
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS vouchers(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  vtype TEXT NOT NULL, no TEXT NOT NULL, date TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  partner_id INTEGER REFERENCES partners(id),
  total INTEGER NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('draft','posted')),
  meta TEXT NOT NULL,
  created_by INTEGER NOT NULL, created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL, posted_at TEXT,
  UNIQUE(tenant_id, no)
);
CREATE TABLE IF NOT EXISTS voucher_lines(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  voucher_id INTEGER NOT NULL REFERENCES vouchers(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  account_code TEXT NOT NULL,
  debit INTEGER NOT NULL DEFAULT 0,
  credit INTEGER NOT NULL DEFAULT 0,
  contra_account TEXT,
  partner_id INTEGER REFERENCES partners(id),
  description TEXT NOT NULL DEFAULT '',
  CHECK(debit >= 0 AND credit >= 0 AND (debit = 0 OR credit = 0)),
  FOREIGN KEY(tenant_id, account_code) REFERENCES accounts(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS items(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL, unit TEXT NOT NULL DEFAULT '',
  inv_account TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  UNIQUE(tenant_id, code),
  FOREIGN KEY(tenant_id, inv_account) REFERENCES accounts(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS fixed_assets(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL,
  cost INTEGER NOT NULL CHECK(cost > 0),
  salvage INTEGER NOT NULL DEFAULT 0 CHECK(salvage >= 0),
  life_months INTEGER NOT NULL CHECK(life_months BETWEEN 1 AND 1200),
  start_month TEXT NOT NULL,
  disposed_month TEXT,
  asset_account TEXT NOT NULL, accum_account TEXT NOT NULL, expense_account TEXT NOT NULL,
  UNIQUE(tenant_id, code),
  FOREIGN KEY(tenant_id, asset_account) REFERENCES accounts(tenant_id, code),
  FOREIGN KEY(tenant_id, accum_account) REFERENCES accounts(tenant_id, code),
  FOREIGN KEY(tenant_id, expense_account) REFERENCES accounts(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS stock_moves(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL,
  voucher_id INTEGER NOT NULL REFERENCES vouchers(id) ON DELETE CASCADE,
  seq INTEGER NOT NULL,
  item_id INTEGER NOT NULL REFERENCES items(id),
  direction TEXT NOT NULL CHECK(direction IN ('in','out')),
  qty_milli INTEGER NOT NULL CHECK(qty_milli > 0),
  amount INTEGER NOT NULL DEFAULT 0 CHECK(amount >= 0),
  date TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_moves_item ON stock_moves(tenant_id, item_id, date);
CREATE INDEX IF NOT EXISTS ix_moves_voucher ON stock_moves(voucher_id);
CREATE TABLE IF NOT EXISTS totp_recovery(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  code_hash TEXT NOT NULL, salt TEXT NOT NULL, used_at TEXT
);
CREATE INDEX IF NOT EXISTS ix_recovery_user ON totp_recovery(user_id);
CREATE TABLE IF NOT EXISTS password_resets(
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  expires_at INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS unlock_requests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  requested_by INTEGER NOT NULL, new_lock_date TEXT NOT NULL, old_lock_date TEXT NOT NULL, reason TEXT NOT NULL,
  status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','cancelled')),
  decided_by INTEGER, created_at TEXT NOT NULL, decided_at TEXT
);
CREATE TABLE IF NOT EXISTS branches(
  tenant_id INTEGER NOT NULL REFERENCES tenants(id),
  code TEXT NOT NULL, name TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1,
  PRIMARY KEY(tenant_id, code)
);
CREATE TABLE IF NOT EXISTS counters(
  tenant_id INTEGER NOT NULL, key TEXT NOT NULL, value INTEGER NOT NULL,
  PRIMARY KEY(tenant_id, key)
);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  tenant_id INTEGER NOT NULL, user_id INTEGER, username TEXT,
  action TEXT NOT NULL, entity TEXT NOT NULL, entity_id TEXT, detail TEXT NOT NULL DEFAULT '',
  at TEXT NOT NULL,
  seq INTEGER NOT NULL,
  prev_hash TEXT NOT NULL, hash TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log chi cho ghi them'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit_log chi cho ghi them'); END;
CREATE INDEX IF NOT EXISTS ix_lines_acct ON voucher_lines(tenant_id, account_code);
CREATE INDEX IF NOT EXISTS ix_lines_voucher ON voucher_lines(voucher_id);
CREATE INDEX IF NOT EXISTS ix_lines_partner ON voucher_lines(tenant_id, partner_id);
CREATE INDEX IF NOT EXISTS ix_vouchers_date ON vouchers(tenant_id, date);
CREATE INDEX IF NOT EXISTS ix_audit_tenant ON audit_log(tenant_id, id);
CREATE INDEX IF NOT EXISTS ix_sessions_user ON sessions(user_id);
"""


EXTRA_SCHEMA = []   # bảng của các mô-đun mở rộng (db.register_schema)
MIGRATIONS = [
    # (bảng, cột, định nghĩa) — thêm cột cho cơ sở dữ liệu tạo từ phiên bản trước
    ("voucher_lines", "fs_class", "TEXT NOT NULL DEFAULT ''"),
    ("voucher_lines", "fx_currency", "TEXT NOT NULL DEFAULT ''"),
    ("voucher_lines", "fx_amount", "INTEGER NOT NULL DEFAULT 0"),
    ("voucher_lines", "fx_rate", "INTEGER NOT NULL DEFAULT 0"),
    ("voucher_lines", "object_code", "TEXT NOT NULL DEFAULT ''"),
    ("sessions", "channel_id", "TEXT"),
    ("users", "email", "TEXT NOT NULL DEFAULT ''"),
    ("users", "owner_since", "TEXT NOT NULL DEFAULT ''"),   # thời điểm thành Quản trị; rỗng = quản trị có từ trước (đủ điều kiện phê duyệt)
    ("vouchers", "branch_code", "TEXT NOT NULL DEFAULT ''"),
]


def register_schema(sql):
    """Mô-đun mở rộng khai báo bảng riêng (CREATE TABLE IF NOT EXISTS ...). Gọi khi import mô-đun."""
    EXTRA_SCHEMA.append(sql)


def _migrate(conn):
    for table, col, ddl in MIGRATIONS:
        cols = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if col not in cols:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def connect(path):
    if path != ":memory:":
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    conn = sqlite3.connect(path, isolation_level=None, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA trusted_schema=OFF")
    return conn


def init(path):
    conn = connect(path)
    try:
        conn.executescript(SCHEMA)
        _migrate(conn)
        for sql in EXTRA_SCHEMA:
            conn.executescript(sql)
    finally:
        conn.close()
    if path != ":memory:":
        _restrict_file(path)


def _restrict_file(path):
    """Hạn chế quyền tệp dữ liệu (có hiệu lực trên Linux/macOS; trên Windows dùng ACL của thư mục)."""
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


@contextlib.contextmanager
def tx(conn):
    """Giao dịch ghi: khoá ghi ngay từ đầu để đánh số chứng từ và nối băm nhật ký không bị trùng."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
