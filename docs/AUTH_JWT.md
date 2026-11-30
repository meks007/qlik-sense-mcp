# JWT authentication for qlik-sense-mcp

A Qlik JWT identifies one analyst. Qlik applies that identity's security rules, stream access, and Section Access. The analyst receives a bearer token, not a certificate, signing key, or service account password.

| Deployment | Client configuration |
|---|---|
| **Hosted incoming-JWT gateway** | The MCP HTTPS URL and `Authorization: Bearer <Qlik JWT>` on every MCP request. See [INCOMING_JWT.md](INCOMING_JWT.md). |
| **Local legacy server** | `QLIK_SERVER_URL` and `QLIK_JWT_TOKEN` in the environment of the server launched by the client. See [Part 2](#part-2--what-the-analyst-does). |

The hosted gateway does not sign tokens. Issue them using the separate internal Qlik MCP Admin GUI or the CLI. Keep the signing key out of the gateway. Legacy certificate and form authentication are unchanged.

## Part 1 — What the admin does once

### 1.1 Generate the signing keys

Skip generation if you already have the private key for the certificate your Qlik JWT virtual proxy trusts. For a new proxy or key replacement, run on an admin-controlled machine:

```bash
python tools/qlik_jwt_admin.py init-keys --out ./jwt_keys
```

| File | Purpose | Where it belongs |
|---|---|---|
| `jwt_private.pem` | RSA signing key | Admin-controlled signing environment only. Mount it read-only in the admin GUI container; never copy it to analysts or the MCP gateway. |
| `jwt_public.pem` | Public key | Informational; not sensitive. |
| `jwt_cert.pem` | Self-signed X.509 certificate with the public key | Qlik Management Console (QMC). |

Anyone who obtains the private key can sign for any identity trusted by this virtual proxy until its trust configuration is changed. Protect the file and backups.

### 1.2 Create a JWT virtual proxy in QMC

Open `https://<your-qlik-host>/qmc` → **Configure system** → **Virtual proxies** → **Create new**. Configure:

| Field | Value or guidance |
|---|---|
| **Description** | `JWT for qlik-sense-mcp` or another descriptive label. |
| **Prefix** | `jwt` is recommended. It must match the path in `QLIK_SERVER_URL`. |
| **Session cookie header name** | `X-Qlik-Session-jwt` is recommended. Use a unique `X-Qlik-Session*` name; MCP auto-detects it from `Set-Cookie`. |
| **Authentication method** | `JWT`. |
| **JWT certificate** | Paste the full `jwt_cert.pem`, including the PEM boundary lines. |
| **JWT attribute for user ID** | `userId` by default. If changed, match `ADMIN_JWT_USER_ID_CLAIM` in the GUI or `--user-id-claim` in the CLI. |
| **JWT attribute for user directory** | `userDirectory` by default. If changed, match `ADMIN_JWT_USER_DIR_CLAIM` or `--user-dir-claim`. |
| **Load balancing nodes** | Select the Engine node, usually Central. |
| **Advanced → Host allow list** | Add the exact Qlik hostname used in `QLIK_SERVER_URL`. Use the hostname only: no scheme, port, or IP address. This is not the MCP or admin hostname. |
| **Link** | Link the virtual proxy to every Proxy service whose hostname is used and **also to the Central Proxy**. In a multi-node deployment, omitting Central can cause HTTP 400 even on another linked node. |

Save and allow the proxy time to restart. For hosted MCP, restrict network access to this JWT virtual proxy to the gateway path where supported; leave the organization's normal Qlik login unchanged.

### 1.3 Issue a token for an analyst

#### Issue with the admin GUI (pilot)

1. Deploy the separate internal HTTPS admin service using the [Admin Pilot guide](ADMIN_PILOT.md) or the [Docker guide](DOCKER.md#optional-run-the-admin-gui-and-catalog-in-docker). Use the existing MariaDB instance and the same Qlik-trusted signing key you used with the CLI. The GUI is not a page on `/mcp`.
2. Open the **admin HTTPS hostname** and sign in with the deployment's configured admin credentials.
3. Under **Tokens → Issue a Qlik JWT**, enter the **Qlik user ID** and **Qlik user directory** exactly as Qlik expects them (for example `ivanov` and `COMPANY`). Choose an expiration date and time in **UTC**, within `ADMIN_MAX_TOKEN_DAYS` (default: 90 days). Use the shortest practical lifetime, especially in the pilot.
4. Check the identity, tick the confirmation box, and select **Issue token**. The GUI does **not** query Qlik or a directory to verify the identity; as with the CLI, the admin is responsible for this check.
5. Copy the JWT from the confirmation screen and hand it off through an approved secret-sharing channel. The raw JWT is displayed once and cannot be retrieved from the admin UI. MariaDB stores a fingerprint, identity, signed expiry and audit metadata, not the JWT or private key. The **Recent tokens** list shows the signed expiry.
6. For hosted MCP, give the analyst the MCP URL and instructions for setting the bearer header. Do not send the admin URL or Qlik signing key.

**Pilot limit:** The issuance registry records what was issued. It does not control MCP admission yet and the GUI does not support renewal or early revocation. A fresh issuance creates a separate token; it does not invalidate the old one. Use only short-lived pilot tokens you can safely leave valid until expiry.

#### Issue with the CLI

```bash
python tools/qlik_jwt_admin.py issue-token \
    --key ./jwt_keys/jwt_private.pem \
    --user-id ivanov \
    --user-directory COMPANY
```

The defaults are `--days 90`, `--user-id-claim userId`, and `--user-dir-claim userDirectory`. User ID and directory must match Qlik values (often AD `sAMAccountName` and the domain short name). Override `--days` to set the lifetime and prefer the shortest practical one. Longer-lived service credentials (for example `--days 365`) increase the exposure window. The CLI outputs the raw token and a legacy environment example; `--quiet` outputs only the token for scripting. Protect stdout, shell scrollback and command output. CLI issuance does not create an entry in the pilot GUI registry.

### 1.4 Revocation

A signed JWT's `exp` cannot be edited. Issue a new JWT and update the client if the token must be replaced. In hosted mode, reconnect to establish a new MCP session. A new token does not revoke the previous token. The pilot has no individual MCP revocation or registered-token-only admission.

For user offboarding, follow your Qlik or directory procedure to disable or remove access. For signing-key compromise, rotate the key and replace the old certificate in the JWT virtual proxy, then reissue tokens to authorized users. Do not assume either action immediately closes an already established session: Qlik may detect a permission change at session rejection or the next bootstrap. Coordinate incident response with the Qlik administrator. See [incoming session isolation](INCOMING_JWT.md#authentication-and-isolation).

## Part 2 — What the analyst does

### 2.1 Hosted gateway

Point the client at the **MCP** HTTPS URL, not the admin hostname or the Qlik virtual proxy. Configure Streamable HTTP to send `Authorization: Bearer <Qlik JWT>` on every GET, POST and DELETE. Keep the token out of prompts and tool arguments. A hosted client does not need `QLIK_SERVER_URL` or a local server process. See [INCOMING_JWT.md](INCOMING_JWT.md).

### 2.2 Configure Cursor / Claude Code for a local legacy server

See [installation.md](installation.md) for installation paths. Example `.cursor/mcp.json` or equivalent:

```json
{
  "mcpServers": {
    "qlik": {
      "command": "uvx",
      "args": ["qlik-sense-mcp-server", "--stdio"],
      "env": {
        "QLIK_SERVER_URL": "https://qlik.company.com/jwt",
        "QLIK_JWT_TOKEN": "<Qlik JWT>"
      }
    }
  }
}
```

`--stdio` is required when the client spawns the process to talk over stdio. Without it, the process defaults to Streamable HTTP; see [client configuration](configuration.md#mcp-client-configuration). `uvx` is part of [uv](https://docs.astral.sh/uv/). Restart the client after configuration. `QLIK_SERVER_URL` is the Qlik URL with the virtual-proxy prefix, and `QLIK_JWT_TOKEN` is the bearer secret. Use `https` (and therefore `wss`); plaintext HTTP exposes the token and session cookie. JWT mode is selected automatically in legacy mode when `QLIK_JWT_TOKEN` is set.

### 2.3 Optional overrides

| Variable | Purpose | Default |
|---|---|---|
| `QLIK_VERIFY_SSL` | Set to `true` to verify Qlik TLS in production. | `false` |
| `QLIK_CA_CERT_PATH` | Corporate CA bundle for Qlik TLS. | unset |

### 2.4 Session limit — run ONE session per token

The Qlik deployment tested allowed five concurrent proxy sessions per user identity. The `/qps/csrftoken` bootstrap consumes a session before Engine opens a socket; sockets sharing the cookie don't create additional proxy sessions. Repeated restarts or token rotations can hit the limit even if no Engine sockets remain. Reuse a long-lived server process instead of running the same local configuration in multiple editors. Do not share a token between people. If the limit is reached, wait for idle expiry or coordinate with the Qlik administrator. The gateway also reuses sessions per exact token; see [INCOMING_JWT.md](INCOMING_JWT.md#authentication-and-isolation).

## How it works under the hood

The MCP sends `GET https://<host>/<vp_prefix>/qps/csrftoken` with the signed bearer. Qlik validates it against the configured certificate, creates a proxy session, and returns a `Set-Cookie` session header and `qlik-csrf-token`. Later QRS HTTP calls carry the session cookie and CSRF header. The Engine WebSocket upgrade carries the cookie, the CSRF token as both a header and `?qlik-csrf-token=<value>`, and the Qlik Origin. It does not carry the bearer; Qlik November 2024+ rejects that on the upgrade with CSWSH protection. The query parameter is needed on affected versions; a header alone can still produce 403. The server refreshes expired sessions according to the selected mode.

## Troubleshooting

### `csrftoken returned 401 — JWT rejected by the virtual proxy`

Check signed expiry, synchronized clocks, exact case-sensitive identity claim names, the JWT certificate in QMC and the identity entered at issuance. Both issuers backdate `iat` by 30 seconds for small clock differences. If a GUI-issued JWT fails, confirm that the mounted RSA key matches the QMC certificate and check the user ID and directory in the registry. The GUI does not verify the identity at issuance.

### `QLIK_JWT_TOKEN expired on ...` / `is not a valid JWT` / `is damaged`

Check the token shape, `exp` and `nbf`. If expired, issue a replacement, update the client's environment value or bearer header, and reconnect. Do not paste the token into chat or public token decoders.

### `csrftoken returned 400 — the virtual proxy did not accept QLIK_JWT_TOKEN`

Check the signing key, QMC certificate and claims. If these match, check the Central Proxy link.

### `csrftoken returned 400 — VP is not linked to Central Proxy`

A large Qlik error page reading “The http request header is incorrect” can indicate a missing Central Proxy link. In QMC, use **Proxies → Central → Associated items → Virtual proxies → Link**, in addition to the node-specific links.

### `csrftoken returned 403 — VP refused the request`

Check the Qlik virtual proxy's **Advanced → Host allow list** against the exact hostname in `QLIK_SERVER_URL`, without scheme, port or IP address.

### WebSocket fails with `Handshake status 403 Forbidden`

The built-in client sends the required CSRF query parameter as well as the header. Check the Central Proxy link and the Qlik Host allow list and Origin configuration.

### `JWT mode requires a virtual proxy prefix in QLIK_SERVER_URL`

Use a URL containing the prefix, such as `https://qlik.company.com/jwt`.

### The admin GUI refuses a form submission

Open the admin HTTPS hostname directly and check that `ADMIN_ORIGIN` matches that exact origin, without a path. Ensure the proxy preserves the browser's `Origin` header. If issuance is unavailable, check the MariaDB grants, TLS or socket settings, and the admin-only key mount. Never enable body logging to debug issuance. For Qlik bootstrap debugging, prefer focused status logs and do not capture Authorization, session cookies or CSRF values.

## Security notes

- Treat issued JWTs like passwords. Anyone holding one can act as the Qlik identity it names while it is accepted. Do not put it in Git, a prompt, or an unsecured ticket.
- Secure the admin password and signing key. A person with access to the GUI can issue for any Qlik identity the JWT virtual proxy trusts. Use separate virtual proxies and signing keys for separate trust domains.
- Prefer dedicated HTTPS endpoints and verified upstream TLS. Follow the [Docker guide](DOCKER.md) for key mounts, proxy isolation and handling secrets outside the image.

## Related

- [Admin pilot deployment](ADMIN_PILOT.md)
- [Incoming JWT gateway](INCOMING_JWT.md)
- [Installation](installation.md), [configuration](configuration.md), and [troubleshooting](troubleshooting.md)
- [Project overview](../README.md)
