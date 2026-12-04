#!/data/data/com.termux/files/usr/bin/bash

# LOCAL PREVIEW ONLY: authentication bypass; do not deploy publicly.
export HRPAY_PREVIEW_NO_LOGIN=1
set -euo pipefail
cd /mnt/sdcard/Projects/Attendence || exit 1

# Create private local secrets on first run; never overwrite existing credentials.
python - <<'PY'
from pathlib import Path
import secrets
path = Path('backend/.env')
path.parent.mkdir(parents=True, exist_ok=True)
values = {}
if path.exists():
    for line in path.read_text().splitlines():
        if '=' in line and not line.lstrip().startswith('#'):
            key, value = line.split('=', 1)
            values[key.strip()] = value.strip()
changed = False
for key in ('HR_ADMIN_TOKEN', 'ZAPIER_WEBHOOK_SECRET'):
    if not values.get(key) or values[key].startswith('replace-with-'):
        values[key] = secrets.token_urlsafe(48)
        changed = True
if not path.exists() or changed:
    lines = [
        '# Private HRPAY runtime secrets. Do not upload or commit this file.',
        f"HR_ADMIN_TOKEN={values['HR_ADMIN_TOKEN']}",
        f"ZAPIER_WEBHOOK_SECRET={values['ZAPIER_WEBHOOK_SECRET']}",
        f"ZAPIER_CATCH_HOOK_URL={values.get('ZAPIER_CATCH_HOOK_URL', '')}",
        f"CORS_ORIGINS={values.get('CORS_ORIGINS', '')}",
        f"HR_TIMEZONE={values.get('HR_TIMEZONE', 'Asia/Karachi')}",
    ]
    path.write_text('\n'.join(lines) + '\n')
    print('HRPAY private secrets created/updated.')
path.chmod(0o600)
Path('data').mkdir(exist_ok=True)
print('Bootstrap token location: backend/.env (HR_ADMIN_TOKEN)')
PY

exec python backend/server.py
