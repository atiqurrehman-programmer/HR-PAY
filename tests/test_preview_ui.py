import pathlib
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]


class PreviewUINoLoginTests(unittest.TestCase):
    def test_login_and_user_management_ui_are_removed(self):
        html = (ROOT / "index.html").read_text()
        js = (ROOT / "assets/js/app.js").read_text()
        self.assertNotIn("hrpayAuthGate", html)
        self.assertNotIn("hrpayLoginForm", html)
        self.assertNotIn('href="#users"', html)
        self.assertNotIn('id="users"', html)
        self.assertNotIn("HRPAYCreateEmployeeAccount", js)
        self.assertNotIn("HRPAYCreateHRAccount", js)
        self.assertNotIn("HRPAYLogout", js)
        self.assertNotIn("HRPAYChangePassword", js)

    def test_add_employee_button_and_create_flow_are_enabled(self):
        html = (ROOT / "index.html").read_text()
        js = (ROOT / "assets/js/app.js").read_text()
        self.assertIn('onclick="openEmployee()">+ Add Employee</button>', html)
        self.assertIn('function nextEmployeeId()', js)
        self.assertIn('employees.push(data)', js)
        self.assertIn('onclick="openEmployee(\'${e.id}\')">Edit</button>', js)
        self.assertNotIn("Adding new employees is disabled", js)

    def test_no_login_controls_remain(self):
        html = (ROOT / "index.html").read_text()
        js = (ROOT / "assets/js/app.js").read_text()
        self.assertNotIn("hrpayAuthGate", html)
        self.assertNotIn("hrpayLoginForm", html)
        self.assertNotIn("HRPAYLogout", js)

    def test_professional_payroll_workspace_has_matching_register_columns(self):
        html = (ROOT / "index.html").read_text()
        js = (ROOT / "assets/js/app.js").read_text()
        self.assertIn('id="payGross"', html)
        self.assertIn('id="payDeductions"', html)
        self.assertIn('id="payNet"', html)
        self.assertIn('id="payEmployees"', html)
        self.assertIn("<th>Net Pay</th>", html)
        self.assertIn('colspan="10"', js)
        self.assertIn('function calculatePayroll()', js)
        self.assertIn('window.print()', html)
