#!/bin/sh
set -eu
: "${MAILFLOW_DEMO_APP_PASSWORD:?Demo app password is required}"
psql -v ON_ERROR_STOP=1 --username mailflow_demo_owner --dbname mailflow_demo <<'SQL'
\getenv app_password MAILFLOW_DEMO_APP_PASSWORD
CREATE ROLE mailflow_demo_app LOGIN PASSWORD :'app_password' NOBYPASSRLS;
GRANT CONNECT ON DATABASE mailflow_demo TO mailflow_demo_app;
GRANT USAGE ON SCHEMA public TO mailflow_demo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE mailflow_demo_owner IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO mailflow_demo_app;
ALTER DEFAULT PRIVILEGES FOR ROLE mailflow_demo_owner IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO mailflow_demo_app;
SQL
