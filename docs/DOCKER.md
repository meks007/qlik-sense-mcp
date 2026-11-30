# Docker and an external reverse proxy

The checked-in [Dockerfile](../Dockerfile) builds one image with the incoming JWT gateway, web admin, and MariaDB driver. The checked-in [compose.yaml](../compose.yaml) starts only `qlik-mcp` by default; the `admin` profile adds `qlik-admin` as a separate container from the same image. MariaDB is not started by this Compose project. Use Docker Compose v2.24 or newer for optional service env files.

## Request flow

```mermaid
flowchart LR
    Client["MCP client"] -->|"HTTPS /mcp + bearer JWT"| Proxy["Reverse proxy"]
    Proxy -->|"Private HTTP :8000"| Gateway["MCP gateway container"]
    Gateway -->|"Private Unix socket"| Worker["Per-token worker in the same container"]
    Worker -->|"JWT bootstrap, then cookie + CSRF"| Qlik["Qlik virtual proxy"]
    Admin["Admin browser"] -->|"Separate internal HTTPS hostname"| Proxy
    Proxy -->|"Private HTTP :8001"| GUI["Optional admin container"]
    GUI -->|"Read and write"| DB["Existing MariaDB"]
    Worker -->|"Read published catalog, if enabled"| DB
```

All token workers run inside the MCP container and do not need the Docker socket. The admin service does not serve `/mcp`.

## Build and run the MCP gateway

Create a local `.env` alongside `compose.yaml`:

```dotenv
QLIK_SERVER_URL=https://qlik.example.com/jwt
QLIK_VERIFY_SSL=true
MCP_PUBLISH_ADDRESS=127.0.0.1
MCP_PUBLISH_PORT=8000
```

