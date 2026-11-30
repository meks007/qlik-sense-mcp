# Docker and an external reverse proxy

## Request flow

```mermaid
flowchart LR
    Client["MCP client"] -->|"HTTPS /mcp + bearer JWT"| Proxy["Internal reverse proxy"]
    Proxy -->|"Private HTTP :8000"| Gateway["MCP gateway container"]
    Gateway -->|"Private Unix socket"| Worker["Per-token worker in the same container"]
    Worker -->|"JWT bootstrap, then cookie + CSRF"| Qlik["Qlik virtual proxy"]
    Admin["Admin browser"] -->|"Separate HTTPS hostname"| Proxy
    Proxy -->|"Private HTTP :8001"| GUI["Optional admin container"]
    GUI -->|"Read and write"| DB["Existing MariaDB"]
    Worker -->|"Published catalog only, if enabled"| DB
```

All token workers run inside the MCP container; they are not additional containers and do not need the Docker socket. The optional admin service is a separate container and does not serve `/mcp`.

## Build and run the MCP gateway

Check out this fork's feature branch on a host with Docker and Compose. Create a local `.env` alongside `compose.yaml`:

```dotenv
QLIK_SERVER_URL=https://qlik.example.com/jwt
QLIK_VERIFY_SSL=true
MCP_PUBLISH_ADDRESS=127.0.0.1
MCP_PUBLISH_PORT=8000
```

