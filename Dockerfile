# syntax=docker/dockerfile:1
FROM python:3.12-slim-bookworm AS build

WORKDIR /build
COPY pyproject.toml README.md LICENSE requirements-admin.txt ./
COPY qlik_sense_mcp_server ./qlik_sense_mcp_server
RUN python -m venv /opt/venv \
    && /opt/venv/bin/python -m pip install --no-cache-dir . -r requirements-admin.txt \
    && /opt/venv/bin/python -m pip check \
    && cd / \
    && /opt/venv/bin/python -c "import pymysql; import qlik_sense_mcp_server.web_admin"

FROM python:3.12-slim-bookworm AS runtime

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    QLIK_MCP_MODE=incoming-jwt \
    MCP_HOST=0.0.0.0 \
    MCP_PORT=8000 \
    HOME=/app

RUN groupadd --gid 10001 mcp \
    && useradd --uid 10001 --gid mcp --home-dir /app --create-home --shell /usr/sbin/nologin mcp
COPY --from=build /opt/venv /opt/venv
COPY admin/migrations/ /usr/share/qlik-mcp/migrations/
COPY tools/qlik_jwt_admin.py /usr/share/qlik-mcp/tools/qlik_jwt_admin.py

WORKDIR /app
USER 10001:10001
EXPOSE 8000
STOPSIGNAL SIGTERM

# Gateway defaults. For a separate admin container, override the entrypoint
# with python -m qlik_sense_mcp_server.web_admin and disable this healthcheck.
# Supply signing material, admin and MariaDB settings only at runtime.
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-m", "qlik_sense_mcp_server.container_health"]
ENTRYPOINT ["qlik-sense-mcp-server"]
