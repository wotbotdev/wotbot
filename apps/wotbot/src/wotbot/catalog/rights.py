"""Route guards for changing Things: for the tenant's admins and for group admins."""

from __future__ import annotations

from fastapi import Depends, HTTPException

from wotbot.auth import User, require_user
from wotbot.catalog.addressing import ThingInPath
from wotbot.catalog.sharing import require_thing_right
from wotbot.core.api_dependencies import SessionDep
from wotbot.core.scopes import GROUP_ADMIN_SCOPE


def manages_things(scope: str):
    """Admit whoever holds ``scope``, and group admins.

    Which Things the latter may change is for the route to check.
    """

    def _check(user: User = Depends(require_user)) -> User:
        if not {scope, GROUP_ADMIN_SCOPE}.intersection(user.scopes or []):
            raise HTTPException(status_code=403, detail=f"Missing required scopes: {scope}")
        return user

    return _check


def manages_this_thing(scope: str):
    """Admit whoever may do what ``scope`` grants with the Thing in the path."""

    def _check(
        thing_id: ThingInPath, session: SessionDep, user: User = Depends(manages_things(scope))
    ) -> User:
        require_thing_right(session, thing_id, scope)
        return user

    return _check
