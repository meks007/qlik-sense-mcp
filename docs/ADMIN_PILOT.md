# Qlik MCP Admin pilot

The admin runs as a separate internal HTTPS service. It manages curated app guidance and issues Qlik JWTs. It does not expose a route on the MCP endpoint. There is one environment-configured admin login, no SSO or user management, and no Qlik user verification during issuance. The admin controls the requested Qlik user ID and directory, as with the CLI. Anyone with this admin login can issue a token for any identity trusted by the configured JWT virtual proxy; restrict access accordingly.

## MariaDB and service setup

1. Install the project and `pip install -r requirements-admin.txt` in the admin and catalog-enabled MCP environments. Run `admin/migrations/001_initial.sql` once in a dedicated database as a migration account. Keep the view definer account valid. Give the admin `SELECT` on the catalog and registry tables, `INSERT` on the catalog, registry and audit tables, and `UPDATE` on the catalog table. Give MCP `SELECT` only on `mcp_published_catalog`; reserve `mcp_token_admission` grants for the enforcement milestone. Do not mount the signing key or set admin login variables in MCP.
2. In each service set `QLIK_ADMIN_DB_USER`, `QLIK_ADMIN_DB_PASSWORD`, `QLIK_ADMIN_DB_NAME`, and the same `QLIK_CATALOG_DEPLOYMENT` (defaults to `default`). Use distinct DB users. Set `QLIK_ADMIN_DB_SOCKET` for a mounted local MariaDB socket, or set `QLIK_ADMIN_DB_HOST` and optionally `QLIK_ADMIN_DB_PORT` (default `3306`). For TCP, configure verified MariaDB TLS; use `QLIK_ADMIN_DB_CA` if the private CA is not in the host trust store, and enforce TLS on the database accounts. Match the database service name to the certificate. No new database container is required.
3. Set `ADMIN_ORIGIN` to the external HTTPS origin, for example `https://qlik-admin.example.internal`, and set `ADMIN_USERNAME` and `ADMIN_PASSWORD_HASH`. On a secure admin machine, generate the hash interactively (no password in shell arguments):

   ```sh
   python -c 'from getpass import getpass; from secrets import token_bytes; from qlik_sense_mcp_server.web_admin import password_hash; s=token_bytes(16); print(s.hex()+":"+password_hash(getpass(),s).hex())'
   ```

4. Mount the **existing Qlik-trusted RSA private key** read-only into the admin service and set `ADMIN_SIGNING_KEY_FILE`. Match the virtual proxy claim names using `ADMIN_JWT_USER_ID_CLAIM` and `ADMIN_JWT_USER_DIR_CLAIM` if they differ from `userId` and `userDirectory`. Set `ADMIN_JWT_ISSUER` and `ADMIN_JWT_AUDIENCE` if your current issuance uses them. `ADMIN_MAX_TOKEN_DAYS` defaults to 90; choose the shortest useful lifetime for the pilot.
5. Run `python -m qlik_sense_mcp_server.web_admin` as a single process behind an internal HTTPS reverse proxy. It defaults to `127.0.0.1:8001`; use `ADMIN_HOST` and `ADMIN_PORT` to adjust the binding if needed. Do not publish the backend port directly. Restrict network access, cap request bodies and upload time at the proxy, and disable request/response body logging. Login sessions are process-local and are lost on restart.

## Pilot checklist

- Sign in, enter a published Qlik app GUID, add business aliases and guidance, and publish. Verify that clearing the publish checkbox withdraws the recommendation.
- Set `QLIK_MCP_CATALOG_ENABLED=true` only on the incoming-JWT MCP deployment. Restart and reconnect the MCP client so it picks up `explain_apps`. Tell the assistant: `For a business question without a known Qlik app, call explain_apps first when available. Use regular discovery if it gives no useful match.` Known app IDs retain the existing path.
- Check that an app is recommended for a Qlik caller who can see it and that its ID, name and guidance are absent for a caller who cannot. Do this with two real Qlik identities before making the catalog available outside the pilot. Verify legacy discovery on a miss. Metadata sync is not included.
- Issue a short-lived JWT for a test identity. Copy the one-time output, hand it off securely, and send it as the bearer to the MCP client. Confirm that Qlik evaluates the intended identity, that the UI shows the signed UTC expiry, and that the raw JWT is not retrievable from the registry or logs. Configure the Qlik JWT virtual proxy so analysts cannot reach it directly and bypass future MCP controls.
- Run `python -m unittest discover -s tests -p test_admin_pilot.py -v` with the project runtime installed. These checks do not replace the live Qlik and MariaDB pilot.

**Not enabled yet:** renewals, early revocation, closing warm workers on revocation, or registered-token-only admission. During the pilot the incoming gateway still applies its existing Qlik authentication and signed expiry rules; the new registry records issuance but is not yet a gateway admission policy. Do not use the pilot for tokens that require early revocation.
