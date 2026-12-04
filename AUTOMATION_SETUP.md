# HRPAY — Google Forms, Sheets & Zapier Automation Guide

## After Render goes Live

The Automation page in HRPAY is a setup guide/status screen; it does not mean Google or Zapier is already connected. The backend already contains two secret-protected Zapier endpoints:

- `POST https://YOUR-RENDER-SERVICE.onrender.com/api/v1/zapier/attendance`
- `POST https://YOUR-RENDER-SERVICE.onrender.com/api/v1/zapier/payroll`

The attendance endpoint accepts `employee_id`, `date` (`YYYY-MM-DD`), `check_in` (`HH:MM`) and `status` (`Present` or `Absent`). The payroll endpoint accepts `month` (`YYYY-MM`). Both require the HTTP header `X-Webhook-Secret` matching the `ZAPIER_WEBHOOK_SECRET` value configured in Render. Do not put that secret in the browser, source code, a public sheet, or a form.

### 1. Create the Google Sheet and Form

1. Create a Google spreadsheet named `HRPAY Automation`.
2. Create tabs named `Employees`, `Attendance`, `Leaves`, and `Payroll`.
3. Add the column headers described in the sections below. Use Employee ID as the stable employee key; do not use employee names as unique identifiers.
4. Create a Google Form named `HRPAY Employee Check-in` with these fields: Employee ID, Check-in Date, Check-in Time.
5. In the Form, open **Responses** and choose **Link to Sheets** / **Select destination for responses**, then choose the HRPAY spreadsheet or create the response sheet. Google Forms can save responses into a linked Google Sheet. Keep the form and sheet sharing permissions restricted to authorized HR staff.

Google's setup guide: https://support.google.com/docs/answer/2917686

### 2. Connect Google apps in Zapier

1. In Zapier, open **Apps** → **Add connection**.
2. Add **Google Forms** and sign in to the Google account that owns the form.
3. Add **Google Sheets** and authorize access to the HRPAY spreadsheet.
4. Create a Zap with trigger **Google Forms — New Form Response**. Select the HRPAY check-in form.
5. Test the trigger with a test response. Google Forms responses must be saved to a Google Sheet for the Zapier Google Forms integration to work.

Zapier's Google Forms setup: https://help.zapier.com/hc/en-us/articles/8495997064845-How-to-get-started-with-Google-Forms-on-Zapier

### 3. Send check-ins to HRPAY

After the Form trigger, add the following Zap steps:

1. **Formatter by Zapier**: normalize the date to `YYYY-MM-DD` and time to 24-hour `HH:MM`.
2. **Google Sheets — Lookup Spreadsheet Row**: find the Employee ID in the `Employees` tab; filter out missing/inactive employees.
3. **Google Sheets — Lookup Spreadsheet Row**: find an existing `Attendance` row by Employee ID + Date. Update that row if found; otherwise create one. This prevents duplicate daily rows.
4. **Webhooks by Zapier — POST**:
   - URL: `https://YOUR-RENDER-SERVICE.onrender.com/api/v1/zapier/attendance`
   - Payload Type: `JSON`
   - Data fields: `employee_id` = Form Employee ID; `date` = normalized date; `check_in` = normalized time; `status` = `Present`
   - Header: `X-Webhook-Secret` = the secret stored in Render.
5. Test with a non-production/test employee first. Only turn the Zap on after the backend responds successfully.

Zapier webhook POST guide: https://help.zapier.com/hc/en-us/articles/8496326446989-Send-webhooks-in-Zaps

### 4. Send monthly payroll to HRPAY

Create a second Zap with **Schedule by Zapier** as the trigger (monthly, after the payroll month closes), then add **Webhooks by Zapier — POST**:

- URL: `https://YOUR-RENDER-SERVICE.onrender.com/api/v1/zapier/payroll`
- Payload Type: `JSON`
- Data: `month` = payroll month in `YYYY-MM` format
- Header: `X-Webhook-Secret` = the same Render secret.

The endpoint calculates payroll and returns employee payroll records. Map those returned records to the `Payroll` tab only after checking the test response and confirming the employee IDs, month and totals. Do not overwrite payroll that has already been finalized or marked Paid; the backend intentionally skips those records.

### 5. Important activation checks

- Replace `YOUR-RENDER-SERVICE` with the exact live Render hostname.
- Confirm `https://YOUR-RENDER-SERVICE.onrender.com/api/health` returns a healthy response.
- In Render → service → Environment, confirm `ZAPIER_WEBHOOK_SECRET` is set. Keep its value private; enter it only in the Zapier webhook action's header field.
- `render.yaml` generates a secret value when the Blueprint is created. If you cannot view that generated value, set a new strong secret in Render Environment and redeploy before configuring Zapier.
- Test one attendance event and one payroll month using test records. Confirm no duplicate Employee ID + Date rows and verify payroll against a manual calculation.
- Webhooks by Zapier is currently listed by Zapier as available on Professional, Team and Enterprise plans, not Free. Check the current Zapier plan before building the webhook actions.
- Do not expose employee salary, CNIC, or payroll information to public Google Sheets collaborators. Keep the spreadsheet private to authorized HR staff.

