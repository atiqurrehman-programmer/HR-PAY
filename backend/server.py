import json, os, sqlite3, secrets, hmac, hashlib, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from datetime import datetime, date
from urllib.parse import urlparse, parse_qs, unquote
import re, base64, hashlib, math
import subprocess, sys, threading, time
from datetime import timedelta, timezone
from zoneinfo import ZoneInfo
from contextlib import contextmanager

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("HR_DATA_DIR", str(ROOT / "data")))
DB = DATA_DIR / "hrpayroll.sqlite3"
ENV = ROOT / "backend" / ".env"

def load_env():
    result = {}
    if ENV.exists():
        for line in ENV.read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                result[k.strip()] = v.strip()
    return result

CONFIG = load_env()
for _key in ("HR_ADMIN_TOKEN", "ZAPIER_WEBHOOK_SECRET", "ZAPIER_CATCH_HOOK_URL", "CORS_ORIGINS", "HR_TIMEZONE", "HR_DATA_DIR"):
    if os.environ.get(_key): CONFIG[_key] = os.environ[_key]

@contextmanager
def connect():
    db = sqlite3.connect(DB, timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA busy_timeout=10000")
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()

def initialize():
    DB.parent.mkdir(parents=True, exist_ok=True)
    with connect() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS employees (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            department TEXT,
            designation TEXT,
            salary REAL NOT NULL DEFAULT 0,
            status TEXT NOT NULL DEFAULT 'Active',
            data_json TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT NOT NULL,
            work_date TEXT NOT NULL,
            check_in TEXT,
            check_out TEXT,
            status TEXT,
            data_json TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            UNIQUE(employee_id, work_date),
            FOREIGN KEY(employee_id) REFERENCES employees(id)
        );

        CREATE TABLE IF NOT EXISTS leaves (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'Pending',
            data_json TEXT NOT NULL,
            FOREIGN KEY(employee_id) REFERENCES employees(id)
        );

        CREATE TABLE IF NOT EXISTS payroll (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT NOT NULL,
            payroll_month TEXT NOT NULL,
            data_json TEXT NOT NULL,
            UNIQUE(employee_id, payroll_month)
        );

        CREATE TABLE IF NOT EXISTS integration_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            event_type TEXT NOT NULL,
            payload TEXT NOT NULL,
            result TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS audit_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            action TEXT NOT NULL,
            details TEXT,
            created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            employee_id TEXT NOT NULL,
            message TEXT NOT NULL,
            created_at TEXT NOT NULL,
            read_at TEXT,
            created_by TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS notification_reads (
            notification_id INTEGER NOT NULL,
            username TEXT NOT NULL,
            read_at TEXT NOT NULL,
            PRIMARY KEY(notification_id,username),
            FOREIGN KEY(notification_id) REFERENCES notifications(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS system_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS auth_users (
            username TEXT PRIMARY KEY,
            employee_id TEXT,
            role TEXT NOT NULL CHECK(role IN ('Admin','HR','Employee')),
            salt TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            last_login TEXT
        );
        CREATE TABLE IF NOT EXISTS auth_sessions (
            token_hash TEXT PRIMARY KEY,
            username TEXT NOT NULL,
            expires_at TEXT NOT NULL,
            created_at TEXT NOT NULL,
            FOREIGN KEY(username) REFERENCES auth_users(username) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_attendance_work_date ON attendance(work_date);
        CREATE INDEX IF NOT EXISTS idx_leaves_employee_dates ON leaves(employee_id,start_date,end_date);
        CREATE INDEX IF NOT EXISTS idx_payroll_month ON payroll(payroll_month);
        CREATE INDEX IF NOT EXISTS idx_auth_sessions_username ON auth_sessions(username);
        CREATE INDEX IF NOT EXISTS idx_notifications_employee_created ON notifications(employee_id,created_at);
        CREATE INDEX IF NOT EXISTS idx_notification_reads_username ON notification_reads(username,notification_id);
        """)
        db.execute("PRAGMA journal_mode=WAL")

def business_datetime():
    try:
        return datetime.now(ZoneInfo(CONFIG.get("HR_TIMEZONE", "Asia/Karachi")))
    except Exception:
        return datetime.now().astimezone()

def now():
    return business_datetime().isoformat()

def save_event(db, source, event_type, payload, result):
    db.execute(
        "INSERT INTO integration_events(source,event_type,payload,result,created_at) VALUES(?,?,?,?,?)",
        (source, event_type, json.dumps(payload), result, now())
    )

def audit(db, action, details=""):
    db.execute(
        "INSERT INTO audit_logs(action,details,created_at) VALUES(?,?,?)",
        (action, details, now())
    )

def notify_employee(db, employee_id, message, created_by="system"):
    if employee_id and message:
        db.execute(
            "INSERT INTO notifications(employee_id,message,created_at,created_by) VALUES(?,?,?,?)",
            (employee_id, str(message)[:500], now(), str(created_by)[:80])
        )


def calculate_payroll(snapshot, payroll_month):
    datetime.strptime(payroll_month, "%Y-%m")
    start = date.fromisoformat(payroll_month + "-01")
    if start.month == 12:
        next_month = date(start.year + 1, 1, 1)
    else:
        next_month = date(start.year, start.month + 1, 1)
    end = date.fromordinal(next_month.toordinal() - 1)
    today_date = business_datetime().date()
    cutoff = min(end, today_date) if payroll_month == today_date.strftime("%Y-%m") else end
    future = payroll_month > today_date.strftime("%Y-%m")
    settings = snapshot.get("settings", {})
    working_days = set(snapshot.get("workingDays", [1,2,3,4,5,6]))
    working_days_per_month = max(1, int(settings.get("workingDays", 26) or 26))
    attendance_map = {(a.get("id"), a.get("date")): a for a in snapshot.get("attendance", []) if isinstance(a, dict)}
    leaves = snapshot.get("leaves", [])
    adjustments = snapshot.get("adjustments", {})
    shifts = {s.get("id"): s for s in snapshot.get("shifts", []) if isinstance(s, dict)}
    output = []
    for emp in snapshot.get("employees", []):
        if not isinstance(emp, dict) or emp.get("status", "Active") != "Active":
            continue
        employee_id = emp.get("id")
        shift = shifts.get(emp.get("shift"), {})
        shift_start = shift.get("start", "09:00")
        grace = int(shift.get("grace", settings.get("grace", 15)) or 0)
        very_late = settings.get("very", "09:31")
        critical = settings.get("critical", "10:01")
        try:
            start_minutes = int(shift_start[:2]) * 60 + int(shift_start[3:5])
            very_minutes = int(very_late[:2]) * 60 + int(very_late[3:5])
            critical_minutes = int(critical[:2]) * 60 + int(critical[3:5])
        except Exception:
            start_minutes, very_minutes, critical_minutes = 540, 571, 601
        absent = late = scheduled = present = paid_leave_days = 0
        cursor = start
        if not future:
            while cursor <= cutoff:
                ds = cursor.isoformat()
                if (cursor.weekday() + 1) % 7 in working_days and (not emp.get("joining") or ds >= emp.get("joining")):
                    scheduled += 1
                    record = attendance_map.get((employee_id, ds))
                    if record and record.get("in"):
                        present += 1
                        raw_time = record.get("in")
                        try:
                            hh, mm = [int(x) for x in raw_time.split(":")[:2]]
                            arrival = hh * 60 + mm
                            if arrival > start_minutes + grace:
                                late += 1
                        except Exception:
                            pass
                    else:
                        paid_leave = any(l.get("id") == employee_id and l.get("status") == "Approved" and l.get("type") != "Unpaid" and l.get("start", "9999") <= ds <= l.get("end", "0000") for l in leaves)
                        if paid_leave:
                            paid_leave_days += 1
                        else:
                            absent += 1
                cursor = date.fromordinal(cursor.toordinal() + 1)
        adj = adjustments.get(employee_id + "_" + payroll_month, {})
        base = max(0.0, float(emp.get("salary", 0) or 0))
        late_deduction_days = (late // 3) * 0.5
        deduction_days = absent + late_deduction_days
        absence_deduction = min(base, base / working_days_per_month * deduction_days)
        advance = float(adj.get("advance", 0) or 0)
        other = float(adj.get("other", 0) or 0)
        tax = float(adj.get("tax", 0) or 0)
        deduction = min(base, absence_deduction + advance + other + tax)
        bonus = float(adj.get("bonus", 0) or 0)
        overtime = float(adj.get("overtime", 0) or 0) * float(adj.get("rate", 0) or 0)
        output.append({"employee_id": employee_id, "employee_name": emp.get("name", ""), "month": payroll_month, "basic_salary": round(base, 2), "scheduled_days": scheduled, "present_days": present, "paid_leave_days": paid_leave_days, "absent_days": absent, "late_count": late, "late_deduction_days": late_deduction_days, "deduction": round(deduction, 2), "advance_deduction": round(advance, 2), "other_deductions": round(other, 2), "tax_deduction": round(tax, 2), "bonus": round(bonus, 2), "overtime": round(overtime, 2), "net_salary": round(max(0, base + bonus + overtime - deduction), 2)})
    return {"month": payroll_month, "employees": output, "total_net_payroll": round(sum(x["net_salary"] for x in output), 2), "total_deductions": round(sum(x["deduction"] for x in output), 2)}

class Handler(BaseHTTPRequestHandler):
    server_version = "HRPAY/3.0"

    def allowed_origins(self):
        configured = [x.strip() for x in CONFIG.get("CORS_ORIGINS", "").split(",") if x.strip()]
        return {"http://localhost:8158", "http://127.0.0.1:8158", "http://localhost:8160", "http://127.0.0.1:8160", *configured}

    def send_json(self, status, payload):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        origin = self.headers.get("Origin", "")
        allowed = self.allowed_origins()
        if origin in allowed:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.end_headers()
        self.wfile.write(raw)

    def read_json(self):
        size = int(self.headers.get("Content-Length", "0"))
        if size > 1_000_000:
            raise ValueError("Request too large")
        return json.loads(self.rfile.read(size) or b"{}")

    def bearer(self):
        return self.headers.get("Authorization", "").removeprefix("Bearer ").strip()

    def principal(self):
        if os.environ.get("HRPAY_PREVIEW_NO_LOGIN") == "1":
            return {
                "username": "local-preview",
                "role": "Admin",
                "employee_id": None
            }

        supplied = self.bearer()
        if not supplied:
            return None
        digest = hashlib.sha256(supplied.encode()).hexdigest()
        with connect() as db:
            row = db.execute("""SELECT u.username,u.role,u.employee_id,u.is_active,s.expires_at
                FROM auth_sessions s JOIN auth_users u ON u.username=s.username
                WHERE s.token_hash=?""", (digest,)).fetchone()
            expired = True
            if row:
                try:
                    expiry = datetime.fromisoformat(row["expires_at"])
                    if expiry.tzinfo is None:
                        expiry = expiry.replace(tzinfo=timezone.utc)
                    expired = expiry <= datetime.now(timezone.utc)
                except (ValueError, TypeError):
                    expired = True
            if not row or not row["is_active"] or expired:
                if row:
                    db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (digest,))
                return None
            return {"username": row["username"], "role": row["role"], "employee_id": row["employee_id"]}

    def authorized(self):
        return self.principal() is not None

    def require_roles(self, *roles):
        user = self.principal()
        if not user:
            self.send_json(401, {"error": "Authentication required"})
            return None
        if user["role"] not in roles:
            self.send_json(403, {"error": "Insufficient permissions"})
            return None
        return user

    @staticmethod
    def password_hash(password, salt):
        raw = hashlib.pbkdf2_hmac("sha256", password.encode(), salt.encode(), 310000)
        return base64.b64encode(raw).decode()

    def do_OPTIONS(self):
        origin = self.headers.get("Origin", "")
        allowed = self.allowed_origins()
        self.send_response(204)
        if origin in allowed:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
            self.send_header("Access-Control-Allow-Credentials", "true")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Webhook-Secret, X-Bootstrap-Token")
        self.send_header("Access-Control-Max-Age", "600")
        self.end_headers()

    def do_GET(self):
        path = urlparse(self.path).path

        if path == "/api/health":
            return self.send_json(200, {
                "status": "ok",
                "service": "HRPAY Backend",
                "database": DB.exists(),
                "zapier_secret_configured": bool(CONFIG.get("ZAPIER_WEBHOOK_SECRET")),
                "zapier_catch_hook_configured": bool(CONFIG.get("ZAPIER_CATCH_HOOK_URL")),
                "timestamp": now()
            })

        if path == "/api/v1/auth/me":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            return self.send_json(200, {"user": user})

        if path.startswith("/api/") and not self.authorized():
            return self.send_json(401, {"error": "Authentication required"})

        if path == "/api/v1/snapshot":
            user = self.require_roles("Admin", "HR")
            if not user: return
            with connect() as db:
                row = db.execute(
                    "SELECT value FROM system_settings WHERE key='frontend_snapshot'"
                ).fetchone()
                if not row:
                    return self.send_json(200, {"snapshot": None})
                try:
                    return self.send_json(200, {"snapshot": json.loads(row["value"])})
                except json.JSONDecodeError:
                    return self.send_json(500, {"error": "Stored snapshot is invalid"})

        if path == "/api/v1/employees":
            user = self.require_roles("Admin", "HR")
            if not user: return
            with connect() as db:
                rows = db.execute("SELECT data_json FROM employees ORDER BY id").fetchall()
                return self.send_json(200, [json.loads(r["data_json"]) for r in rows])

        match = re.fullmatch(r"/api/v1/employees/([A-Za-z0-9_-]+)", path)
        if match:
            employee_id = match.group(1)
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            if user["role"] == "Employee" and user.get("employee_id") != employee_id:
                return self.send_json(403, {"error": "Employees can only access their own profile"})
            with connect() as db:
                row = db.execute("SELECT data_json FROM employees WHERE id=?", (employee_id,)).fetchone()
                if not row:
                    return self.send_json(404, {"error": "Employee not found"})
                employee_data = json.loads(row["data_json"])
                attendance_rows = db.execute("SELECT data_json FROM attendance WHERE employee_id=? ORDER BY work_date DESC", (employee_id,)).fetchall()
                leave_rows = db.execute("SELECT data_json FROM leaves WHERE employee_id=? ORDER BY start_date DESC", (employee_id,)).fetchall()
                payroll_rows = db.execute("SELECT data_json FROM payroll WHERE employee_id=? ORDER BY payroll_month DESC", (employee_id,)).fetchall()
                return self.send_json(200, {"employee": employee_data, "attendance": [json.loads(r["data_json"]) for r in attendance_rows], "leaves": [json.loads(r["data_json"]) for r in leave_rows], "payroll": [json.loads(r["data_json"]) for r in payroll_rows]})

        if path == "/api/v1/attendance":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            employee_id = parse_qs(urlparse(self.path).query).get("employee_id", [None])[0]
            if user["role"] == "Employee": employee_id = user.get("employee_id")
            with connect() as db:
                if employee_id:
                    rows = db.execute("SELECT data_json FROM attendance WHERE employee_id=? ORDER BY work_date DESC", (employee_id,)).fetchall()
                else:
                    rows = db.execute("SELECT data_json FROM attendance ORDER BY work_date DESC").fetchall()
                return self.send_json(200, [json.loads(r["data_json"]) for r in rows])

        if path == "/api/v1/leaves":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            employee_id = parse_qs(urlparse(self.path).query).get("employee_id", [None])[0]
            if user["role"] == "Employee": employee_id = user.get("employee_id")
            with connect() as db:
                if employee_id:
                    rows = db.execute("SELECT id,data_json FROM leaves WHERE employee_id=? ORDER BY start_date DESC", (employee_id,)).fetchall()
                else:
                    rows = db.execute("SELECT id,data_json FROM leaves ORDER BY start_date DESC").fetchall()
                result = []
                for row in rows:
                    item = json.loads(row["data_json"]); item["_record_id"] = row["id"]; result.append(item)
                return self.send_json(200, result)

        if path == "/api/v1/payroll":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            month = parse_qs(urlparse(self.path).query).get("month", [business_datetime().strftime("%Y-%m")])[0]
            try:
                with connect() as db:
                    row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    snapshot = json.loads(row["value"]) if row else {}
                result = calculate_payroll(snapshot, month)
                with connect() as db:
                    saved = db.execute("SELECT employee_id,data_json FROM payroll WHERE payroll_month=?", (month,)).fetchall()
                states = {r["employee_id"]: json.loads(r["data_json"]) for r in saved}
                current_ids = {item["employee_id"] for item in result["employees"]}
                for item in result["employees"]:
                    prior = states.get(item["employee_id"], {})
                    if prior.get("payroll_status") in ("Finalized", "Paid"):
                        item.update(prior)  # finalized figures are immutable
                    else:
                        item["payroll_status"] = "Calculated"
                for employee_id, prior in states.items():
                    if employee_id not in current_ids and prior.get("payroll_status") in ("Finalized", "Paid"):
                        result["employees"].append(prior)
                result["status"] = "Finalized" if result["employees"] and all(x.get("payroll_status") in ("Finalized", "Paid") for x in result["employees"]) else "Calculated"
                result["total_net_payroll"] = round(sum(x["net_salary"] for x in result["employees"]), 2)
                result["total_deductions"] = round(sum(x["deduction"] for x in result["employees"]), 2)
                if user["role"] == "Employee":
                    result["employees"] = [x for x in result["employees"] if x["employee_id"] == user.get("employee_id")]
                    result["total_net_payroll"] = sum(x["net_salary"] for x in result["employees"])
                    result["total_deductions"] = sum(x["deduction"] for x in result["employees"])
                return self.send_json(200, result)
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/notifications":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            with connect() as db:
                if user["role"] == "Employee":
                    rows = db.execute("SELECT n.id,n.employee_id,n.message,n.created_at,n.created_by,r.read_at FROM notifications n LEFT JOIN notification_reads r ON r.notification_id=n.id AND r.username=? WHERE n.employee_id=? ORDER BY n.id DESC LIMIT 200", (user["username"],user["employee_id"])).fetchall()
                else:
                    rows = db.execute("SELECT n.id,n.employee_id,n.message,n.created_at,n.created_by,r.read_at FROM notifications n LEFT JOIN notification_reads r ON r.notification_id=n.id AND r.username=? ORDER BY n.id DESC LIMIT 500", (user["username"],)).fetchall()
                return self.send_json(200, [dict(row) for row in rows])

        if path == "/api/v1/audit-logs":
            user = self.require_roles("Admin", "HR")
            if not user: return
            limit = parse_qs(urlparse(self.path).query).get("limit", ["100"])[0]
            try: limit = max(1, min(200, int(limit)))
            except ValueError: limit = 100
            with connect() as db:
                rows = db.execute("SELECT id,action,details,created_at FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
                return self.send_json(200, [dict(row) for row in rows])

        if path == "/api/v1/summary":
            user = self.require_roles("Admin", "HR")
            if not user: return
            with connect() as db:
                employees = db.execute("SELECT COUNT(*) FROM employees WHERE status='Active'").fetchone()[0]
                attendance = db.execute("SELECT COUNT(*) FROM attendance WHERE work_date=?", (business_datetime().date().isoformat(),)).fetchone()[0]
                events = db.execute("SELECT COUNT(*) FROM integration_events").fetchone()[0]
                return self.send_json(200, {
                    "active_employees": employees,
                    "attendance_records_today": attendance,
                    "integration_events": events
                })

        if path == "/api/v1/events":
            user = self.require_roles("Admin", "HR")
            if not user: return
            with connect() as db:
                rows = db.execute("SELECT * FROM integration_events ORDER BY id DESC LIMIT 100").fetchall()
                return self.send_json(200, [dict(r) for r in rows])

        if path == "/api/v1/auth/users":
            user = self.require_roles("Admin", "HR")
            if not user: return
            with connect() as db:
                rows = db.execute("SELECT username,employee_id,role,is_active,created_at,last_login FROM auth_users ORDER BY username").fetchall()
                return self.send_json(200, [dict(r) for r in rows])

        # Serve the same-origin frontend in production; only index.html and assets are public.
        requested = unquote(path)
        if requested in ("/", "/index.html"):
            target = ROOT / "index.html"
        elif requested.startswith("/assets/"):
            assets_root = (ROOT / "assets").resolve()
            target = (ROOT / requested.lstrip("/")).resolve()
            if not target.is_relative_to(assets_root):
                return self.send_json(404, {"error": "Not found"})
        else:
            return self.send_json(404, {"error": "Not found"})
        if not target.is_file():
            return self.send_json(404, {"error": "Static resource not found"})
        payload = target.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", mimetypes.guess_type(str(target))[0] or "application/octet-stream")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-cache" if target.name == "index.html" else "public, max-age=3600")
        self.end_headers()
        self.wfile.write(payload)
        return

    def do_POST(self):
        path = urlparse(self.path).path

        if path == "/api/v1/auth/setup":
            try:
                data = self.read_json()
                bootstrap = self.headers.get("X-Bootstrap-Token", "")
                expected = CONFIG.get("HR_ADMIN_TOKEN", "")
                if not expected or not hmac.compare_digest(expected, bootstrap):
                    return self.send_json(401, {"error": "Invalid bootstrap token"})
                username = str(data.get("username", "admin")).strip().lower()
                password = str(data.get("password", ""))
                if not re.fullmatch(r"[a-z0-9_.-]{3,40}", username) or len(password) < 12:
                    return self.send_json(422, {"error": "Username must be 3-40 characters; password must be at least 12 characters"})
                with connect() as db:
                    if db.execute("SELECT COUNT(*) FROM auth_users").fetchone()[0]:
                        return self.send_json(409, {"error": "Initial administrator is already configured"})
                    salt = secrets.token_urlsafe(24)
                    db.execute("INSERT INTO auth_users(username,employee_id,role,salt,password_hash,is_active,created_at) VALUES(?,NULL,'Admin',?,?,1,?)", (username,salt,self.password_hash(password,salt),now()))
                    audit(db, "Initial administrator account created", username)
                return self.send_json(201, {"success": True, "username": username, "message": "Administrator account created. Sign in now."})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/auth/login":
            try:
                data = self.read_json()
                username = str(data.get("username", "")).strip().lower()
                password = str(data.get("password", ""))
                with connect() as db:
                    row = db.execute("SELECT * FROM auth_users WHERE username=?", (username,)).fetchone()
                    if not row or not row["is_active"] or not hmac.compare_digest(row["password_hash"], self.password_hash(password,row["salt"])):
                        return self.send_json(401, {"error": "Invalid username or password"})
                    token = secrets.token_urlsafe(48)
                    digest = hashlib.sha256(token.encode()).hexdigest()
                    expiry = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
                    db.execute("INSERT INTO auth_sessions(token_hash,username,expires_at,created_at) VALUES(?,?,?,?)", (digest,username,expiry,now()))
                    db.execute("UPDATE auth_users SET last_login=? WHERE username=?", (now(),username))
                    user = {"username": row["username"], "role": row["role"], "employee_id": row["employee_id"]}
                    audit(db, "User login", username)
                return self.send_json(200, {"access_token": token, "token_type": "Bearer", "expires_at": expiry, "user": user})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/auth/logout":
            supplied = self.bearer()
            if supplied:
                digest = hashlib.sha256(supplied.encode()).hexdigest()
                with connect() as db: db.execute("DELETE FROM auth_sessions WHERE token_hash=?", (digest,))
            return self.send_json(200, {"success": True})

        if path == "/api/v1/auth/accounts":
            user = self.require_roles("Admin", "HR")
            if not user: return
            try:
                data = self.read_json()
                username = str(data.get("username", "")).strip().lower()
                role = str(data.get("role", "Employee"))
                employee_id = str(data.get("employee_id", "")).strip() or None
                password = str(data.get("password", "")) or secrets.token_urlsafe(12)
                if not re.fullmatch(r"[a-z0-9_.-]{3,40}", username) or role not in ("HR", "Employee") or len(password) < 12:
                    return self.send_json(422, {"error": "Invalid username, role or password (minimum 12 characters)"})
                if role == "HR" and user["role"] != "Admin":
                    return self.send_json(403, {"error": "Only an administrator can create HR accounts"})
                if role == "HR": employee_id = None
                if role == "Employee" and not employee_id:
                    return self.send_json(422, {"error": "employee_id is required for employee accounts"})
                salt = secrets.token_urlsafe(24)
                with connect() as db:
                    if db.execute("SELECT 1 FROM auth_users WHERE username=?", (username,)).fetchone():
                        return self.send_json(409, {"error": "Username already exists. Choose another username."})
                    if role == "Employee":
                        employee_row = db.execute("SELECT status FROM employees WHERE id=?", (employee_id,)).fetchone()
                        if not employee_row:
                            return self.send_json(422, {"error": "Employee ID does not exist"})
                        if employee_row["status"] != "Active":
                            return self.send_json(409, {"error": "Cannot create a login for an inactive employee"})
                        existing_account = db.execute("SELECT username FROM auth_users WHERE employee_id=? AND role='Employee'", (employee_id,)).fetchone()
                        if existing_account:
                            return self.send_json(409, {"error": "This employee already has a login account"})
                    db.execute("INSERT INTO auth_users(username,employee_id,role,salt,password_hash,is_active,created_at) VALUES(?,?,?,?,?,1,?)", (username,employee_id,role,salt,self.password_hash(password,salt),now()))
                    audit(db, "User account provisioned", username + " / " + role)
                return self.send_json(201, {"success": True, "username": username, "role": role, "employee_id": employee_id, "temporary_password": password})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/auth/password":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            try:
                data = self.read_json(); old = str(data.get("current_password", "")); new = str(data.get("new_password", ""))
                if len(new) < 12: return self.send_json(422, {"error": "New password must be at least 12 characters"})
                with connect() as db:
                    row = db.execute("SELECT salt,password_hash FROM auth_users WHERE username=?", (user["username"],)).fetchone()
                    if not row or not hmac.compare_digest(row["password_hash"], self.password_hash(old,row["salt"])):
                        return self.send_json(401, {"error": "Current password is incorrect"})
                    salt=secrets.token_urlsafe(24)
                    db.execute("UPDATE auth_users SET salt=?,password_hash=? WHERE username=?", (salt,self.password_hash(new,salt),user["username"]))
                    db.execute("DELETE FROM auth_sessions WHERE username=?", (user["username"],))
                    audit(db, "Password changed", user["username"])
                return self.send_json(200, {"success": True, "message": "Password changed. Sign in again."})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        # Zapier Catch Hook -> attendance event
        if path == "/api/v1/zapier/attendance":
            secret = CONFIG.get("ZAPIER_WEBHOOK_SECRET", "")
            supplied = self.headers.get("X-Webhook-Secret", "")
            if not secret or not hmac.compare_digest(secret, supplied):
                return self.send_json(401, {"error": "Invalid webhook secret"})

            try:
                data = self.read_json()
                employee_id = str(data.get("employee_id") or data.get("employee_id".upper()) or "").strip()
                work_date = str(data.get("date") or business_datetime().date().isoformat()).strip()
                check_in = str(data.get("check_in") or data.get("time") or "").strip()
                event_status = str(data.get("status") or "Present").strip()
                if event_status.lower() not in ("present", "absent"):
                    return self.send_json(422, {"error": "status must be Present or Absent; arrival classification is stored separately"})
                if not employee_id or (not check_in and event_status.lower() != "absent"):
                    return self.send_json(422, {"error": "employee_id and check_in are required unless status is Absent"})
                datetime.strptime(work_date, "%Y-%m-%d")
                if check_in:
                    datetime.strptime(check_in, "%H:%M")

                with connect() as db:
                    emp = db.execute("SELECT id FROM employees WHERE id=?", (employee_id,)).fetchone()
                    if not emp:
                        save_event(db, "zapier", "attendance_rejected", data, "invalid_employee")
                        return self.send_json(422, {"error": "Invalid employee ID"})
                    prior = db.execute("SELECT check_in,check_out,status,data_json FROM attendance WHERE employee_id=? AND work_date=?", (employee_id,work_date)).fetchone()
                    if event_status.lower() == "absent" and prior and prior["check_in"]:
                        record = json.loads(prior["data_json"])
                    else:
                        record = {"id":employee_id,"date":work_date,"in":check_in or (prior["check_in"] if prior else "") or "","out":prior["check_out"] if prior else "","status":"Absent" if event_status.lower()=="absent" else "Present","source":"zapier"}
                    db.execute("""
                        INSERT INTO attendance(employee_id,work_date,check_in,check_out,status,data_json,updated_at)
                        VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(employee_id,work_date) DO UPDATE SET
                        check_in=COALESCE(excluded.check_in,attendance.check_in),
                        check_out=COALESCE(excluded.check_out,attendance.check_out),
                        status=CASE WHEN excluded.status='Absent' AND attendance.check_in IS NOT NULL THEN attendance.status ELSE excluded.status END,
                        data_json=CASE WHEN excluded.status='Absent' AND attendance.check_in IS NOT NULL THEN attendance.data_json ELSE excluded.data_json END,
                        updated_at=excluded.updated_at
                    """, (employee_id, work_date, check_in or None, record.get("out") or None, record["status"], json.dumps(record,ensure_ascii=False), now()))
                    snap_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    snap = json.loads(snap_row["value"]) if snap_row else {}
                    rows = snap.setdefault("attendance", [])
                    current = next((x for x in rows if isinstance(x,dict) and x.get("id")==employee_id and x.get("date")==work_date), None)
                    if not (event_status.lower()=="absent" and current and current.get("in")):
                        rows[:] = [x for x in rows if not (isinstance(x,dict) and x.get("id")==employee_id and x.get("date")==work_date)]
                        rows.append(record)
                        db.execute("INSERT INTO system_settings(key,value) VALUES('frontend_snapshot',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(snap,ensure_ascii=False),))
                    save_event(db, "zapier", "attendance_received", data, "saved")
                    audit(db, "Zapier attendance received", employee_id + " " + work_date)

                return self.send_json(200, {"success": True, "employee_id": employee_id, "date": work_date, "duplicate_policy": "updated_existing_record"})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/zapier/payroll":
            secret = CONFIG.get("ZAPIER_WEBHOOK_SECRET", "")
            supplied = self.headers.get("X-Webhook-Secret", "")
            if not secret or not hmac.compare_digest(secret, supplied):
                return self.send_json(401, {"error": "Invalid webhook secret"})
            try:
                body = self.read_json()
                month = str(body.get("month") or business_datetime().strftime("%Y-%m"))
                with connect() as db:
                    row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    snapshot = json.loads(row["value"]) if row else {}
                result = calculate_payroll(snapshot, month)
                with connect() as db:
                    for item in result["employees"]:
                        existing = db.execute("SELECT data_json FROM payroll WHERE employee_id=? AND payroll_month=?", (item["employee_id"],month)).fetchone()
                        prior = json.loads(existing["data_json"]) if existing else {}
                        if prior.get("payroll_status") in ("Finalized", "Paid"):
                            continue
                        item["payroll_status"] = "Calculated"
                        db.execute("""INSERT INTO payroll(employee_id,payroll_month,data_json) VALUES(?,?,?)
                            ON CONFLICT(employee_id,payroll_month) DO UPDATE SET data_json=excluded.data_json""",
                            (item["employee_id"], month, json.dumps(item, ensure_ascii=False)))
                    save_event(db, "zapier", "monthly_payroll_calculated", body, "success")
                    audit(db, "Monthly payroll calculated", month)
                return self.send_json(200, result)
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path.startswith("/api/") and not self.authorized():
            return self.send_json(401, {"error": "Authentication required"})

        if path == "/api/v1/notifications":
            user = self.require_roles("Admin", "HR")
            if not user: return
            try:
                data = self.read_json()
                message = str(data.get("message", "")).strip()
                employee_id = str(data.get("employee_id", "ALL")).strip() or "ALL"
                if not message or len(message) > 500:
                    return self.send_json(422, {"error": "Notification message is required and must be at most 500 characters"})
                with connect() as db:
                    if employee_id == "ALL":
                        targets = db.execute("SELECT id FROM employees WHERE status='Active' ORDER BY id").fetchall()
                    else:
                        target = db.execute("SELECT id FROM employees WHERE id=? AND status='Active'", (employee_id,)).fetchone()
                        if not target: return self.send_json(404, {"error": "Active employee not found"})
                        targets = [target]
                    if not targets: return self.send_json(409, {"error": "No active employees are available for this notification"})
                    for target in targets:
                        notify_employee(db, target["id"], message, user["username"])
                    audit(db, "Notification sent", (employee_id if employee_id != "ALL" else "All active employees") + ": " + message[:120])
                return self.send_json(201, {"success": True, "recipients": len(targets)})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/notifications/read":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            try:
                data = self.read_json(); notification_id = int(data.get("id", 0)); stamp = now()
                with connect() as db:
                    if user["role"] == "Employee":
                        visible = db.execute("SELECT id FROM notifications WHERE id=? AND employee_id=?", (notification_id,user["employee_id"])).fetchone()
                    else:
                        visible = db.execute("SELECT id FROM notifications WHERE id=?", (notification_id,)).fetchone()
                    if not visible: return self.send_json(404, {"error": "Notification not found"})
                    db.execute("INSERT INTO notification_reads(notification_id,username,read_at) VALUES(?,?,?) ON CONFLICT(notification_id,username) DO UPDATE SET read_at=excluded.read_at", (notification_id,user["username"],stamp))
                return self.send_json(200, {"success": True})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/notifications/read-all":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            with connect() as db:
                if user["role"] == "Employee":
                    rows = db.execute("SELECT id FROM notifications WHERE employee_id=?", (user["employee_id"],)).fetchall()
                else:
                    rows = db.execute("SELECT id FROM notifications").fetchall()
                stamp = now()
                for row in rows:
                    db.execute("INSERT INTO notification_reads(notification_id,username,read_at) VALUES(?,?,?) ON CONFLICT(notification_id,username) DO UPDATE SET read_at=excluded.read_at", (row["id"],user["username"],stamp))
                count = len(rows)
            return self.send_json(200, {"success": True, "updated": count})

        if path == "/api/v1/snapshot":
            user = self.require_roles("Admin", "HR")
            if not user: return
            try:
                body = self.read_json()
                snapshot = body.get("snapshot")
                if not isinstance(snapshot, dict):
                    return self.send_json(422, {"error": "snapshot object is required"})

                allowed_keys = {
                    "employees", "attendance", "leaves", "shifts",
                    "adjustments", "users", "notifications",
                    "activities", "settings", "workingDays"
                }
                if not set(snapshot).issubset(allowed_keys):
                    return self.send_json(422, {"error": "Unknown snapshot fields"})

                # Validate the complete payload before opening the write transaction.
                # Returning an HTTP error from inside connect() would otherwise commit
                # any statements already executed by the context manager.
                for collection in ("employees", "attendance", "leaves", "shifts", "users", "notifications", "activities", "workingDays"):
                    if collection in snapshot and not isinstance(snapshot[collection], list):
                        return self.send_json(422, {"error": f"Snapshot field '{collection}' must be an array"})
                for collection in ("adjustments", "settings"):
                    if collection in snapshot and not isinstance(snapshot[collection], dict):
                        return self.send_json(422, {"error": f"Snapshot field '{collection}' must be an object"})
                for item in snapshot.get("employees", []):
                    if not isinstance(item, dict):
                        continue
                    employee_id = str(item.get("id", "")).strip()
                    name = str(item.get("name", "")).strip()
                    if not employee_id or not name:
                        continue
                    try:
                        salary = float(item.get("salary", 0) or 0)
                    except (TypeError, ValueError):
                        return self.send_json(422, {"error": "Snapshot contains an invalid employee salary or status"})
                    employee_status = str(item.get("status", "Active"))
                    if not math.isfinite(salary) or salary < 0 or employee_status not in ("Active", "Inactive", "Resigned"):
                        return self.send_json(422, {"error": "Snapshot contains an invalid employee salary or status"})

                # Merge server-originated employee self-service records that may
                # have arrived while an HR browser held an older snapshot.
                with connect() as db:
                    old_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                if old_row:
                    try: previous = json.loads(old_row["value"])
                    except Exception: previous = {}
                    for collection, key_fn in (
                        ("attendance", lambda x: (x.get("id"), x.get("date"))),
                        ("leaves", lambda x: (x.get("id"), x.get("start"), x.get("end")))
                    ):
                        incoming = snapshot.setdefault(collection, [])
                        seen = {key_fn(x) for x in incoming if isinstance(x, dict)}
                        for item in previous.get(collection, []):
                            if isinstance(item, dict) and key_fn(item) not in seen:
                                incoming.append(item); seen.add(key_fn(item))
                encoded = json.dumps(snapshot, ensure_ascii=False)
                if len(encoded.encode("utf-8")) > 900_000:
                    return self.send_json(413, {"error": "Snapshot is too large"})

                with connect() as db:
                    db.execute("""
                        INSERT INTO system_settings(key,value)
                        VALUES('frontend_snapshot',?)
                        ON CONFLICT(key) DO UPDATE SET value=excluded.value
                    """, (encoded,))

                    # Keep normalized employee/attendance/leave tables in sync
                    # with the same authoritative snapshot in one transaction.
                    for item in snapshot.get("employees", []):
                        if not isinstance(item, dict):
                            continue
                        employee_id = str(item.get("id", "")).strip()
                        name = str(item.get("name", "")).strip()
                        if not employee_id or not name:
                            continue
                        salary = float(item.get("salary", 0) or 0)
                        employee_status = str(item.get("status", "Active"))
                        db.execute("""
                            INSERT INTO employees(id,name,department,designation,salary,status,data_json,updated_at)
                            VALUES(?,?,?,?,?,?,?,?)
                            ON CONFLICT(id) DO UPDATE SET name=excluded.name,
                            department=excluded.department,designation=excluded.designation,
                            salary=excluded.salary,status=excluded.status,
                            data_json=excluded.data_json,updated_at=excluded.updated_at
                        """, (employee_id,name,item.get("department",""),item.get("designation",""),salary,employee_status,json.dumps(item,ensure_ascii=False),now()))
                        if employee_status != "Active":
                            db.execute("UPDATE auth_users SET is_active=0 WHERE employee_id=?", (employee_id,))
                            db.execute("DELETE FROM auth_sessions WHERE username IN (SELECT username FROM auth_users WHERE employee_id=?)", (employee_id,))

                    for item in snapshot.get("attendance", []):
                        if not isinstance(item, dict):
                            continue
                        employee_id = str(item.get("id", "")).strip()
                        work_date = str(item.get("date", "")).strip()
                        if not employee_id or not work_date:
                            continue
                        if not db.execute("SELECT 1 FROM employees WHERE id=?", (employee_id,)).fetchone():
                            continue
                        db.execute("""
                            INSERT INTO attendance(employee_id,work_date,check_in,check_out,status,data_json,updated_at)
                            VALUES(?,?,?,?,?,?,?)
                            ON CONFLICT(employee_id,work_date) DO UPDATE SET
                            check_in=excluded.check_in,check_out=excluded.check_out,
                            status=excluded.status,data_json=excluded.data_json,updated_at=excluded.updated_at
                        """, (employee_id,work_date,item.get("in"),item.get("out"),item.get("status"),json.dumps(item,ensure_ascii=False),now()))

                    # Upsert leave projections without deleting historical rows; stable IDs
                    # allow the HR interface to call the audited decision endpoint.
                    for item in snapshot.get("leaves", []):
                        if not isinstance(item, dict):
                            continue
                        employee_id = str(item.get("id", "")).strip()
                        start_date = str(item.get("start", "")).strip()
                        end_date = str(item.get("end", "")).strip()
                        if employee_id and start_date and end_date and db.execute("SELECT 1 FROM employees WHERE id=?", (employee_id,)).fetchone():
                            existing_leave = db.execute("SELECT id FROM leaves WHERE employee_id=? AND start_date=? AND end_date=? ORDER BY id LIMIT 1", (employee_id,start_date,end_date)).fetchone()
                            if existing_leave:
                                db.execute("UPDATE leaves SET status=?,data_json=? WHERE id=?", (item.get("status","Pending"),json.dumps(item,ensure_ascii=False),existing_leave["id"]))
                            else:
                                db.execute("INSERT INTO leaves(employee_id,start_date,end_date,status,data_json) VALUES(?,?,?,?,?)", (employee_id,start_date,end_date,item.get("status","Pending"),json.dumps(item,ensure_ascii=False)))

                    audit(db, "Application snapshot synchronized",
                          "Frontend modules and normalized employee records saved")

                return self.send_json(200, {
                    "success": True,
                    "saved_at": now(),
                    "modules": sorted(snapshot.keys())
                })
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/employees":
            user = self.require_roles("Admin", "HR")
            if not user: return
            try:
                data = self.read_json()
                employee_id = str(data.get("id", "")).strip()
                name = str(data.get("name", "")).strip()
                salary = float(data.get("salary", 0))
                status_value = str(data.get("status", "Active"))
                if not employee_id or not name or not math.isfinite(salary) or salary < 0 or status_value not in ("Active", "Inactive", "Resigned"):
                    return self.send_json(422, {"error": "Valid id, name, salary and employment status are required"})
                with connect() as db:
                    db.execute("""
                        INSERT INTO employees(id,name,department,designation,salary,status,data_json,updated_at)
                        VALUES(?,?,?,?,?,?,?,?)
                        ON CONFLICT(id) DO UPDATE SET
                        name=excluded.name, department=excluded.department,
                        designation=excluded.designation, salary=excluded.salary,
                        status=excluded.status, data_json=excluded.data_json,
                        updated_at=excluded.updated_at
                    """, (employee_id, name, data.get("department",""), data.get("designation",""),
                          salary, status_value, json.dumps(data), now()))
                    if status_value != "Active":
                        db.execute("UPDATE auth_users SET is_active=0 WHERE employee_id=?", (employee_id,))
                        db.execute("DELETE FROM auth_sessions WHERE username IN (SELECT username FROM auth_users WHERE employee_id=?)", (employee_id,))
                    audit(db, "Employee upsert", employee_id)
                return self.send_json(200, {"success": True, "id": employee_id})
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/payroll/finalize":
            user = self.require_roles("Admin")
            if not user: return
            try:
                data = self.read_json(); month = str(data.get("month", ""))
                if not month: return self.send_json(422, {"error": "month is required in YYYY-MM format"})
                with connect() as db:
                    row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    snapshot = json.loads(row["value"]) if row else {}
                result = calculate_payroll(snapshot, month)
                if not result["employees"]: return self.send_json(422, {"error": "No active employee payroll rows to finalize"})
                stamp = now()
                with connect() as db:
                    for item in result["employees"]:
                        existing = db.execute("SELECT data_json FROM payroll WHERE employee_id=? AND payroll_month=?", (item["employee_id"],month)).fetchone()
                        prior = json.loads(existing["data_json"]) if existing else {}
                        if prior.get("payroll_status") in ("Finalized", "Paid"):
                            item.update(prior)
                            continue
                        item["payroll_status"] = "Finalized"; item["finalized_at"] = stamp
                        db.execute("INSERT INTO payroll(employee_id,payroll_month,data_json) VALUES(?,?,?) ON CONFLICT(employee_id,payroll_month) DO UPDATE SET data_json=excluded.data_json", (item["employee_id"],month,json.dumps(item,ensure_ascii=False)))
                        notify_employee(db, item["employee_id"], "Payroll for " + month + " has been finalized.", user["username"])
                    audit(db, "Payroll finalized", month + " by " + user["username"])
                result["total_net_payroll"] = round(sum(x["net_salary"] for x in result["employees"]), 2)
                result["total_deductions"] = round(sum(x["deduction"] for x in result["employees"]), 2)
                result["status"] = "Finalized"; result["finalized_at"] = stamp
                return self.send_json(200, result)
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path == "/api/v1/payroll/mark-paid":
            user = self.require_roles("Admin")
            if not user: return
            try:
                data=self.read_json(); month=str(data.get("month", "")); employee_id=str(data.get("employee_id", "")).strip()
                if not month or not employee_id: return self.send_json(422, {"error": "month and employee_id are required"})
                with connect() as db:
                    row=db.execute("SELECT data_json FROM payroll WHERE employee_id=? AND payroll_month=?", (employee_id,month)).fetchone()
                    if not row: return self.send_json(404, {"error": "Payroll row not found. Finalize payroll first."})
                    item=json.loads(row["data_json"])
                    if item.get("payroll_status") not in ("Finalized", "Paid"): return self.send_json(409, {"error": "Only finalized payroll can be marked paid"})
                    item["payroll_status"]="Paid"; item["paid_at"]=now(); item["payment_reference"]=str(data.get("payment_reference", ""))[:120]
                    db.execute("UPDATE payroll SET data_json=? WHERE employee_id=? AND payroll_month=?", (json.dumps(item,ensure_ascii=False),employee_id,month))
                    notify_employee(db, employee_id, "Payroll for " + month + " has been marked as paid.", user["username"])
                    audit(db, "Payroll marked paid", employee_id + " " + month)
                return self.send_json(200, {"success":True,"payroll":item})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error":str(exc)})

        if path == "/api/v1/attendance":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            try:
                data = self.read_json()
                if user["role"] == "Employee" and str(data.get("employee_id", "")) != user.get("employee_id"):
                    return self.send_json(403, {"error": "Employees can only submit their own attendance"})
                employee_id = str(data.get("employee_id", "")).strip()
                work_date = str(data.get("date", "")).strip()
                check_in = data.get("check_in", data.get("in"))
                check_out = data.get("check_out", data.get("out"))
                attendance_status = str(data.get("status", "Present"))
                if attendance_status not in ("Present", "Absent"):
                    return self.send_json(422, {"error": "Attendance status must be Present or Absent"})
                if attendance_status == "Present" and not check_in and user["role"] != "Employee":
                    return self.send_json(422, {"error": "Present attendance requires a check-in time"})
                if attendance_status == "Absent" and (check_in or check_out):
                    return self.send_json(422, {"error": "Absent attendance cannot include check-in or check-out times"})
                if not employee_id or not work_date:
                    return self.send_json(422, {"error": "employee_id and date are required"})
                datetime.strptime(work_date, "%Y-%m-%d")
                if check_in: datetime.strptime(str(check_in), "%H:%M")
                if check_out: datetime.strptime(str(check_out), "%H:%M")
                with connect() as db:
                    if not db.execute("SELECT 1 FROM employees WHERE id=?", (employee_id,)).fetchone():
                        return self.send_json(422, {"error": "Invalid employee ID"})
                    if user["role"] == "Employee":
                        server_time = business_datetime()
                        server_date = server_time.date().isoformat()
                        if work_date != server_date:
                            return self.send_json(422, {"error": "Employee self-service attendance is allowed only for today's date"})
                        prior = db.execute("SELECT check_in,check_out FROM attendance WHERE employee_id=? AND work_date=?", (employee_id,work_date)).fetchone()
                        if check_out:
                            if not prior or not prior["check_in"]:
                                return self.send_json(409, {"error": "Check-in is required before check-out"})
                            if prior["check_out"]:
                                return self.send_json(409, {"error": "Check-out has already been recorded"})
                            check_in = prior["check_in"]
                            check_out = server_time.strftime("%H:%M")
                        else:
                            if prior and prior["check_in"]:
                                return self.send_json(409, {"error": "Today's check-in has already been recorded"})
                            if not check_in:
                                return self.send_json(422, {"error": "A check-in action is required"})
                            check_in = server_time.strftime("%H:%M")
                            check_out = None
                        data["status"] = "Present"
                    if check_in and check_out and check_out <= check_in:
                        return self.send_json(422, {"error": "Check-out must be later than check-in for this shift"})
                    record = {"id":employee_id,"date":work_date,"in":check_in or "","out":check_out or "","status":("Present" if user["role"] == "Employee" else attendance_status)}
                    db.execute("""
                        INSERT INTO attendance(employee_id,work_date,check_in,check_out,status,data_json,updated_at)
                        VALUES(?,?,?,?,?,?,?)
                        ON CONFLICT(employee_id,work_date) DO UPDATE SET
                        check_in=excluded.check_in,check_out=excluded.check_out,
                        status=excluded.status,data_json=excluded.data_json,updated_at=excluded.updated_at
                    """, (employee_id, work_date, check_in, check_out,
                          record.get("status"), json.dumps(record,ensure_ascii=False), now()))
                    if user["role"] == "Employee":
                        notify_employee(db, employee_id, ("Check-in recorded for " if not check_out else "Check-out recorded for ") + work_date, user["username"])
                        snap_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                        snap = json.loads(snap_row["value"]) if snap_row else {}
                        rows = snap.setdefault("attendance", [])
                        rows[:] = [x for x in rows if not (isinstance(x,dict) and x.get("id")==employee_id and x.get("date")==work_date)]
                        rows.append(record)
                        db.execute("INSERT INTO system_settings(key,value) VALUES('frontend_snapshot',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(snap,ensure_ascii=False),))
                    audit(db, "Attendance upsert", employee_id + " " + work_date)
                return self.send_json(200, {"success": True, "duplicate_policy": "update"})
            except (ValueError, TypeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path.startswith("/api/v1/auth/users/") and path.endswith("/reset-password"):
            user = self.require_roles("Admin", "HR")
            if not user: return
            username = path.split("/")[-2]
            temporary = secrets.token_urlsafe(14)
            with connect() as db:
                row = db.execute("SELECT role FROM auth_users WHERE username=?", (username,)).fetchone()
                if not row: return self.send_json(404, {"error": "User not found"})
                if row["role"] == "Admin": return self.send_json(403, {"error": "Admin password resets must be performed by the administrator"})
                if user["role"] == "HR" and row["role"] != "Employee": return self.send_json(403, {"error": "HR can reset employee passwords only"})
                salt=secrets.token_urlsafe(24)
                db.execute("UPDATE auth_users SET salt=?,password_hash=? WHERE username=?", (salt,self.password_hash(temporary,salt),username))
                db.execute("DELETE FROM auth_sessions WHERE username=?", (username,))
                audit(db, "User password reset", username)
            return self.send_json(200, {"success":True,"username":username,"temporary_password":temporary})

        if path.startswith("/api/v1/auth/users/") and path.endswith("/enable"):
            user = self.require_roles("Admin")
            if not user: return
            username = path.split("/")[-2]
            with connect() as db:
                row = db.execute("SELECT role,employee_id FROM auth_users WHERE username=?", (username,)).fetchone()
                if not row: return self.send_json(404, {"error": "User not found"})
                if row["role"] == "Employee":
                    emp = db.execute("SELECT status FROM employees WHERE id=?", (row["employee_id"],)).fetchone()
                    if not emp or emp["status"] != "Active": return self.send_json(409, {"error": "Reactivate the employee record before enabling login"})
                db.execute("UPDATE auth_users SET is_active=1 WHERE username=?", (username,))
                audit(db, "User account enabled", username)
            return self.send_json(200, {"success":True,"username":username,"is_active":True})

        if path.startswith("/api/v1/auth/users/") and path.endswith("/disable"):
            user = self.require_roles("Admin")
            if not user: return
            username = path.split("/")[-2]
            if username == user["username"]: return self.send_json(422, {"error": "You cannot disable your own active administrator account"})
            with connect() as db:
                row = db.execute("SELECT role FROM auth_users WHERE username=?", (username,)).fetchone()
                if not row: return self.send_json(404, {"error": "User not found"})
                if row["role"] == "Admin": return self.send_json(403, {"error": "Administrator accounts cannot be disabled here"})
                db.execute("UPDATE auth_users SET is_active=0 WHERE username=?", (username,))
                db.execute("DELETE FROM auth_sessions WHERE username=?", (username,))
                audit(db, "User account disabled", username)
            return self.send_json(200, {"success": True, "username": username, "is_active": False})

        if path == "/api/v1/leaves":
            user = self.require_roles("Admin", "HR", "Employee")
            if not user: return
            try:
                data = self.read_json()
                employee_id = str(data.get("employee_id", "")).strip()
                start_date = str(data.get("start", "")).strip(); end_date = str(data.get("end", "")).strip()
                if user["role"] == "Employee" and employee_id != user.get("employee_id"):
                    return self.send_json(403, {"error": "Employees can only submit their own leave"})
                leave_type = str(data.get("type", "Annual"))
                if leave_type not in ("Annual", "Sick", "Casual", "Unpaid"):
                    return self.send_json(422, {"error": "Leave type must be Annual, Sick, Casual or Unpaid"})
                data["type"] = leave_type
                data["reason"] = str(data.get("reason", ""))[:500]
                if not employee_id or not start_date or not end_date or end_date < start_date:
                    return self.send_json(422, {"error": "Valid employee_id, start and end dates are required"})
                datetime.strptime(start_date, "%Y-%m-%d"); datetime.strptime(end_date, "%Y-%m-%d")
                with connect() as db:
                    if not db.execute("SELECT 1 FROM employees WHERE id=?", (employee_id,)).fetchone():
                        return self.send_json(422, {"error": "Invalid employee ID"})
                    data["id"] = employee_id
                    data["status"] = "Pending"
                    snap_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    snap = json.loads(snap_row["value"]) if snap_row else {}
                    configured_days = set(snap.get("workingDays", [1,2,3,4,5,6]))
                    days = 0; cursor = date.fromisoformat(start_date); last = date.fromisoformat(end_date)
                    while cursor <= last:
                        if (cursor.weekday() + 1) % 7 in configured_days: days += 1
                        cursor = date.fromordinal(cursor.toordinal()+1)
                    if days < 1: return self.send_json(422, {"error": "Leave range contains no scheduled working days"})
                    overlap = db.execute("SELECT id FROM leaves WHERE employee_id=? AND status IN ('Pending','Approved') AND start_date<=? AND end_date>=? LIMIT 1", (employee_id,end_date,start_date)).fetchone()
                    if overlap: return self.send_json(409, {"error": "This leave request overlaps an existing pending or approved leave"})
                    if user["role"] == "Employee" and data.get("type") == "Annual":
                        emp_row = db.execute("SELECT data_json FROM employees WHERE id=?", (employee_id,)).fetchone()
                        emp_data = json.loads(emp_row["data_json"])
                        pending = db.execute("SELECT data_json FROM leaves WHERE employee_id=? AND status='Pending'", (employee_id,)).fetchall()
                        pending_days = sum(int(json.loads(x["data_json"]).get("days",0) or 0) for x in pending if json.loads(x["data_json"]).get("type")=="Annual")
                        balance = int(emp_data.get("leaveBalance",14) or 0)
                        if days + pending_days > balance: return self.send_json(422, {"error": "Annual leave balance is insufficient after pending requests"})
                    data["days"] = days
                    db.execute("INSERT INTO leaves(employee_id,start_date,end_date,status,data_json) VALUES(?,?,?,?,?)", (employee_id,start_date,end_date,data["status"],json.dumps(data,ensure_ascii=False)))
                    if user["role"] == "Employee":
                        notify_employee(db, employee_id, "Your " + str(data.get("type", "leave")) + " leave request is pending approval.", user["username"])
                        snap_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                        snap = json.loads(snap_row["value"]) if snap_row else {}
                        snap.setdefault("leaves", []).append(data)
                        db.execute("INSERT INTO system_settings(key,value) VALUES('frontend_snapshot',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(snap,ensure_ascii=False),))
                    audit(db, "Leave application submitted", employee_id + " " + start_date + " to " + end_date)
                return self.send_json(201, {"success": True, "leave": data})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        if path.startswith("/api/v1/leaves/") and path.endswith("/decision"):
            user = self.require_roles("Admin", "HR")
            if not user: return
            try:
                leave_id = int(path.split("/")[-2]); data = self.read_json(); decision = data.get("status")
                if decision not in ("Approved", "Rejected"): return self.send_json(422, {"error": "Decision must be Approved or Rejected"})
                with connect() as db:
                    row = db.execute("SELECT data_json FROM leaves WHERE id=?", (leave_id,)).fetchone()
                    if not row: return self.send_json(404, {"error": "Leave not found"})
                    item = json.loads(row["data_json"])
                    if item.get("status") != "Pending":
                        return self.send_json(409, {"error": "Only pending leave requests can be decided"})
                    if decision == "Approved" and item.get("type") == "Annual":
                        emp_row = db.execute("SELECT data_json FROM employees WHERE id=?", (item.get("id"),)).fetchone()
                        if emp_row:
                            emp_data = json.loads(emp_row["data_json"]); balance = int(emp_data.get("leaveBalance",14) or 0); days = int(item.get("days",0) or 0)
                            if days > balance: return self.send_json(422, {"error": "Annual leave balance is insufficient"})
                            emp_data["leaveBalance"] = balance - days
                            db.execute("UPDATE employees SET data_json=? WHERE id=?", (json.dumps(emp_data,ensure_ascii=False),item.get("id")))
                    item["status"] = decision
                    db.execute("UPDATE leaves SET status=?,data_json=? WHERE id=?", (decision,json.dumps(item,ensure_ascii=False),leave_id))
                    notify_employee(db, item.get("id"), "Your leave request from " + str(item.get("start")) + " to " + str(item.get("end")) + " was " + decision.lower() + ".", user["username"])
                    snap_row = db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()
                    if snap_row:
                        snap = json.loads(snap_row["value"]); leave_rows = snap.setdefault("leaves", [])
                        if decision == "Approved" and item.get("type") == "Annual":
                            for employee_record in snap.get("employees", []):
                                if isinstance(employee_record,dict) and employee_record.get("id")==item.get("id"):
                                    employee_record["leaveBalance"] = max(0,int(employee_record.get("leaveBalance",14) or 0)-int(item.get("days",0) or 0))
                        for existing in leave_rows:
                            if isinstance(existing,dict) and existing.get("id")==item.get("id") and existing.get("start")==item.get("start") and existing.get("end")==item.get("end"):
                                existing["status"] = decision
                        db.execute("UPDATE system_settings SET value=? WHERE key='frontend_snapshot'", (json.dumps(snap,ensure_ascii=False),))
                    audit(db, "Leave decision", str(leave_id) + " " + decision)
                return self.send_json(200, {"success": True, "leave": item})
            except (ValueError, TypeError, json.JSONDecodeError) as exc:
                return self.send_json(400, {"error": str(exc)})

        return self.send_json(404, {"error": "Not found"})

    def log_message(self, fmt, *args):
        print("[HRPAY]", fmt % args)

def automatic_backup_worker():
    """Create a verified SQLite backup at startup and on a daily interval."""
    script = ROOT / "scripts" / "backup_hrpay.py"
    try:
        interval_hours = max(1, int(os.environ.get("HR_BACKUP_INTERVAL_HOURS", "24")))
    except (TypeError, ValueError):
        interval_hours = 24
    try:
        keep = max(1, int(os.environ.get("HR_BACKUP_KEEP", "30")))
    except (TypeError, ValueError):
        keep = 30
    child_env = os.environ.copy()
    child_env["HR_DATA_DIR"] = str(DATA_DIR)
    child_env.setdefault("HR_BACKUP_DIR", str(DATA_DIR / "backups"))
    while True:
        try:
            result = subprocess.run(
                [sys.executable, str(script), "backup", "--keep", str(keep)],
                cwd=str(ROOT), env=child_env, capture_output=True, text=True,
                timeout=180, check=True
            )
            print("[HRPAY BACKUP] " + result.stdout.strip())
        except Exception as exc:
            print(f"[HRPAY BACKUP] Automatic backup failed: {exc}")
        time.sleep(interval_hours * 60 * 60)


def start_automatic_backups():
    worker = threading.Thread(target=automatic_backup_worker, name="hrpay-backup", daemon=True)
    worker.start()
    return worker


if __name__ == "__main__":
    initialize()
    start_automatic_backups()
    host = os.environ.get("HR_HOST", "0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    port = int(os.environ.get("PORT", os.environ.get("HR_PORT", "8160")))
    print(f"HRPAY backend running at http://{host}:{port}")
    print(f"Database: {DB}")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
