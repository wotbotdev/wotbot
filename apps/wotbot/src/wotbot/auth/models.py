from dataclasses import dataclass, field


@dataclass
class User:
    user_id: str
    email: str | None = None
    groups: list[str] = field(default_factory=list)
    preferred_username: str | None = None
    scopes: list[str] | None = None
    auth_type: str = "user"
    service_id: str | None = None
    api_key_id: str | None = None
    # The tenant an API key or user is bound to; None for services and anonymous use.
    tenant_id: str | None = None
    # The user account behind a login session, or behind an API key a user
    # created. Such keys never exceed the account's current role.
    account_id: str | None = None
    role: str | None = None
    # Has an account by the tenant's join rule, not by invitation.
    joined_automatically: bool = False
    # Sandboxed code of someone who manages every Thing sees every Thing.
    thing_manager: bool = False
    # Only these Things, whatever else the principal could reach (a view link).
    things: frozenset[str] | None = None
    view_subscriber: str | None = None
