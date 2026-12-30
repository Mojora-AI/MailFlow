"""Create new local demo credentials, never print the values or overwrite a file."""
from pathlib import Path
import base64
import os
import secrets

root = Path(__file__).resolve().parents[1]
path = root / ".env"
owner = secrets.token_hex(24)
app = secrets.token_hex(24)
payload = {
    "MAILFLOW_ENV": "development",
    "MAILFLOW_MICROSOFT_MODE": "mock",
    "MAILFLOW_DEMO_OWNER_PASSWORD": owner,
    "MAILFLOW_DEMO_APP_PASSWORD": app,
    "MAILFLOW_DATABASE_URL": f"postgresql+asyncpg://mailflow_demo_app:{app}@127.0.0.1:15440/mailflow_demo",
    "MAILFLOW_DATABASE_OWNER_URL": f"postgresql+asyncpg://mailflow_demo_owner:{owner}@127.0.0.1:15440/mailflow_demo",
    "MAILFLOW_JWT_SECRET": secrets.token_hex(32),
    "MAILFLOW_CREDENTIAL_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "MAILFLOW_SEED_PASSWORD": secrets.token_hex(20),
}
with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
    for key, value in payload.items():
        f.write(f"{key}={value}\n")
print("Created the private demo .env. Keep its credentials on this computer.")