Zapier plan and webhook details: https://help.zapier.com/hc/en-us/articles/8496326446989-Send-webhooks-in-Zaps

---

# HRPAY — Detailed Automation Design

## Project
Root: /mnt/sdcard/Projects/Attendence
Backend API base (current local development):
http://127.0.0.1:8160/api/v1

IMPORTANT:
- Localhost is only for local development.
- Zapier cloud cannot call 127.0.0.1.
- Before activating live Zaps, deploy the backend to a public HTTPS host.
- Never put HR_ADMIN_TOKEN or ZAPIER_WEBHOOK_SECRET in a public Google Sheet.
- No Gmail/email actions are part of this workflow.

## Employee records
Initial employee IDs:
- EMP001 — Ali
- EMP002 — Ahmed
- EMP003 — Hamza
- EMP004 — Usman
- EMP005 — Bilal

Every attendance record must be associated with an Employee ID.
The unique attendance identity is Employee ID + Date.
Invalid or unknown Employee IDs must not be written as valid attendance.

## Google Sheets structure

Create one Google spreadsheet named HRPAY Automation.

### Sheet: Employees
Columns:
Employee ID | Employee Name | Active | Shift Start | Monthly Salary | Working Days

Initial values:
EMP001 | Ali   | TRUE | 09:00 | 40000 | 26
EMP002 | Ahmed | TRUE | 09:00 | 40000 | 26
EMP003 | Hamza | TRUE | 09:00 | 40000 | 26
EMP004 | Usman | TRUE | 09:00 | 40000 | 26
EMP005 | Bilal | TRUE | 09:00 | 40000 | 26

### Sheet: Attendance
Columns:
Employee ID | Employee Name | Date | Check-in | Attendance Status |
Arrival Classification | Source | Last Updated

Use Employee ID + Date as the lookup key.
Do not append a second row for the same employee on the same date.

### Sheet: Leaves
Columns:
Employee ID | Leave Type | Start Date | End Date | Working Days | Approval Status |

Only rows with Approval Status = Approved should suppress daily absence detection.
Annual, Sick and Casual are paid leave; Unpaid is not. Keep pending/rejected requests separate.

### Sheet: Payroll
Columns:
Month | Employee ID | Employee Name | Base Salary | Present Days |
Absent Days | Late Count | Deduction Days | Total Deductions |
Net Salary | Generated At

## Attendance classification rules

Shift starts at 09:00.

- Before 09:00: Early Arrival
- 09:00–09:15: Grace Period
- 09:16–09:30: Late
- 09:31–10:00: Very Late
- After 10:00: Critical Late

Use Formatter by Zapier to normalize the date and time before comparing.
Use Paths by Zapier for the four non-early arrival bands:
1. Grace Period
2. Late
3. Very Late
4. Critical Late

Early Arrival is the default branch when check-in is earlier than 09:00.

Keep the exact classification in the Google Sheets Arrival Classification column.
Before mapping classification into the backend attendance status field, confirm the backend's accepted status values. Do not send an invented status value.

## ZAP 1 — Google Form Check-in Intake

Trigger:
Google Forms — New Form Response.

Form fields:
- Employee ID
- Check-in date
- Check-in time

Actions:
1. Formatter — normalize date to YYYY-MM-DD.
2. Formatter — normalize check-in time to 24-hour HH:MM.
3. Google Sheets — lookup Employee ID in Employees sheet.
4. Filter — continue only if employee exists and Active is TRUE.
5. Google Sheets — find the Attendance row using Employee ID + Date.
6. If found, update that row; otherwise create the row.
7. Send the attendance event to the backend only after public HTTPS deployment.

Backend attendance endpoint:
POST /api/v1/zapier/attendance

Required webhook header:
X-Webhook-Secret: <ZAPIER_WEBHOOK_SECRET>

Known payload fields:
{
  "employee_id": "EMP001",
  "date": "YYYY-MM-DD",
  "check_in": "HH:MM",
  "status": "Present"
}

Do not add unsupported fields to this payload without checking backend/server.py.

## ZAP 2 — Arrival Classification

Trigger:
Google Sheets — New or Updated Attendance Row.

Actions:
1. Formatter — normalize check-in time.
2. Paths by Zapier — evaluate arrival time:
   - Path A: 09:00–09:15 → Grace Period
   - Path B: 09:16–09:30 → Late
   - Path C: 09:31–10:00 → Very Late
   - Path D: after 10:00 → Critical Late
   - Default/early branch: before 09:00 → Early Arrival
3. Update the same Attendance row's Arrival Classification.

Avoid updating the same row if the classification already matches.
Prevent an update loop by using a field such as Source/Last Updated or a dedicated processing flag.

## ZAP 3 — Duplicate and Invalid Record Protection

Trigger:
Google Sheets — New or Updated Attendance Row.

