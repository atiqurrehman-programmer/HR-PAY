# HRPAY Security, Accounts and Deployment

## Authentication bootstrap

The first administrator is created once through `POST /api/v1/auth/setup`. The endpoint requires the private `HR_ADMIN_TOKEN` as `X-Bootstrap-Token`, and refuses setup after an administrator/user account already exists. The bootstrap token is not accepted as an API bearer token; it is setup-only.

The browser guides first-time setup and login. Passwords are salted and hashed with PBKDF2-HMAC-SHA256 (310,000 iterations). Successful login issues a random bearer session token that expires after 12 hours. Only a SHA-256 digest of that session token is stored in SQLite. Logout revokes the session. Password change revokes the user's existing sessions.

Do not expose `HR_ADMIN_TOKEN` or `ZAPIER_WEBHOOK_SECRET` in frontend code, source control, Google Sheets or chat. Keep `backend/.env` private and set restrictive permissions:

```bash
chmod 600 backend/.env
```

## Role enforcement

| Capability | Admin | HR | Employee |
|---|---:|---:|---:|
| View/manage all employees | Yes | Yes | No |
| View own employee profile | Yes | Yes | Yes |
| View all attendance/leaves | Yes | Yes | No |
| Submit own attendance/leave | Yes | Yes | Yes |
| Approve/reject leave | Yes | Yes | No |
| View payroll for all employees | Yes | Yes | No |
| View own payroll | Yes | Yes | Yes |
| Create employee login | Yes | Yes | No |
| Create HR login | Yes | No | No |
| Reset Employee password | Yes | Yes | No |
| Disable/enable non-admin login | Yes | No | No |
| Finalize payroll / mark paid | Yes | No | No |
| Read application snapshot / audit events | Yes | Yes | No |

Employee access is enforced by the API, not just by the UI. Employees cannot fetch another employee's profile, attendance, leave or payroll through the protected API.

## API overview

All endpoints below are under `/api/v1` unless stated otherwise.

### Public / authentication

- `GET /api/health`
- `POST /auth/setup` — one-time bootstrap, header `X-Bootstrap-Token`
- `POST /auth/login` — username/password; returns bearer session token
- `POST /auth/logout` — revoke current session
- `GET /auth/me` — current session identity
- `POST /auth/password` — change current password

### Admin / HR

- `GET, POST /snapshot` — full application snapshot sync
- `GET /employees`
- `GET /employees/{employee_id}` — employee-scoped for employee role
- `POST /employees`
- `GET /attendance`
- `POST /attendance`
- `GET, POST /leaves` — GET includes `_record_id` for HR/Admin decisions; employee rows remain scoped
- `POST /leaves/{leave_id}/decision`
- `GET /notifications` — employee-scoped for Employee; all notifications for Admin/HR
- `POST /notifications` — Admin/HR broadcast or targeted notice
- `POST /notifications/read`, `POST /notifications/read-all` — per-account read state
- `GET /audit-logs?limit=100` — Admin/HR server audit trail
- `GET /payroll?month=YYYY-MM`
- `POST /auth/accounts` — create HR or employee login; HR can create employee logins only
- `GET /auth/users`
- `POST /auth/users/{username}/reset-password` — Admin; HR may reset Employee accounts only
- `POST /auth/users/{username}/disable` — Admin only
- `POST /auth/users/{username}/enable` — Admin only; employee must be Active
- `POST /payroll/finalize` — Admin only
- `POST /payroll/mark-paid` — Admin only
- `GET /summary`, `GET /events`

### Zapier webhook endpoints

- `POST /zapier/attendance` — header `X-Webhook-Secret`
- `POST /zapier/payroll` — header `X-Webhook-Secret`, body `{ "month": "YYYY-MM" }`

### Attendance API payload

```json
{
  "employee_id": "EMP001",
  "date": "2026-12-04",
  "check_in": "08:55",
  "check_out": "17:00",
  "status": "Present"
}
```

Duplicate attendance is updated using the unique Employee ID + Date key.

### Employee leave payload

```json
{
  "employee_id": "EMP001",
  "start": "2026-12-10",
  "end": "2026-12-11",
  "type": "Annual",
  "reason": "Personal"
}
```

Employee submissions are forced to `Pending`; only Admin/HR can decide them. Leave types are restricted to Annual, Sick, Casual and Unpaid; overlapping pending/approved ranges are rejected.

## Notifications and audit history

Attendance, leave, payroll finalization/payment and HR announcements create server-side employee notifications. Employees can read and mark only their own notifications. Admin/HR can broadcast to all active employees or target one employee. Security and workflow actions are written to the server-side audit log; Admin/HR can review the latest 200 entries.

## Deployment requirements

The built-in HTTP server is intended to run behind a production HTTPS reverse proxy or managed platform ingress. Do not expose its plain HTTP port directly to the public internet.

Runtime environment variables:

- `HR_BACKUP_INTERVAL_HOURS` — automatic verified SQLite backup interval; defaults to 24 hours (minimum 1)
- `HR_BACKUP_KEEP` — number of newest automatic backups to retain; defaults to 30 (minimum 1)

- `PORT` — hosting platform's assigned port (takes precedence over `HR_PORT`)
- `HR_HOST` — default is `0.0.0.0` when `PORT` is supplied; local default is `127.0.0.1`
- `HR_DATA_DIR` — persistent directory for `hrpayroll.sqlite3`; use a durable volume
- `HR_ADMIN_TOKEN`
- `ZAPIER_WEBHOOK_SECRET`
- `CORS_ORIGINS` — comma-separated frontend origins if not same-origin
- `HR_TIMEZONE` — business timezone; defaults to `Asia/Karachi`

Start command:

```bash
python backend/server.py
```

If frontend and backend share one domain, configure the reverse proxy to route `/api/*` to the backend. If they use separate domains, set `window.HRPAY_API_BASE` before `assets/js/app.js` loads and configure `CORS_ORIGINS` to the exact frontend origin.

The SQLite file must be on persistent storage. HRPAY creates a verified SQLite backup at backend startup and then at the configured interval, retaining the newest 30 backups by default under `data/backups/` (or `$HR_DATA_DIR/backups/`). Back up the database before migrations or hosting changes. Keep the bootstrap token and webhook secret in the hosting provider's secret manager.

## External integrations still require account-owner actions

This source includes the API endpoints and a five-Zap implementation blueprint. It does not contain Google OAuth authorization, a user's Google Form/Sheet identifiers, Zapier account authorization, or a public HTTPS host. Those cannot be activated by source code alone. Complete the checklist in `AUTOMATION_SETUP.md` after deployment.
