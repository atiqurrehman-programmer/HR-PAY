import pathlib
import sys
import unittest

PROJECT_ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))
from backend.server import calculate_payroll  # noqa: E402


class PayrollCalculationTests(unittest.TestCase):
    def test_absence_late_paid_leave_and_adjustments_are_calculated_per_employee(self):
        snapshot = {
            "employees": [
                {"id": "EMP100", "name": "Ayesha", "salary": 26000, "status": "Active", "joining": "2025-11-01", "shift": "DAY"},
                {"id": "EMP200", "name": "Inactive", "salary": 50000, "status": "Inactive", "joining": "2025-11-01", "shift": "DAY"},
            ],
            "attendance": [
                {"id": "EMP100", "date": "2025-11-01", "in": "09:20"},
                {"id": "EMP100", "date": "2025-11-03", "in": "09:20"},
                {"id": "EMP100", "date": "2025-11-05", "in": "09:20"},
            ],
            "leaves": [
                {"id": "EMP100", "start": "2025-11-04", "end": "2025-11-04", "status": "Approved", "type": "Sick"},
            ],
            "shifts": [{"id": "DAY", "start": "09:00", "end": "17:00", "grace": 15}],
            "adjustments": {"EMP100_2025-11": {"advance": 500, "other": 300, "tax": 200, "bonus": 1000, "overtime": 2, "rate": 100}},
            "settings": {"workingDays": 26, "grace": 15, "very": "09:31", "critical": "10:01"},
            "workingDays": [1, 2, 3, 4, 5, 6],
        }
        result = calculate_payroll(snapshot, "2025-11")
        self.assertEqual(len(result["employees"]), 1)
        row = result["employees"][0]
        self.assertEqual(row["scheduled_days"], 25)
        self.assertEqual(row["present_days"], 3)
        self.assertEqual(row["paid_leave_days"], 1)
        self.assertEqual(row["absent_days"], 21)
        self.assertEqual(row["late_count"], 3)
        self.assertEqual(row["late_deduction_days"], 0.5)
        self.assertEqual(row["deduction"], 22500)
        self.assertEqual(row["bonus"], 1000)
        self.assertEqual(row["overtime"], 200)
        self.assertEqual(row["net_salary"], 4700)

    def test_unpaid_leave_counts_as_absence_and_joining_date_limits_schedule(self):
        snapshot = {
            "employees": [{"id": "EMP300", "name": "Bilal", "salary": 26000, "status": "Active", "joining": "2025-11-03", "shift": "DAY"}],
            "attendance": [],
            "leaves": [{"id": "EMP300", "start": "2025-11-04", "end": "2025-11-04", "status": "Approved", "type": "Unpaid"}],
            "shifts": [{"id": "DAY", "start": "09:00", "end": "17:00", "grace": 15}],
            "adjustments": {}, "settings": {"workingDays": 26}, "workingDays": [1, 2, 3, 4, 5, 6],
        }
        row = calculate_payroll(snapshot, "2025-11")["employees"][0]
        self.assertEqual(row["scheduled_days"], 24)
        self.assertEqual(row["paid_leave_days"], 0)
        self.assertEqual(row["absent_days"], 24)
        self.assertEqual(row["deduction"], 24000)
        self.assertEqual(row["net_salary"], 2000)


if __name__ == "__main__":
    unittest.main()
