"""Offline unit-test configuration: random in-process keys, no connection."""
import base64
import os
import secrets

# Tests deliberately do not load an existing dotenv file or inherit production values.
for key in list(os.environ):
    if key.startswith("MAILFLOW_"):
        del os.environ[key]
os.environ.update({
    "MAILFLOW_SKIP_DOTENV": "1",
    "MAILFLOW_ENV": "test",
    "MAILFLOW_DATABASE_URL": f"postgresql+asyncpg://mailflow_demo_app:{secrets.token_hex(16)}@127.0.0.1:15440/mailflow_demo",
    "MAILFLOW_DATABASE_OWNER_URL": f"postgresql+asyncpg://mailflow_demo_owner:{secrets.token_hex(16)}@127.0.0.1:15440/mailflow_demo",
    "MAILFLOW_JWT_SECRET": secrets.token_hex(32),
    "MAILFLOW_CREDENTIAL_ENCRYPTION_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
})
