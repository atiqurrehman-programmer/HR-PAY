import json
import pathlib
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from http.server import ThreadingHTTPServer

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from backend import server as app  # noqa: E402


class HRPAYBackendWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = pathlib.Path(self.temp.name)
        (root / "data").mkdir()
        (root / "backend").mkdir()
        (root / "assets" / "js").mkdir(parents=True)
        (root / "index.html").write_text("<!doctype html><title>HRPAY test</title>")
        (root / "assets" / "js" / "app.js").write_text("window.HRPAY_TEST = true;")
        self.original = (app.ROOT, app.DB, app.ENV, app.CONFIG)
        app.ROOT = root
        app.DB = root / "data" / "test.sqlite3"
        app.ENV = root / "backend" / ".env"
        app.CONFIG = {
            "HR_ADMIN_TOKEN": "test-bootstrap-token",
            "ZAPIER_WEBHOOK_SECRET": "test-zapier-secret",
            "HR_TIMEZONE": "Asia/Karachi",
        }
        app.initialize()
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), app.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.http.server_port}/api/v1"

    def tearDown(self):
        self.http.shutdown()
        self.http.server_close()
        app.ROOT, app.DB, app.ENV, app.CONFIG = self.original
        self.temp.cleanup()

    def request(self, path, method="GET", body=None, headers=None):
        data = None if body is None else json.dumps(body).encode()
        request_headers = {"Content-Type": "application/json"}
        request_headers.update(headers or {})
        req = urllib.request.Request(
            self.base + path, data=data, headers=request_headers, method=method
        )
        try:
            with urllib.request.urlopen(req) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read() or b"{}")

    def test_same_origin_frontend_static_delivery_and_path_guard(self):
        origin = self.base.rsplit("/api/v1", 1)[0]
        with urllib.request.urlopen(origin + "/") as response:
            self.assertEqual(response.status, 200)
            self.assertIn("text/html", response.headers.get("Content-Type", ""))
            self.assertIn(b"HRPAY test", response.read())
        with urllib.request.urlopen(origin + "/assets/js/app.js") as response:
            self.assertEqual(response.status, 200)
            self.assertIn(b"HRPAY_TEST", response.read())
        preflight = urllib.request.Request(
            origin + "/api/v1/auth/setup", method="OPTIONS",
            headers={"Origin":"http://localhost:8158", "Access-Control-Request-Headers":"content-type,x-bootstrap-token"},
        )
        with urllib.request.urlopen(preflight) as response:
            self.assertEqual(response.status, 204)
            self.assertIn("X-Bootstrap-Token", response.headers.get("Access-Control-Allow-Headers", ""))
        request = urllib.request.Request(origin + "/%2e%2e/backend/.env")
        try:
            urllib.request.urlopen(request)
            self.fail("Path traversal must not expose private files")
        except urllib.error.HTTPError as error:
            self.assertEqual(error.code, 404)

    def test_invalid_snapshot_is_rejected_without_partial_database_commit(self):
        status, _ = self.request(
            "/auth/setup", "POST",
            {"username": "admin", "password": "AdminPassword!2026"},
            {"X-Bootstrap-Token": "test-bootstrap-token"},
        )
        self.assertEqual(status, 201)
        _, login = self.request("/auth/login", "POST", {"username": "admin", "password": "AdminPassword!2026"})
        admin = {"Authorization": "Bearer " + login["access_token"]}
        valid = {"employees": [{"id": "EMP100", "name": "Existing", "salary": 50000, "status": "Active"}],
                 "attendance": [], "leaves": [], "settings": {}, "adjustments": {}}
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": valid}, admin)[0], 200)
        invalid = {"employees": [{"id": "EMP100", "name": "Corrupted", "salary": "not-a-number", "status": "Active"}],
                   "attendance": [], "leaves": [], "settings": {}, "adjustments": {}}
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": invalid}, admin)[0], 422)
        with app.connect() as db:
            employee = db.execute("SELECT name,salary FROM employees WHERE id='EMP100'").fetchone()
            stored = json.loads(db.execute("SELECT value FROM system_settings WHERE key='frontend_snapshot'").fetchone()["value"])
        self.assertEqual((employee["name"], employee["salary"]), ("Existing", 50000))
        self.assertEqual(stored["employees"][0]["name"], "Existing")
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": {"employees": "not-an-array"}}, admin)[0], 422)

    def test_secure_employee_and_hr_workflows(self):
        today = app.business_datetime().date()
        today_text = today.isoformat()
        month = today.strftime("%Y-%m")
        next_day = (today + timedelta(days=2)).isoformat()
        end_day = (today + timedelta(days=3)).isoformat()

        status, setup = self.request(
            "/auth/setup", "POST",
            {"username": "admin", "password": "AdminPassword!2026"},
            {"X-Bootstrap-Token": "test-bootstrap-token"},
        )
        self.assertEqual(status, 201, setup)
        # The bootstrap token is setup-only and must never act as an API session.
        self.assertEqual(self.request("/summary", headers={"Authorization": "Bearer test-bootstrap-token"})[0], 401)
        status, login = self.request(
            "/auth/login", "POST",
            {"username": "admin", "password": "AdminPassword!2026"},
        )
        self.assertEqual(status, 200)
        admin = {"Authorization": "Bearer " + login["access_token"]}

        snapshot = {
            "employees": [
                {"id": "EMP001", "name": "Ali", "salary": 40000, "status": "Active", "leaveBalance": 14},
                {"id": "EMP002", "name": "Ahmed", "salary": 40000, "status": "Active", "leaveBalance": 14},
            ],
            "attendance": [], "leaves": [],
            "shifts": [{"id": "SHIFT01", "start": "09:00", "end": "17:00", "grace": 15}],
            "adjustments": {}, "users": [], "notifications": [], "activities": [],
            "settings": {"workingDays": 26, "grace": 15},
            "workingDays": [0, 1, 2, 3, 4, 5, 6],
        }
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": snapshot}, admin)[0], 200)

        self.assertEqual(self.request(
            "/auth/accounts", "POST",
            {"username": "ali", "password": "EmployeePassword!2026", "role": "Employee", "employee_id": "EMP001"},
            admin,
        )[0], 201)
        status, employee_login = self.request(
            "/auth/login", "POST",
            {"username": "ali", "password": "EmployeePassword!2026"},
        )
        self.assertEqual(status, 200)
        employee = {"Authorization": "Bearer " + employee_login["access_token"]}

        self.assertEqual(self.request("/notifications", "POST", {"employee_id":"EMP001","message":"Welcome Ali"}, admin)[0], 201)
        self.assertEqual(self.request("/notifications", "POST", {"employee_id":"EMP002","message":"Private Ahmed notice"}, admin)[0], 201)
        own_notices = self.request("/notifications", headers=employee)[1]
        self.assertEqual(len(own_notices), 1)
        self.assertEqual(own_notices[0]["message"], "Welcome Ali")
        # Admin's read state must not change the employee's personal read state.
        self.assertEqual(self.request("/notifications/read", "POST", {"id":own_notices[0]["id"]}, admin)[0], 200)
        self.assertIsNone(self.request("/notifications", headers=employee)[1][0]["read_at"])
        self.assertEqual(self.request("/notifications/read", "POST", {"id":own_notices[0]["id"]+1}, employee)[0], 404)
        self.assertEqual(self.request("/notifications/read", "POST", {"id":own_notices[0]["id"]}, employee)[0], 200)
        self.assertIsNotNone(self.request("/notifications", headers=employee)[1][0]["read_at"])
        self.assertEqual(self.request("/audit-logs", headers=employee)[0], 403)
        self.assertEqual(self.request("/audit-logs", headers=admin)[0], 200)

        self.assertEqual(self.request("/auth/accounts", "POST", {"username":"ali2","password":"EmployeePassword!2026","role":"Employee","employee_id":"EMP001"}, admin)[0], 409)
        self.assertEqual(self.request("/employees/EMP001", headers=employee)[0], 200)
        self.assertEqual(self.request("/employees/EMP002", headers=employee)[0], 403)
        self.assertEqual(self.request("/snapshot", headers=employee)[0], 403)
        self.assertEqual(self.request("/summary", headers=employee)[0], 403)
        self.assertEqual(self.request("/notifications", "POST", {"employee_id":"ALL","message":"Unauthorized"}, employee)[0], 403)

        # Classification labels are not attendance statuses in the API contract.
        self.assertEqual(self.request(
            "/zapier/attendance", "POST",
            {"employee_id": "EMP002", "date": today_text, "check_in": "09:25", "status": "Late"},
            {"X-Webhook-Secret": "test-zapier-secret"},
        )[0], 422)

        # Zapier absent records are normalized and do not overwrite present check-ins.
        self.assertEqual(self.request(
            "/zapier/attendance", "POST",
            {"employee_id": "EMP002", "date": today_text, "status": "Absent"},
            {"X-Webhook-Secret": "test-zapier-secret"},
        )[0], 200)
        absent = self.request("/attendance?employee_id=EMP002", headers=admin)[1][0]
        self.assertEqual((absent["id"], absent["status"]), ("EMP002", "Absent"))

        # Employee self-service timestamps are server generated and cannot be backdated.
        self.assertEqual(self.request(
            "/attendance", "POST",
            {"employee_id": "EMP001", "date": today_text, "check_in": "08:55", "status": "Present"},
            employee,
        )[0], 200)
        self.assertEqual(self.request(
            "/attendance", "POST",
            {"employee_id": "EMP001", "date": today_text, "check_in": "08:56", "status": "Present"},
            employee,
        )[0], 409)
        with app.connect() as db:
            db.execute(
                "UPDATE attendance SET check_in='06:00' WHERE employee_id='EMP001' AND work_date=?",
                (today_text,),
            )
        self.assertEqual(self.request(
            "/attendance", "POST",
            {"employee_id": "EMP001", "date": today_text, "check_out": "17:00", "status": "Present"},
            employee,
        )[0], 200)
        self.assertEqual(self.request(
            "/attendance", "POST",
            {"employee_id": "EMP001", "date": today_text, "check_out": "17:05", "status": "Present"},
            employee,
        )[0], 409)
        self.assertEqual(self.request(
            "/zapier/attendance", "POST",
            {"employee_id": "EMP001", "date": today_text, "status": "Absent"},
            {"X-Webhook-Secret": "test-zapier-secret"},
        )[0], 200)
        own_attendance = self.request("/attendance", headers=employee)[1][0]
        self.assertEqual(own_attendance["in"], "06:00")

        status, leave = self.request(
            "/leaves", "POST",
            {"employee_id": "EMP001", "start": next_day, "end": end_day, "type": "Annual", "reason": "Personal"},
            employee,
        )
        self.assertEqual(status, 201, leave)
        self.assertEqual(self.request(
            "/leaves", "POST",
            {"employee_id": "EMP001", "start": next_day, "end": end_day, "type": "Annual", "reason": "Duplicate"},
            employee,
        )[0], 409)
        overlap_day = (today + timedelta(days=3)).isoformat()
        self.assertEqual(self.request(
            "/leaves", "POST",
            {"employee_id": "EMP001", "start": overlap_day, "end": end_day, "type": "Annual", "reason": "Overlapping dates"},
            employee,
        )[0], 409)
        with app.connect() as db:
            leave_id = db.execute("SELECT id FROM leaves WHERE employee_id='EMP001'").fetchone()["id"]
        # A full frontend snapshot sync must preserve leave record IDs.
        current_snapshot = self.request("/snapshot", headers=admin)[1]["snapshot"]
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot":current_snapshot}, admin)[0], 200)
        self.assertEqual(self.request("/leaves", headers=admin)[1][0]["_record_id"], leave_id)
        self.assertEqual(self.request(f"/leaves/{leave_id}/decision", "POST", {"status": "Approved"}, admin)[0], 200)
        self.assertEqual(self.request(f"/leaves/{leave_id}/decision", "POST", {"status": "Approved"}, admin)[0], 409)
        employee_notices = self.request("/notifications", headers=employee)[1]
        self.assertTrue(any("was approved" in item["message"] for item in employee_notices))
        snap = self.request("/snapshot", headers=admin)[1]["snapshot"]
        self.assertTrue(any(x["id"] == "EMP001" and x["status"] == "Approved" for x in snap["leaves"]))

        payroll = self.request(f"/payroll?month={month}", headers=employee)
        self.assertEqual(payroll[0], 200)
        self.assertEqual(payroll[1]["employees"][0]["present_days"], 1)

        # HR can create employee accounts, but cannot create HR accounts or finalize payroll.
        self.assertEqual(self.request(
            "/auth/accounts", "POST", {"username": "hrlead", "password": "HRPassword!2026", "role": "HR"}, admin
        )[0], 201)
        _, hr_login = self.request("/auth/login", "POST", {"username": "hrlead", "password": "HRPassword!2026"})
        hr = {"Authorization": "Bearer " + hr_login["access_token"]}
        self.assertEqual(self.request(
            "/auth/accounts", "POST", {"username": "hr2", "password": "HRPassword!2026", "role": "HR"}, hr
        )[0], 403)
        self.assertEqual(self.request("/payroll/finalize", "POST", {"month": month}, hr)[0], 403)

        self.assertEqual(self.request("/payroll/finalize", "POST", {"month": month}, admin)[0], 200)
        before = self.request(f"/payroll?month={month}", headers=admin)[1]["employees"]
        ali_final = next(x for x in before if x["employee_id"] == "EMP001")
        self.assertEqual(ali_final["payroll_status"], "Finalized")
        self.assertEqual(self.request(
            "/payroll/mark-paid", "POST",
            {"employee_id": "EMP001", "month": month, "payment_reference": "TEST-001"}, admin,
        )[0], 200)

        snapshot["employees"][0]["salary"] = 45000
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": snapshot}, admin)[0], 200)
        self.assertEqual(self.request(
            "/zapier/payroll", "POST", {"month": month},
            {"X-Webhook-Secret": "test-zapier-secret"},
        )[0], 200)
        locked = next(x for x in self.request(f"/payroll?month={month}", headers=admin)[1]["employees"] if x["employee_id"] == "EMP001")
        self.assertEqual((locked["basic_salary"], locked["payroll_status"]), (40000, "Paid"))

        reset_status, reset = self.request("/auth/users/ali/reset-password", "POST", {}, admin)
        self.assertEqual(reset_status, 200)
        self.assertEqual(self.request("/auth/me", headers=employee)[0], 401)
        _, fresh_login = self.request("/auth/login", "POST", {"username": "ali", "password": reset["temporary_password"]})
        fresh_employee = {"Authorization": "Bearer " + fresh_login["access_token"]}
        self.assertEqual(self.request("/auth/users/ali/disable", "POST", {}, admin)[0], 200)
        self.assertEqual(self.request("/auth/me", headers=fresh_employee)[0], 401)
        self.assertEqual(self.request("/auth/users/ali/enable", "POST", {}, admin)[0], 200)
        _, enabled_login = self.request("/auth/login", "POST", {"username": "ali", "password": reset["temporary_password"]})
        self.assertEqual(self.request("/auth/me", headers={"Authorization": "Bearer " + enabled_login["access_token"]})[0], 200)
        snapshot["employees"][0]["status"] = "Inactive"
        self.assertEqual(self.request("/snapshot", "POST", {"snapshot": snapshot}, admin)[0], 200)
        self.assertEqual(self.request("/auth/login", "POST", {"username": "ali", "password": reset["temporary_password"]})[0], 401)


if __name__ == "__main__":
    unittest.main()