Replace the example hostname with your Qlik virtual-proxy hostname. Do not put user JWTs in `.env`: every client request supplies its own bearer token. For a private Qlik CA, see [Qlik networking and private CAs](#qlik-networking-and-private-cas). The application default for upstream TLS verification is unchanged; the example opts in.

```sh
docker compose config --quiet
docker compose up -d --build
docker compose ps
docker compose logs --tail=100 qlik-mcp
```

The image runs `qlik-sense-mcp-server` in incoming-JWT mode. It binds `0.0.0.0:8000` **inside the container**; bare-host incoming mode defaults to `127.0.0.1`. Legacy mode is unchanged. The image runs as UID/GID 10001, not root. Compose enables an init process, a read-only root filesystem, a writable temporary filesystem for worker sockets, dropped capabilities and resource limits.

The gateway healthcheck expects HTTP 401 from an unauthenticated local request. It checks gateway availability without starting a Qlik session; it does not check Qlik reachability, licensing or permissions. It is not intended for legacy mode or the admin service.

## Optional: run the admin GUI and catalog in Docker

The checked-in `compose.yaml` starts **only** the MCP gateway. The following local files extend it without running a new MariaDB container. If you only need browser issuance and not `explain_apps`, omit the `qlik-mcp` override below and leave the gateway on its base image.

### 1. Prepare the existing MariaDB

Run [`admin/migrations/001_initial.sql`](../admin/migrations/001_initial.sql) once against a dedicated database using a migration account. Keep the SQL view definer valid. Create separate runtime accounts with the grants in [ADMIN_PILOT.md](ADMIN_PILOT.md# mariadb-and-service-setup); the MCP runtime needs `SELECT` only on `mcp_published_catalog` for this pilot. Do not grant the gateway write access.

Use a restricted shared Docker network that already contains MariaDB, or attach MariaDB to one. The database hostname in the service environments must resolve from the containers and match the database TLS certificate. Set `QLIK_ADMIN_DB_CA` to a mounted CA bundle if needed; enforce TLS on the database accounts. Do not publish MariaDB to the internet. Host `localhost` is not reachable as `localhost` from a container. A mounted local socket can also be used with `QLIK_ADMIN_DB_SOCKET` if your host permissions allow it.

### 2. Build the pilot image

The base image does not install the optional MariaDB driver. Build it first, then build a derivative using the default Docker builder that can see the local base image. Save this example as `Dockerfile.admin-pilot` in the repository root:

```dockerfile
FROM qlik-sense-mcp:local
USER root
COPY requirements-admin.txt /tmp/requirements-admin.txt
RUN python -m pip install --no-cache-dir -r /tmp/requirements-admin.txt && rm /tmp/requirements-admin.txt
USER 10001:10001
```

```sh
docker compose build qlik-mcp
docker build -f Dockerfile.admin-pilot -t qlik-sense-mcp:admin-pilot .
```

### 3. Add a local Compose override

Save as `compose.admin.yaml` alongside `compose.yaml`. Replace `existing-mariadb-network` with the actual Docker network name. Mount the signing key **only into the admin container**. It must be readable by the runtime UID/GID without making it publicly readable. Use the private key for the certificate already trusted by the Qlik JWT virtual proxy.

```yaml
services:
  qlik-mcp:
    image: qlik-sense-mcp:admin-pilot
    env_file: [./mcp-catalog.env]
    environment:
      QLIK_MCP_CATALOG_ENABLED: 'true'
    networks: [default, mariadb-private]

  qlik-admin:
    image: qlik-sense-mcp:admin-pilot
    entrypoint: [python, -m, qlik_sense_mcp_server.web_admin]
    healthcheck:
      disable: true
    init: true
    restart: unless-stopped
    env_file: [./admin-private.env]
    environment:
      ADMIN_HOST: 0.0.0.0
      ADMIN_PORT: '8001'
      ADMIN_SIGNING_KEY_FILE: /run/qlik-signing-key.pem
    volumes:
      - ./secrets/qlik-signing-key.pem:/run/qlik-signing-key.pem:ro
    ports:
      - '127.0.0.1:8001:8001'
    networks: [mariadb-private]
    read_only: true
    tmpfs: [/tmp]
    cap_drop: [ALL]
    security_opt: [no-new-privileges:true]

networks:
  mariadb-private:
    external: true
    name: existing-mariadb-network
```

For a private MariaDB CA, add its read-only mount to **each service that uses it**, and set `QLIK_ADMIN_DB_CA` to the corresponding container path in that service's env file. Use the same `QLIK_CATALOG_DEPLOYMENT` and `QLIK_ADMIN_DB_NAME` in both env files, but different `QLIK_ADMIN_DB_USER` and `QLIK_ADMIN_DB_PASSWORD` values. Include `QLIK_ADMIN_DB_HOST` or `QLIK_ADMIN_DB_SOCKET` in each. Set `ADMIN_ORIGIN` to the admin HTTPS origin, with no route prefix, and put `ADMIN_USERNAME`, `ADMIN_PASSWORD_HASH` and any optional signing settings only in `admin-private.env`; see [ADMIN_PILOT.md](ADMIN_PILOT.md) for hash generation and the signing settings. Protect both env files and the key on disk, keep them out of Git and the build context, and do not print resolved Compose configuration to logs. Use an out-of-context signing-key bind source or exclude `secrets/` and local env files explicitly from any custom build context.

```sh
docker compose -f compose.yaml -f compose.admin.yaml config --quiet
docker compose -f compose.yaml -f compose.admin.yaml up -d --no-build
docker compose -f compose.yaml -f compose.admin.yaml ps
```

With the reverse proxy on the same host, route the internal admin hostname to `http://127.0.0.1:8001`. Preserve the original browser `Origin` on POSTs; it must match `ADMIN_ORIGIN`. Enforce HTTPS, network access restrictions, request size and upload time limits. Do not cache, log, or automatically retry issuance requests or responses. If the proxy runs in Docker, use a separate proxy-facing network and a `qlik-admin:8001` upstream rather than publishing an admin port; do not put the proxy on the MariaDB network just for this. Run a single admin process; browser sign-in sessions are lost on restart.

Open the admin hostname and follow [GUI token issuance](AUTH_JWT.md#issue-with-the-admin-gui-pilot). The admin registry records issuance but is **not** an active gateway allowlist: renewal and early revocation are not supported in this pilot. Use only short-lived tokens you can safely leave valid until expiry.

## Choose how your proxy reaches the gateway

### Proxy is a process on the same Docker host

Keep `MCP_PUBLISH_ADDRESS=127.0.0.1`. Point the proxy upstream at `http://127.0.0.1:8000`.

### Proxy is on a different machine

Set `MCP_PUBLISH_ADDRESS` to the Docker host's **specific private IP**. Firewall the published port so only the proxy can reach it. Backend HTTP carries the bearer JWT; use a trusted private network or encrypt the backend connection. Avoid publishing on all host interfaces without a deliberate firewall rule.

### Proxy is another container

`127.0.0.1` in the proxy container is not the Docker host. Prefer a dedicated shared Docker network and upstream `http://qlik-mcp:8000`; remove the gateway `ports` mapping in that setup. Alternatively, route through a suitably restricted published host port. No reverse proxy is bundled in this repository.

## Required gateway proxy behavior

- Expose HTTPS at `/mcp` and preserve that path unless you explicitly configure a matching rewrite.
- Preserve the original `Authorization` bearer on every GET, POST and DELETE. Preserve `Mcp-Session-Id`, `Mcp-Protocol-Version`, `Last-Event-ID`, `Accept` and `Content-Type`; pass session IDs and `WWW-Authenticate` back to clients.
- Allow Streamable HTTP/SSE. Disable buffering, caching, transformations and compression that delays events.
- Use adequate response/read timeouts. Tool calls can take 240 seconds by default; idle SSE streams can need longer. A cold worker can take up to 120 seconds to start by default.
- Set compatible body and upload limits (gateway defaults: 4 MiB and 30 seconds). Do not retry POST automatically. Apply connection and rate limits; do not log Authorization or sensitive bodies.

The gateway does not trust forwarded headers as user identity; Qlik applies permissions for the JWT it accepts.

## Qlik networking and private CAs

Use the actual Qlik virtual-proxy hostname, not `localhost`. The container must resolve and reach it, and the Qlik virtual proxy must permit the hostname and Origin. Port mappings are for inbound clients; connections to Qlik are outbound. For the centrally hosted pilot, restrict access to the Qlik JWT virtual proxy to the gateway path at the network layer, without changing internal Qlik authentication.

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

Compose starts with a 16-token limit (upstream default: 128), 2 GiB memory, two CPUs and a PID limit. These are starting points, not sizing guarantees. Each distinct JWT creates a worker with Qlik clients and threads. Measure and adjust together. Start with one gateway replica; restarts and eviction invalidate session IDs. Clients must reinitialize. Replicas need consistent routing and use separate Qlik sessions; same-token conversations intentionally share Qlik selection state.

Docker builds need access to approved base images and Python dependencies. Pin approved versions for production. Validate the build, Compose startup, gateway proxy-to-Qlik calls, and, for the optional pilot, MariaDB TLS, GUI issuance and catalog visibility with two real Qlik identities. The guide examples are not a live deployment certification. See [INCOMING_JWT.md](INCOMING_JWT.md) and [ADMIN_PILOT.md](ADMIN_PILOT.md).