Replace the example Qlik virtual-proxy hostname. Do not put user JWTs in `.env`: each client request supplies its own bearer token. For a private Qlik CA, see [Qlik networking and private CAs](#qlik-networking-and-private-cas). The application default for upstream verification is unchanged; the example opts in.

```sh
docker compose config --quiet
docker compose up -d --build qlik-mcp
docker compose ps
docker compose logs --tail=100 qlik-mcp
```

The gateway binds `0.0.0.0:8000` **inside the container**; bare-host incoming mode defaults to `127.0.0.1`. Legacy mode is unchanged. The image runs as UID/GID 10001, not root. Compose enables an init process, a read-only root filesystem, a writable temporary filesystem for worker sockets, dropped capabilities, and resource limits.

The gateway healthcheck expects HTTP 401 from an unauthenticated local request. It checks gateway availability without starting a Qlik session; it does not check Qlik reachability, licensing or permissions. The admin profile overrides that check with an HTTP GET of the sign-in page. That checks the GUI is responding, not MariaDB connectivity or token issuance.

## Optional: run the admin GUI and catalog in Docker

No second Dockerfile or Compose override is required for the standard setup. The admin profile uses the image built for `qlik-mcp`. If you only need browser issuance, leave the gateway catalog env file absent; `explain_apps` remains disabled.

### 1. Prepare and connect the existing MariaDB

Run [`admin/migrations/001_initial.sql`](../admin/migrations/001_initial.sql) once against a dedicated database using a migration account. The same SQL is included in the image at `/usr/share/qlik-mcp/migrations/001_initial.sql`; neither service applies it automatically. Keep the SQL view definer valid. Create separate runtime accounts with the grants in [MariaDB and service setup](ADMIN_PILOT.md#mariadb-and-service-setup); MCP needs `SELECT` only on `mcp_published_catalog` for this pilot. Do not grant the gateway write access.

Compose puts both services on its default network. After the gateway starts, attach the existing MariaDB container to that network, unless it is already reachable on another approved private route. For example, for a Compose project named `qlik-mcp` and an existing container named `mariadb`:

```sh
docker network connect --alias mariadb.example.internal qlik-mcp_default mariadb
```

Use your actual project network, container name, and a DNS alias matching the database's TLS certificate. Set `QLIK_ADMIN_DB_HOST` to the alias. Do not publish MariaDB to the internet. Use verified TCP TLS and enforce TLS on the database accounts; for a private CA, mount its bundle read-only into each service that connects to MariaDB and set `QLIK_ADMIN_DB_CA` to the in-container path. Use a small local Compose override for custom CA or socket mounts. A socket deployment instead sets `QLIK_ADMIN_DB_SOCKET` and requires mounting the socket with suitable permissions. If you recreate the project network, reconnect the existing database container before testing the GUI again.

### 2. Configure secrets and enable the admin profile

Keep these files outside Git and the build context. Paths in the first column can be overridden in the project `.env` or shell:

| Default host path | Path override | Contents |
|---|---|---|
| `/etc/qlik-mcp/admin-private.env` | `ADMIN_ENV_FILE` | `ADMIN_ORIGIN`, `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH`, and the admin MariaDB connection settings. See [ADMIN_PILOT.md](ADMIN_PILOT.md) for hash generation and optional signing settings. |
| `/etc/qlik-mcp/qlik-signing-key.pem` | `ADMIN_SIGNING_KEY_PATH` | Existing RSA private key trusted by the Qlik JWT virtual proxy. Readable by UID/GID 10001; not publicly readable. Mounted read-only **only into `qlik-admin`**. |
| `/etc/qlik-mcp/mcp-catalog.env` | `MCP_CATALOG_ENV_FILE` | Optional. Set `QLIK_MCP_CATALOG_ENABLED=true` and the read-only MariaDB connection settings. Never put admin credentials or signing settings in this file. |

Each DB env file needs `QLIK_ADMIN_DB_NAME`, `QLIK_ADMIN_DB_USER`, `QLIK_ADMIN_DB_PASSWORD`, and `QLIK_ADMIN_DB_HOST` for TCP (or `QLIK_ADMIN_DB_SOCKET` for a mounted local socket). Set the same `QLIK_CATALOG_DEPLOYMENT` in both, if overriding the default `default`, and use different DB accounts. Set `ADMIN_ORIGIN` to the exact HTTPS browser origin, without a route prefix. Do not print resolved Compose configuration to logs.

Once the network and files are ready, build the shared image and enable the profile:

```sh
docker compose build qlik-mcp
docker compose --profile admin config --quiet
docker compose --profile admin up -d --no-build
docker compose --profile admin ps
```

Keep the same Compose project name throughout. `qlik-admin` uses the locally built image and does not pull it from a registry. To stop only the admin service: `docker compose --profile admin stop qlik-admin`. Stop it explicitly before switching to gateway-only operation; removing the profile flag is not a stop command.

### 3. Route the admin hostname and test issuance

With the reverse proxy on the same host, route the internal admin hostname to `http://127.0.0.1:8001`, or the loopback port set via `ADMIN_PUBLISH_PORT`. Preserve the browser's `Origin` on POSTs; it must match `ADMIN_ORIGIN`. Enforce HTTPS, network access restrictions, request size and upload time limits. Do not cache, log, or automatically retry issuance requests or responses. If the proxy runs in Docker, use a separate proxy-facing network and a `qlik-admin:8001` upstream rather than publishing an admin port; do not attach the proxy to the database network just for this. Run a single admin process; browser sign-in sessions are lost on restart.

Open the admin hostname and follow [GUI token issuance](AUTH_JWT.md#issue-with-the-admin-gui-pilot). The admin registry records issuance but is **not** an active gateway allowlist: renewal and early revocation are not supported in this pilot. Use only short-lived tokens you can safely leave valid until expiry.

## Choose how your proxy reaches the gateway

- **Proxy runs on the Docker host:** Keep `MCP_PUBLISH_ADDRESS=127.0.0.1`; use `http://127.0.0.1:8000` as upstream.
- **Proxy runs on another machine:** Set `MCP_PUBLISH_ADDRESS` to the Docker host's specific private IP and firewall the port so only the proxy can reach it. Backend HTTP carries the JWT; use a trusted private network or encrypt the backend connection. Avoid publishing on all interfaces.
- **Proxy is another container:** `127.0.0.1` in the proxy container is not the Docker host. Prefer a dedicated shared Docker network and upstream `http://qlik-mcp:8000`; remove the gateway `ports` mapping in that setup. Alternatively, route through a suitably restricted published host port. No reverse proxy is bundled.

## Required gateway proxy behavior

- Expose HTTPS at `/mcp` and preserve that path unless you explicitly configure a matching rewrite.
- Preserve the original `Authorization` bearer on every GET, POST and DELETE. Preserve `Mcp-Session-Id`, `Mcp-Protocol-Version`, `Last-Event-ID`, `Accept` and `Content-Type`; pass session IDs and `WWW-Authenticate` back to clients.
- Allow Streamable HTTP/SSE. Disable buffering, caching, transformations and compression that delays events.
- Use adequate response/read timeouts. Tool calls can take 240 seconds by default; idle SSE streams can need longer. A cold worker can take up to 120 seconds to start by default.
- Set compatible body and upload limits (gateway defaults: 4 MiB and 30 seconds). Do not retry POST automatically. Apply connection and rate limits; do not log Authorization or sensitive bodies.

The gateway does not trust forwarded headers as user identity; Qlik applies permissions for the JWT it accepts.

## Qlik networking and private CAs

Use the actual Qlik virtual-proxy hostname, not `localhost`. The container must resolve and reach it, and the Qlik virtual proxy must permit the hostname and Origin. Port mappings are for inbound clients; connections to Qlik are outbound. For centrally hosted MCP, restrict network access to the Qlik JWT virtual proxy to the gateway path where supported, without changing internal Qlik authentication.

For Qlik TLS using a private CA, merge into the existing gateway service:

```yaml
volumes:
  - ./certs/root.pem:/run/qlik-ca.pem:ro
environment:
  QLIK_VERIFY_SSL: 'true'
  QLIK_CA_CERT_PATH: /run/qlik-ca.pem
```

Keep private keys, cert material and env files out of the image. Qlik TLS settings are separate from TLS for MariaDB and HTTPS for the admin and gateway hostnames.

## Capacity, restarts and verification

Compose starts with a 16-token limit (upstream default: 128), 2 GiB gateway memory, two CPUs and a PID limit. These are starting points, not sizing guarantees. Each distinct JWT creates a worker with Qlik clients and threads. Measure and adjust together. Start with one gateway replica; restarts and eviction invalidate session IDs. Clients must reinitialize. Replicas need consistent routing and use separate Qlik sessions; same-token conversations intentionally share Qlik selection state.

Docker builds need access to approved base images and Python dependencies. Pin approved versions for production. The image build checks installed dependency consistency and verifies that the installed web-admin module and database driver can be imported without configuration. Validate Docker build and Compose startup on the target host, then verify gateway-to-Qlik calls, MariaDB TLS, GUI issuance and catalog visibility with two real Qlik identities. See [INCOMING_JWT.md](INCOMING_JWT.md) and [ADMIN_PILOT.md](ADMIN_PILOT.md).
