-- Run once as the migration account in the dedicated Qlik MCP admin database.
-- Runtime grants are provisioned separately. Never run this as the MCP account.

CREATE TABLE mcp_app_catalog (
    deployment VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    app_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    summary TEXT NOT NULL,
    aliases TEXT NOT NULL,
    example_questions TEXT NOT NULL,
    exclusions TEXT NOT NULL,
    preferred_source TEXT NOT NULL,
    is_published BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
        ON UPDATE CURRENT_TIMESTAMP(6),
    PRIMARY KEY (deployment, app_id),
    INDEX mcp_catalog_publish_lookup (deployment, is_published, app_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE mcp_token_registry (
    fingerprint BINARY(32) NOT NULL COMMENT 'SHA-256 of the exact signed bearer; never the bearer itself',
    deployment VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    jwt_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    qlik_user_id VARCHAR(255) NOT NULL,
    qlik_user_directory VARCHAR(255) NOT NULL,
    issued_at BIGINT UNSIGNED NOT NULL COMMENT 'UTC Unix seconds',
    expires_at BIGINT UNSIGNED NOT NULL COMMENT 'UTC Unix seconds; signed exp claim',
    mcp_cutoff_at BIGINT UNSIGNED NULL COMMENT 'Optional earlier gateway cutoff',
    revoked_at BIGINT UNSIGNED NULL COMMENT 'UTC Unix seconds',
    replaces_fingerprint BINARY(32) NULL,
    PRIMARY KEY (deployment, fingerprint),
    UNIQUE KEY mcp_token_jti (deployment, jwt_id),
    INDEX mcp_token_expiry (deployment, expires_at),
    CONSTRAINT mcp_token_valid_expiry CHECK (expires_at > issued_at),
    CONSTRAINT mcp_token_cutoff_before_expiry CHECK (mcp_cutoff_at IS NULL OR mcp_cutoff_at <= expires_at),
    CONSTRAINT mcp_token_replaces FOREIGN KEY (deployment, replaces_fingerprint)
        REFERENCES mcp_token_registry (deployment, fingerprint)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

CREATE TABLE mcp_admin_audit (
    event_id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    deployment VARCHAR(64) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    event_type VARCHAR(32) CHARACTER SET ascii COLLATE ascii_bin NOT NULL,
    actor VARCHAR(255) NOT NULL COMMENT 'Configured admin login, not individual attribution',
    app_id CHAR(36) CHARACTER SET ascii COLLATE ascii_bin NULL,
    token_fingerprint BINARY(32) NULL,
    occurred_at TIMESTAMP(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
    PRIMARY KEY (event_id),
    INDEX mcp_audit_time (deployment, occurred_at),
    CONSTRAINT mcp_audit_token FOREIGN KEY (deployment, token_fingerprint)
        REFERENCES mcp_token_registry (deployment, fingerprint)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;

-- The runtime MCP account should receive SELECT on these views only.
CREATE SQL SECURITY DEFINER VIEW mcp_published_catalog AS
    SELECT deployment, app_id, summary, aliases, example_questions,
           exclusions, preferred_source, updated_at
    FROM mcp_app_catalog
    WHERE is_published = TRUE;

CREATE SQL SECURITY DEFINER VIEW mcp_token_admission AS
    SELECT deployment, fingerprint, expires_at, mcp_cutoff_at, revoked_at
    FROM mcp_token_registry;