Actions:
1. Filter — Employee ID must not be empty.
2. Lookup Employee ID in Employees sheet.
3. Filter — employee must exist and Active must be TRUE.
4. Lookup Attendance row by Employee ID + Date.
5. Update the existing row instead of creating a duplicate.
6. Invalid IDs are rejected from the valid attendance flow and should be flagged for HR review.

The backend attendance endpoint also performs an upsert. Do not create a second record for the same Employee ID + Date.

## ZAP 4 — Daily Absence Detection

Trigger:
Schedule by Zapier — every working day, after the shift cutoff.

Actions:
1. Delay by Zapier — wait until the configured daily cutoff (after 10:00).
2. Read active employees from Employees sheet.
3. For each active employee, check the Leaves sheet for an Approved leave range covering today.
4. If approved leave covers today, do not create an absence.
5. Otherwise check Attendance for today's date. If a valid attendance record exists, do not create an absence.
6. If no attendance record exists, create/update one Absent record for that employee and date.
7. Send the absence to:
   POST /api/v1/zapier/attendance
   Header: X-Webhook-Secret
   Payload:
   {
     "employee_id": "EMP001",
     "date": "YYYY-MM-DD",
     "status": "Absent"
   }

The backend protects an existing present check-in from being overwritten by a later absent event.
Configure the schedule for the organization's actual working days and holidays.
Approved leave must be considered before marking an employee absent. Do not mark approved leave as absence.

## ZAP 5 — Monthly Payroll Generation

Trigger:
Schedule by Zapier — once per month, after the month closes.

Actions:
1. Formatter — prepare month as YYYY-MM.
2. Send a POST request to:
   /api/v1/zapier/payroll
3. Header:
   X-Webhook-Secret: <ZAPIER_WEBHOOK_SECRET>
4. Use the month field only after confirming the exact request body in backend/server.py.
5. Read the generated payroll records from the protected payroll API or the supported response.
6. Update the Payroll sheet with one row per employee and month.
7. Do not send emails.

Payroll rules:
- Monthly salary: Rs. 40,000 (employee-specific salary should be used when configured).
- Working days: 26.
- Per-day salary: monthly salary / 26.
- Each absence: 1 full-day deduction.
- Every 3 late arrivals: 0.5 day deduction.
- 6 late arrivals: 1 day deduction.
- Late deductions accumulate.
- Approved paid leave is not an absence deduction.
- Unpaid leave follows the unpaid-absence rule.
- Keep employee payroll records separate.

## Required Zapier component count

- Zaps: 5
- Formatter steps: at least 2 (Zaps 1 and 2)
- Filter steps: at least 3 (Zaps 1 and 3)
- Paths: 4 (Zap 2)
- Delay by Zapier: Zap 4
- Google Forms: Zap 1 trigger
- Google Sheets: employee, attendance and payroll data store
- No Gmail/email action

## Backend endpoints currently documented in this project

- GET /api/health — public health check
- GET /api/v1/summary — bearer-token protected
- GET /api/v1/events — bearer-token protected
- GET /api/v1/employees — bearer-token protected
- GET /api/v1/employees/{id} — bearer-token protected
- GET /api/v1/attendance — bearer-token protected
- GET /api/v1/leaves — bearer-token protected (Admin/HR gets `_record_id` values for approvals; Employee sees own records)
- GET /api/v1/notifications — authenticated, employee-scoped
- GET /api/v1/audit-logs — Admin/HR only
- GET /api/v1/payroll?month=YYYY-MM — bearer-token protected
- POST /api/v1/snapshot — bearer-token protected
- POST /api/v1/zapier/attendance — webhook-secret protected
- POST /api/v1/zapier/payroll — webhook-secret protected

For protected non-Zapier endpoints, use:
Authorization: Bearer <HR_ADMIN_TOKEN>

## Live activation checklist

1. Deploy the backend to a public HTTPS host.
2. Set HR_ADMIN_TOKEN and ZAPIER_WEBHOOK_SECRET as hosting secrets.
3. Configure the production database and persistent storage.
4. Confirm /api/health is reachable over HTTPS.
5. Confirm the Zapier webhook endpoints are reachable.
6. Connect the user's Google account in Zapier.
7. Select the correct Google Form and HRPAY spreadsheet.
8. Create and test each Zap with a test employee.
9. Confirm duplicate check-ins update the existing employee/date row.
10. Confirm absent detection respects approved leave and non-working days.
11. Confirm payroll totals against manually calculated sample cases.
12. Turn on the Zaps only after the above checks pass.

## Security and employee data separation

- Do not expose the admin bearer token in browser JavaScript or Google Sheets.
- Keep webhook secret only in the Zapier webhook step's protected configuration.
- Restrict spreadsheet access to authorized HR staff.
- Employee-specific API data endpoints currently use the shared admin bearer token.
- Separate employee records do not automatically mean separate employee logins.
- Individual employee login and role-scoped access require a separate authentication implementation.
