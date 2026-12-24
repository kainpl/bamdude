from __future__ import annotations

import json
import secrets
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
    func,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.orm.attributes import flag_modified

from backend.app.core.database import Base
from backend.app.core.encryption import mfa_decrypt, mfa_encrypt


class OIDCProvider(Base):
    """OpenID Connect provider configuration.

    Supports any standards-compliant OIDC provider such as PocketID,
    Authentik, Keycloak, Authelia, Google, Azure Entra ID, etc.

    The issuer_url must point to the root issuer (e.g. ``https://id.example.com``).
    The OIDC discovery document is fetched from
    ``{issuer_url}/.well-known/openid-configuration`` at runtime.
    """

    __tablename__ = "oidc_providers"
    __table_args__ = (
        # Defense-in-depth for the application-level auto-link guard. Blocks
        # only the genuinely-unsafe combo (Fall B): auto_link with
        # email_claim='email' AND require_email_verified=False — an
        # attacker-controlled IdP could present an unverified email matching a
        # local account. Custom claims (Fall C, e.g. Azure Entra ID's
        # preferred_username/upn) never perform an email_verified gate, so
        # they're safe and not blocked. Enforced on PostgreSQL via ALTER TABLE
        # in m031; SQLite installs rely on the application-level guard
        # (`_enforce_auto_link_safety`) since adding a CHECK constraint to an
        # existing SQLite table requires a full table rewrite.
        # Written as boolean predicates, NOT ``= 0`` / ``= 1``. SQLite stores
        # booleans as integers and accepts the comparison; PostgreSQL rejects it
        # outright with ``operator does not exist: boolean = integer``, which
        # aborts ``metadata.create_all`` and therefore every fresh PostgreSQL
        # install AND every SQLite→PG migration (that path calls create_all too).
        # Shipped broken from 0.4.2 until this was caught by an end-to-end run
        # against a real PG. Keep both sides of any CHECK dialect-neutral.
        CheckConstraint(
            "NOT auto_link_existing_accounts OR email_claim != 'email' OR require_email_verified",
            name="ck_auto_link_requires_verified_email_claim",
        ),
        # All-or-nothing icon-cache record (#1333). The application keeps the
        # triplet consistent via _fetch_icon_or_400 + DELETE /icon, but the
        # CHECK at the DB layer prevents drift from raw SQL maintenance
        # scripts, manual UPDATEs during incident recovery, etc.
        # Fresh installs (SQLite + PostgreSQL) get this via metadata.create_all.
        # Stale PostgreSQL installs get it via ALTER TABLE in m071. SQLite
        # cannot ADD CONSTRAINT to an existing table — stale SQLite installs
        # rely on the application layer, same trade-off documented for
        # ck_auto_link_requires_verified_email_claim above.
        CheckConstraint(
            "(icon_data IS NULL) = (icon_content_type IS NULL) AND (icon_content_type IS NULL) = (icon_etag IS NULL)",
            name="ck_oidc_icon_triplet_co_null",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # Human-readable name shown on the login button (e.g. "PocketID", "Google")
    name: Mapped[str] = mapped_column(String(100), unique=True)
    # Full OIDC issuer URL (e.g. "https://id.example.com")
    issuer_url: Mapped[str] = mapped_column(String(500))
    client_id: Mapped[str] = mapped_column(String(255))
    # Encrypted at rest when MFA_ENCRYPTION_KEY is set.
    # Use .client_secret / .client_secret setter rather than _client_secret_enc directly.
    _client_secret_enc: Mapped[str] = mapped_column("client_secret", String(512))

    @property
    def client_secret(self) -> str:
        return mfa_decrypt(self._client_secret_enc) if self._client_secret_enc else ""

    @property
    def client_secret_configured(self) -> bool:
        return bool(self._client_secret_enc)

    @client_secret.setter
    def client_secret(self, value: str) -> None:
        self._client_secret_enc = mfa_encrypt(value) if value else ""

    # Space-separated scopes; must include "openid"
    scopes: Mapped[str] = mapped_column(String(500), default="openid email profile")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # When True, a new local user is created automatically on first OIDC login
    auto_create_users: Mapped[bool] = mapped_column(Boolean, default=False)
    # When True, an existing local user whose email matches the OIDC claim is
    # automatically linked on first SSO login.  Default is False (conservative):
    # operators must explicitly opt-in to prevent an attacker-controlled IdP from
    # silently hijacking local accounts via email matching (M-2 fix).
    auto_link_existing_accounts: Mapped[bool] = mapped_column(Boolean, default=False)
    # JWT claim name used as the email identity (default "email"). Set to
    # "preferred_username" or "upn" for Azure Entra ID, which does not send
    # email_verified — using a custom claim skips the email_verified check
    # entirely and is the recommended Azure configuration. Has no interaction
    # with require_email_verified when set to a non-"email" value: custom
    # claims never perform an email_verified check regardless.
    email_claim: Mapped[str] = mapped_column(String(64), default="email", server_default="email")
    # When True (default), the "email" claim is only trusted when
    # email_verified=True. Set to False to accept the email even when
    # email_verified is absent — required for providers like Azure Entra ID
    # that never send email_verified and where a custom claim (email_claim
    # != "email") is not preferred. Has no effect when email_claim is not
    # "email": the custom-claim path never performs an email_verified check.
    require_email_verified: Mapped[bool] = mapped_column(Boolean, default=True, server_default="1")
    # Operator-configurable default group for auto-created OIDC users
    # (#1173). When NULL the callback path falls back to "Viewers" — the
    # legacy hard-coded default. Postgres enforces ``ON DELETE SET NULL``;
    # SQLite has FK enforcement off by default, so the callback path
    # re-validates by id (a deleted-but-still-referenced group resolves
    # to None at lookup time and triggers the Viewers fallback there).
    default_group_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("groups.id", ondelete="SET NULL"), nullable=True, default=None
    )
    # Optional icon URL the admin entered. The actual image bytes are fetched
    # server-side and cached in ``icon_data`` — the SPA never hotlinks this
    # URL (would require loosening the strict ``img-src 'self' data: blob:``
    # CSP). Upstream Bambuddy #1333 / commit 8a7598f6.
    icon_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    # Cached icon bytes (PNG / JPEG / WebP / GIF). ``deferred=True`` so
    # list-style queries (``GET /oidc/providers``) don't pull the BLOB on
    # every login-page render — only the icon endpoint un-defers it via
    # ``select(...).options(undefer(OIDCProvider.icon_data))``.
    icon_data: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True, default=None, deferred=True)
    # MIME type derived from the fetched icon (e.g. ``image/png``). Also
    # serves as the "has icon" indicator — checked instead of ``icon_data``
    # so we never accidentally trigger an async lazy-load on the deferred
    # BLOB column. Width 20 is plenty: the longest whitelisted value is
    # ``image/jpeg`` (10 chars).
    icon_content_type: Mapped[str | None] = mapped_column(String(20), nullable=True, default=None)
    # SHA-256 hex of ``icon_data``, served as the ETag header so clients
    # can revalidate via ``If-None-Match`` and receive 304 Not Modified.
    icon_etag: Mapped[str | None] = mapped_column(String(64), nullable=True, default=None)
    # #1589 / G8-H1: when True the LoginPage redirects unauthenticated visitors
    # straight to this provider's authorize URL on mount (SSO autologin). App-layer
    # invariant: at most one provider carries this — create/update clear it on every
    # other row. Recovery: /login?fallback=local + BAMDUDE_LOCAL_LOGIN=true.
    is_autologin: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # Upstream #4082: an autologin sign-in is kept like a ticked Remember Me, until the session policy
    # ends it. Off keeps it for the tab only, which is what a shared computer needs.
    autologin_remember: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # #2593: this row is declared by BAMDUDE_OIDC_* and rewritten on every boot,
    # so the UI shows it read-only and the API refuses writes to it — an edit
    # would be reverted at the next restart anyway. Removing the variables
    # DISABLES and releases the row rather than deleting it, because
    # user_oidc_links.provider_id cascades and every linked account would be
    # unlinked for good. See core/oidc_env.py.
    is_env_managed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    # N07: the ID-token claim that carries the IdP groups, and the mapping
    # ``{"<IdP group>": <BamDude group id>}`` applied at every issued OIDC session.
    # An empty mapping means no sync. The stored value is read through
    # ``services/oidc_group_sync.stored_mapping``: anything that is not an object of
    # string → in-domain integer is a damaged mapping, refused at login and shown
    # to the admin for an explicit replacement (spec §F).
    group_claim: Mapped[str] = mapped_column(String(64), nullable=False, default="groups", server_default="groups")
    group_mapping: Mapped[Any] = mapped_column(JSON, nullable=False, default=dict, server_default="{}")
    # N07: a random value that changes with every effective change of a policy
    # field (``POLICY_FIELDS``) — set by the mapper hook below for ORM writes; a
    # set-based UPDATE that touches a policy field sets it itself. A login attempt
    # carries the revision it started under (spec §C.1).
    policy_revision: Mapped[str] = mapped_column(
        String(32), nullable=False, default=lambda: new_policy_revision(), server_default="0"
    )

    @property
    def group_mapping_view(self) -> dict[str, int] | None:
        """The stored mapping when it has the right shape, else None (N07 spec §F)."""
        from backend.app.services.oidc_group_sync import stored_mapping

        return stored_mapping(self.group_mapping)

    @property
    def group_mapping_invalid(self) -> bool:
        return self.group_mapping_view is None

    @property
    def has_icon(self) -> bool:
        """True when cached icon bytes exist. Reads the non-deferred
        ``icon_content_type`` column so accessing this never triggers an
        async lazy-load on the deferred ``icon_data`` BLOB."""
        return self.icon_content_type is not None

    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    # Relationship to linked user accounts
    user_links: Mapped[list[UserOIDCLink]] = relationship(
        "UserOIDCLink",
        back_populates="provider",
        cascade="all, delete-orphan",
    )

    def __repr__(self) -> str:
        return f"<OIDCProvider {self.name!r}>"


