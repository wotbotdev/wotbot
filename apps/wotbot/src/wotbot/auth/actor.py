"""Who the agent acts for in the current run, and with which rights.

The agent's tools run in-process, so the scope checks of the HTTP routes never
see them. Every entry point that starts an agent run binds an actor here (the
signed-in user, the API key that invoked A2A or MCP), and every
agent tool checks it before it does anything. Nothing bound means no rights: a
run whose entry point forgets to bind one fails closed.

The actor lives in a ``ContextVar``, like the active tenant, so it follows the
run into the tasks and threads it starts.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from wotbot.auth.models import User
from wotbot.core.scopes import ROLE_SCOPES


@dataclass(frozen=True)
class Actor:
    """The rights an agent run has, and whom it acts for."""

    scopes: frozenset[str]
    # The user account the run acts for, if any (a signed-in user or the owner
    # of an API key).
    user_id: str | None = None
    # The API key that invoked the run (A2A and MCP).
    api_key_id: str | None = None
    # An internal service. It works for everyone in a tenant, so it sees every
    # Thing there, whatever its scopes let it do with them.
    service: bool = False
    # Visibility inherited by sandboxed code independently of operation scopes.
    thing_manager: bool = False
    # A view link reaches only the Things of the panel it shows; None: no limit.
    things: frozenset[str] | None = None
    view_subscriber: str | None = None

    def can(self, *scopes: str) -> bool:
        return all(scope in self.scopes for scope in scopes)

    def reaches(self, thing_id: str) -> bool:
        return self.things is None or thing_id in self.things


# The operator: the UI server's own internal key (no-login mode) and work that
# belongs to nobody in particular.
OPERATOR = Actor(scopes=frozenset(ROLE_SCOPES["admin"]))

_current_actor: ContextVar[Actor | None] = ContextVar("wotbot_actor", default=None)
# What ``current_actor`` returns when nothing is bound. Always None in the
# service; the test suite sets it to OPERATOR for tests that call tools directly.
_unbound: Actor | None = None


def actor_for(principal: User) -> Actor:
    """The actor for an authenticated principal (session user or API key)."""
    return Actor(
        scopes=frozenset(principal.scopes or ()),
        user_id=principal.account_id,
        api_key_id=principal.api_key_id,
        service=principal.auth_type == "service",
        thing_manager=principal.thing_manager,
        things=principal.things,
        view_subscriber=principal.view_subscriber,
    )


def actor_for_caller(caller: User | None) -> Actor:
    """The actor for a UI-facing route's caller (see ``authorize_ui_caller``).

    ``None`` there means the UI server's own internal key, which in no-login
    mode acts for the operator.
    """
    return OPERATOR if caller is None else actor_for(caller)


def current_actor() -> Actor | None:
    return _current_actor.get() or _unbound


def bind_actor(actor: Actor) -> None:
    """Set the actor for the rest of the current task, without restoring it.

    Only for task entry points that own their context, as with ``bind_tenant``.
    """
    _current_actor.set(actor)


@contextmanager
def actor_scope(actor: Actor) -> Iterator[Actor]:
    """Act as ``actor`` in the enclosed block; scopes nest and restore on exit."""
    token = _current_actor.set(actor)
    try:
        yield actor
    finally:
        _current_actor.reset(token)
