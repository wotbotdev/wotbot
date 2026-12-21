from fastapi import APIRouter, Depends

from wotbot.tenants.policy import current_policy, FEATURES
from wotbot.auth import User
from wotbot.auth.dependencies import require_identity, is_platform

router = APIRouter(prefix="/api", tags=["me"])


@router.get("/me")
def get_me(user: User = Depends(require_identity)) -> dict[str, object]:
    return {
        "user_id": user.user_id,
        "email": user.email,
        "preferred_username": user.preferred_username,
        "groups": user.groups,
        "scopes": user.scopes or [],
        "tenant_id": user.tenant_id,
        "tenant_title": None if is_platform(user) else current_policy().title,
        "context": "platform" if is_platform(user) else "tenant",
        "features": {}
        if is_platform(user)
        else {name: current_policy().allows(name) for name in FEATURES},
        "auth_type": user.auth_type,
        "role": user.role,
    }