class UserOIDCLink(Base):
    """Links a local BamDude user account to an identity at an OIDC provider."""

    __tablename__ = "user_oidc_links"
    __table_args__ = (
        # T2: Prevent duplicate OIDC identities and duplicate provider links.
        # (provider_id, provider_user_id) — one OIDC sub per provider maps to at most one local user.
        UniqueConstraint("provider_id", "provider_user_id", name="uq_oidc_link_provider_sub"),
        # (user_id, provider_id) — one local user can link to each provider at most once.
        UniqueConstraint("user_id", "provider_id", name="uq_oidc_link_user_provider"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(Integer, ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider_id: Mapped[int] = mapped_column(Integer, ForeignKey("oidc_providers.id", ondelete="CASCADE"), index=True)
    # The "sub" claim from the OIDC ID token — stable identifier for the user
    provider_user_id: Mapped[str] = mapped_column(String(500))
    # Email returned by the provider (informational; may differ from local email)
    provider_email: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)
    # N07 (spec §C.7): set on a link the callback created together with a new
    # account. The account has no groups until the first issued session applies
    # the provider's default group and the managed part as one result.
    first_login_pending: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    provider: Mapped[OIDCProvider] = relationship("OIDCProvider", back_populates="user_links")

    def __repr__(self) -> str:
        return f"<UserOIDCLink user_id={self.user_id} provider_id={self.provider_id}>"


# Canonical declarations also carry migration-owned indexes into portable DDL.
Index("ix_oidc_providers_default_group_id", OIDCProvider.default_group_id)


# ── N07: provider policy revision (spec §C.1) ────────────────────────────────
#
# A login attempt is valid only under the provider policy it started under. The
# revision changes with every EFFECTIVE change of one of these fields; metadata
# (name, icon, autologin, the env flag on its own, timestamps) does not touch it.
# The secret compares by its plaintext, so the start-up re-encryption and an
# unchanged env re-apply (Fernet gives a new ciphertext every time) leave it alone.
POLICY_FIELDS = (
    "issuer_url",
    "client_id",
    "_client_secret_enc",
    "scopes",
    "is_enabled",
    "auto_create_users",
    "auto_link_existing_accounts",
    "email_claim",
    "require_email_verified",
    "default_group_id",
    "group_claim",
    "group_mapping",
)

_UNSET = object()


def new_policy_revision() -> str:
    return secrets.token_hex(16)


def json_identity(value: Any) -> str:
    """A JSON value spelled with its strict types: ``true`` and ``1`` differ (spec §F, S42)."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def assign_group_mapping(provider: OIDCProvider, value: Any) -> bool:
    """Write a mapping so that a change Python's ``==`` cannot see still reaches the row.

    ``{"team": true}`` and ``{"team": 1}`` are equal for Python, so a plain assignment
    can skip the UPDATE. A real change is written with the column flagged as
    modified, and the value it replaces is kept for the revision hook, which no
    longer sees it in the attribute history after the flag (spec §F, S44).
    Returns whether the value changed.
    """
    current = provider.group_mapping
    if json_identity(current) == json_identity(value):
        return False
    if getattr(provider, "_n07_mapping_before", _UNSET) is _UNSET:
        provider._n07_mapping_before = current
    provider.group_mapping = value
    flag_modified(provider, "group_mapping")
    return True


def _secret_plaintext(ciphertext: Any) -> Any:
    if not ciphertext:
        return ""
    try:
        return mfa_decrypt(ciphertext)
    except Exception:
        return _UNSET  # unreadable: never equal to anything


def _policy_changed(target: OIDCProvider) -> bool:
    state = inspect(target)
    for field in POLICY_FIELDS:
        history = state.attrs[field].history
        if field == "group_mapping":
            before = getattr(target, "_n07_mapping_before", _UNSET)
            if before is _UNSET:
                if not history.has_changes():
                    continue
                before = history.deleted[0] if history.deleted else _UNSET
            if before is _UNSET or json_identity(before) != json_identity(target.group_mapping):
                return True
            continue
        if not history.has_changes():
            continue
        if not history.deleted:
            return True  # the old value was never loaded: count it as a change
        old, new = history.deleted[0], history.added[0] if history.added else getattr(target, field)
        if field == "_client_secret_enc":
            old_plain, new_plain = _secret_plaintext(old), _secret_plaintext(new)
            if old_plain is _UNSET or new_plain is _UNSET or old_plain != new_plain:
                return True
            continue
        if type(old) is not type(new) or old != new:
            return True
    return False


@event.listens_for(OIDCProvider, "before_update")
def _bump_policy_revision(_mapper, _connection, target: OIDCProvider) -> None:
    if _policy_changed(target):
        target.policy_revision = new_policy_revision()
    if getattr(target, "_n07_mapping_before", _UNSET) is not _UNSET:
        del target._n07_mapping_before
