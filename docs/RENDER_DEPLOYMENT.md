# HRPAY Render Deployment

## Deployment
1. Push the project source to a private GitHub repository.
2. Create a Render Blueprint using render.yaml.
3. Keep the persistent disk mounted at /var/data.
4. Deploy the Docker web service.
5. Check /api/health and the application homepage.

## Application mode
HRPAY_PREVIEW_NO_LOGIN=1 enables the no-login mode.
The application does not require a user sign-in.

IMPORTANT: This mode has no user authentication or access control.
Anyone who can reach the public service may be able to view, change,
or delete employee, attendance, and payroll information.
Do not use real employee or salary data on a publicly accessible
no-login deployment.

## Database
The SQLite database is stored under HR_DATA_DIR.
Render persistent disk is mounted at /var/data.
Local phone database contents are not automatically transferred.
Import or migrate local data separately if required.

## Integrations
Google authorization and Zapier webhook configuration are separate
owner setup steps. They are not automatically connected by deployment.
