"""Better Auth tables (user/session/account/verification/jwks)

Better Auth (in the Next.js app) owns these tables' contents, but we create
them here so our single Alembic migration path provisions the whole schema on
deploy (the api container runs `alembic upgrade head`; Better Auth's own
migrate is not run in prod). Schema matches better-auth 1.7.2's generated SQL
(quoted camelCase identifiers, account.issuer + unique (issuer, accountId)).

Statements use IF NOT EXISTS so this is safe on a fresh DB and on a local DB
where Better Auth's CLI already created the tables. Postgres-only DDL; the
test suite builds its schema via SQLAlchemy metadata, not Alembic.

Revision ID: 0007
Revises: 0006
Create Date: 2026-09-02

"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


_TABLES = [
    """
    CREATE TABLE IF NOT EXISTS "user" (
        "id" text NOT NULL PRIMARY KEY,
        "name" text NOT NULL,
        "email" text NOT NULL UNIQUE,
        "emailVerified" boolean NOT NULL,
        "image" text,
        "createdAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL,
        "updatedAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "session" (
        "id" text NOT NULL PRIMARY KEY,
        "expiresAt" timestamptz NOT NULL,
        "token" text NOT NULL UNIQUE,
        "createdAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL,
        "updatedAt" timestamptz NOT NULL,
        "ipAddress" text,
        "userAgent" text,
        "userId" text NOT NULL REFERENCES "user" ("id") ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "account" (
        "id" text NOT NULL PRIMARY KEY,
        "issuer" text NOT NULL,
        "accountId" text NOT NULL,
        "providerId" text NOT NULL,
        "userId" text NOT NULL REFERENCES "user" ("id") ON DELETE CASCADE,
        "accessToken" text,
        "refreshToken" text,
        "idToken" text,
        "accessTokenExpiresAt" timestamptz,
        "refreshTokenExpiresAt" timestamptz,
        "scope" text,
        "password" text,
        "createdAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL,
        "updatedAt" timestamptz NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "verification" (
        "id" text NOT NULL PRIMARY KEY,
        "identifier" text NOT NULL,
        "value" text NOT NULL,
        "expiresAt" timestamptz NOT NULL,
        "createdAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL,
        "updatedAt" timestamptz DEFAULT CURRENT_TIMESTAMP NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS "jwks" (
        "id" text NOT NULL PRIMARY KEY,
        "publicKey" text NOT NULL,
        "privateKey" text NOT NULL,
        "createdAt" timestamptz NOT NULL,
        "expiresAt" timestamptz,
        "alg" text,
        "crv" text
    )
    """,
]

_INDEXES = [
    'CREATE INDEX IF NOT EXISTS "session_userId_idx" ON "session" ("userId")',
    'CREATE INDEX IF NOT EXISTS "account_userId_idx" ON "account" ("userId")',
    'CREATE INDEX IF NOT EXISTS "verification_identifier_idx" ON "verification" ("identifier")',
    'CREATE UNIQUE INDEX IF NOT EXISTS "account_issuer_accountId_uidx" '
    'ON "account" ("issuer", "accountId")',
]


def upgrade() -> None:
    for stmt in _TABLES + _INDEXES:
        op.execute(stmt)


def downgrade() -> None:
    for table in ("jwks", "verification", "account", "session", "user"):
        op.execute(f'DROP TABLE IF EXISTS "{table}" CASCADE')
