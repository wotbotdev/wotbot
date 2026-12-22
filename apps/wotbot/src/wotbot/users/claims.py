"""What a tenant takes over from its sign-in provider: who may join, and groups.

Only the verified ID token counts. Nothing here grants a role: whoever joins is a
member, and being in a group gives access to the Things shared with it.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Annotated, Any

from pydantic import BaseModel, ConfigDict, StringConstraints, field_validator

# Providers limit the size of a token, and so the number of groups in it.
_MAX_VALUES = 1000
MAX_VALUE_LENGTH = 512

# About the token itself, or for people to change themselves at many providers.
# None of them says that somebody belongs to a tenant.
_NO_PROOF = frozenset(
    [
        "iss",
        "aud",
        "exp",
        "iat",
        "nbf",
        "jti",
        "sid",
        "nonce",
        "azp",
        "typ",
        "acr",
        "amr",
        "auth_time",
        "at_hash",
        "c_hash",
        "s_hash",
        "email",
        "email_verified",
        "name",
        "given_name",
        "family_name",
        "middle_name",
        "nickname",
        "preferred_username",
        "profile",
        "picture",
        "website",
        "gender",
        "birthdate",
        "zoneinfo",
        "locale",
        "phone_number",
        "phone_number_verified",
        "address",
        "updated_at",
    ]
)

ClaimValue = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_VALUE_LENGTH)
]


def login_group_name(value: str) -> str:
    """A login group as an administrator enters it."""
    value = value.strip()
    if not value.strip("/") or len(value) > MAX_VALUE_LENGTH:
        raise ValueError(f"Name one login group, with at most {MAX_VALUE_LENGTH} characters")
    return value


class GroupRule(BaseModel):
    """Whoever is in this group of the sign-in provider."""

    model_config = ConfigDict(extra="forbid")
    group: ClaimValue

    _check_group = field_validator("group")(login_group_name)


class ClaimRule(BaseModel):
    """Whoever has this value in this claim of the ID token."""

    model_config = ConfigDict(extra="forbid")
    claim: ClaimValue
    value: ClaimValue

    @field_validator("claim")
    @classmethod
    def _check_claim(cls, name: str) -> str:
        if name.split(".", 1)[0] in _NO_PROOF:
            raise ValueError(f"The claim {name} does not show that somebody may join")
        return name


JoinRule = GroupRule | ClaimRule


def claim_values(claims: dict[str, Any], name: str) -> list[str]:
    """The values of a claim as text: of the one called ``name``, or nested as in ``a.b``."""
    value: Any = claims.get(name)
    if value is None and "." in name:
        value = claims
        for part in name.split("."):
            value = value.get(part) if isinstance(value, dict) else None
    values = value if isinstance(value, list) else [value]
    return [
        str(item).lower() if isinstance(item, bool) else str(item)
        for item in values[:_MAX_VALUES]
        if isinstance(item, str | int)
    ]


def is_in_group(groups: Iterable[str], wanted: str) -> bool:
    """Whether ``wanted`` is among the groups. Paths such as ``/town`` (Keycloak)
    include the groups below them, such as ``/town/admins``."""
    below = wanted.rstrip("/") + "/"
    return any(
        group == wanted or (wanted.startswith("/") and group.startswith(below)) for group in groups
    )


def may_join(rule: dict[str, str], claims: dict[str, Any], groups_claim: str) -> bool:
    """Whether the stored join rule of a tenant (see ``JoinRule``) admits this login."""
    if "group" in rule:
        return is_in_group(claim_values(claims, groups_claim), rule["group"])
    return rule["value"] in claim_values(claims, rule["claim"])


def describe_claims(
    claims: dict[str, Any], groups_claim: str, *, trust_email: bool
) -> dict[str, Any]:
    """What arrived with a test sign-in, for the administrator who started it."""
    shown = {
        name: [value[:MAX_VALUE_LENGTH] for value in claim_values(claims, name)[:50]]
        for name in sorted(claims)
        if name not in _NO_PROOF and name not in ("sub", groups_claim)
    }
    return {
        "email": claims["email"] if isinstance(claims.get("email"), str) else None,
        "email_verified": claims.get("email_verified") is True or trust_email,
        "groups_claim": groups_claim,
        "groups": sorted(claim_values(claims, groups_claim)),
        "other_claims": {name: values for name, values in shown.items() if values},
    }
