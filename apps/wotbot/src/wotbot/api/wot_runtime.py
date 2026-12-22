"""The Thing API: reading, writing, invoking and subscribing over HTTP.

The agent reaches the runtime via :class:`WotRuntimeClient` directly. These
routes wrap the same client for everyone else: generated panels in the browser,
code the agent runs (with a run token), and external software with an API key.
The privileged ``WOT_RUNTIME_API_TOKEN`` never leaves the backend. An SSE
endpoint relays observe/subscribe deliveries from the ``wot_runtime_events``
stream.

Authorization reuses the registry user scopes: reads/observes require
``things:read``; writes/invocations require ``things:operate`` and the Thing
shared for use (or the right to manage Things). Panels name themselves
(``?panel=``): their calls are limited to what the panel may do for that person
(``wotbot.panels.opening``), and each write or action is recorded.

Subscriptions belong to whoever started them and lapse after an idle period
(``WOT_SUBSCRIPTION_IDLE_TTL_SECONDS`` in the runtime). Subscribing again,
``/renew-subscription`` and an open ``/events`` stream extend them. The stream
sends a ``subscription_ended`` event for each one that is gone.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import Awaitable
from datetime import datetime
from time import monotonic
from typing import Any

import redis.asyncio as redis
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from wotbot.auth import User, require_scopes, require_user
from wotbot.auth.dependencies import require_identity, stream_guard
from wotbot.auth.providers import get_current_user
from wotbot.clients.wot_runtime import WotRuntimeClient
from wotbot.core.database import get_session_factory
from wotbot.core.settings import Settings
from wotbot.core.time import utc_now
from wotbot.panels.opening import OpenPanel
from wotbot.panels.validate import interaction_allowed
from wotbot.runtime_events import decode_runtime_payload, parse_runtime_stream_fields
from wotbot.tenants.audit import audit
from wotbot.tenants.context import current_tenant_id
from wotbot.tenants.visibility import ThingNotVisibleError, require_visible_thing

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/wot/runtime", tags=["wot-runtime"])

# Stream event types worth relaying to a live interface.
_RELAYED_EVENT_TYPES = {"property_observed", "event_received"}
_SSE_BLOCK_MS = 15000
# Recheck readability periodically even when leases have no expiry.
_MAX_RENEW_INTERVAL_SECONDS = 300.0


def _check_view(request: Request, user: User, op: str, thing_id: str, name: str) -> None:
    view = getattr(request.state, "view", None)
    if view is None and user.auth_type != "view":
        return
    if thing_id not in (user.things or ()):
        detail = "Thing not found"
        if isinstance(view, OpenPanel):
            detail = (
                "This panel cannot reach the device for you: you have no access to it, "
                "or the panel's creator has lost theirs."
            )
        raise HTTPException(404, detail)
    if view is None or not interaction_allowed(view.capabilities, op, thing_id, name):
        raise HTTPException(403, "Operation not permitted by this panel")


def _may_operate(request: Request, user: User = Depends(require_user)) -> User:
    if (
        isinstance(getattr(request.state, "view", None), OpenPanel)
        and "things:operate" not in user.scopes
    ):
        raise HTTPException(
            403,
            "This panel cannot operate devices for you: it is shared with you to view, "
            "or you or its creator may not operate them.",
        )
    return require_scopes(["things:operate"])(user)


def _record_operation(request: Request, op: str, thing_id: str, name: str) -> None:
    """Note who operates a device through which panel, before it happens.

    The call itself runs with the identity of the panel's creator.
    """
    view = getattr(request.state, "view", None)
    if not isinstance(view, OpenPanel):
        return
    factory = getattr(request.app.state, "orm_session_factory", None) or get_session_factory()
    with factory() as session, session.begin():
        audit(
            session,
            request,
            view.viewer,
            f"panel.{op}",
            view.viewer.tenant_id,
            f"{view.panel_id} {thing_id} {name}",
            outcome="requested",
        )


def _runtime_client(request: Request) -> WotRuntimeClient:
    settings = getattr(request.app.state, "settings", None) or Settings()
    return WotRuntimeClient(settings)


class ReadPropertyBody(BaseModel):
    thing_id: str
    property_name: str
    uri_variables: dict[str, Any] | None = None
    form_index: int | None = None


class WritePropertyBody(BaseModel):
    thing_id: str
    property_name: str
    value: Any = None
    value_content_type: str | None = None
    value_base64: str | None = None
    uri_variables: dict[str, Any] | None = None
    form_index: int | None = None


class InvokeActionBody(BaseModel):
    thing_id: str
    action_name: str
    input: Any = None
    input_content_type: str | None = None
    input_base64: str | None = None
    uri_variables: dict[str, Any] | None = None
    form_index: int | None = None
    idempotency_key: str | None = None


class ObservePropertyBody(BaseModel):
    thing_id: str
    property_name: str
    uri_variables: dict[str, Any] | None = None
    form_index: int | None = None


class SubscribeEventBody(BaseModel):
    thing_id: str
    event_name: str
    subscription_input: Any = None
    subscription_input_content_type: str | None = None
    subscription_input_base64: str | None = None
    uri_variables: dict[str, Any] | None = None
    form_index: int | None = None


class RenewSubscriptionBody(BaseModel):
    subscription_id: str


class RemoveSubscriptionBody(BaseModel):
    subscription_id: str
    cancellation_input: Any = None
    cancellation_input_content_type: str | None = None
    cancellation_input_base64: str | None = None


async def _call[T](coro: Awaitable[T]) -> T:
    try:
        return await coro
    except LookupError as exc:  # Thing not visible in the caller's tenant
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:  # Thing shared with the caller only to view
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except Exception as exc:  # pragma: no cover - transport/connection failures
        logger.warning("wot-runtime proxy call failed: %s", exc)
        raise HTTPException(status_code=503, detail="wot-runtime is unavailable") from exc


@router.post("/read-property")
async def read_property(
    body: ReadPropertyBody,
    request: Request,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    _check_view(request, _user, "readProperty", body.thing_id, body.property_name)
    return await _call(
        _runtime_client(request).read_property(
            thing_id=body.thing_id,
            property_name=body.property_name,
            uri_variables=body.uri_variables,
            form_index=body.form_index,
        )
    )


# Writing and acting need things:operate and the Thing shared for use (or the
# right to manage Things); the runtime client checks the share.
@router.post("/write-property")
async def write_property(
    body: WritePropertyBody,
    request: Request,
    _user: User = Depends(_may_operate),
) -> dict[str, Any]:
    _check_view(request, _user, "writeProperty", body.thing_id, body.property_name)
    await asyncio.to_thread(
        _record_operation, request, "writeProperty", body.thing_id, body.property_name
    )
    return await _call(
        _runtime_client(request).write_property(
            thing_id=body.thing_id,
            property_name=body.property_name,
            value=body.value,
            value_content_type=body.value_content_type,
            value_base64=body.value_base64,
            uri_variables=body.uri_variables,
            form_index=body.form_index,
        )
    )


@router.post("/invoke-action")
async def invoke_action(
    body: InvokeActionBody,
    request: Request,
    _user: User = Depends(_may_operate),
) -> dict[str, Any]:
    _check_view(request, _user, "invokeAction", body.thing_id, body.action_name)
    await asyncio.to_thread(
        _record_operation, request, "invokeAction", body.thing_id, body.action_name
    )
    result = await _call(
        _runtime_client(request).invoke_action(
            thing_id=body.thing_id,
            action_name=body.action_name,
            input=body.input,
            input_content_type=body.input_content_type,
            input_base64=body.input_base64,
            uri_variables=body.uri_variables,
            form_index=body.form_index,
            idempotency_key=body.idempotency_key,
        )
    )
    challenge = _credential_challenge(result)
    if challenge is not None:
        raise HTTPException(status_code=428, detail=challenge)
    return result


def _credential_challenge(result: dict[str, Any]) -> dict[str, str] | None:
    candidate = result.get("result") or result.get("completed_result")
    if not isinstance(candidate, dict):
        return None
    payload = candidate.get("payload")
    value = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(value, dict) or value.get("status") not in {
        "credential_required",
        "credential_rejected",
    }:
        return None
    safe: dict[str, str] = {}
    for key in (
        "status",
        "owner_kind",
        "thing_id",
        "source_id",
        "security_name",
        "scheme",
        "message",
    ):
        if isinstance(value.get(key), str):
            safe[key] = value[key]
    required = {"status", "security_name", "scheme"}
    has_owner = "thing_id" in safe or (safe.get("owner_kind") == "source" and "source_id" in safe)
    return safe if required.issubset(safe) and has_owner else None


@router.post("/observe-property")
async def observe_property(
    body: ObservePropertyBody,
    request: Request,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    _check_view(request, _user, "observeProperty", body.thing_id, body.property_name)
    return await _call(
        _runtime_client(request).observe_property(
            thing_id=body.thing_id,
            property_name=body.property_name,
            uri_variables=body.uri_variables,
            form_index=body.form_index,
        )
    )


@router.post("/subscribe-event")
async def subscribe_event(
    body: SubscribeEventBody,
    request: Request,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    _check_view(request, _user, "subscribeEvent", body.thing_id, body.event_name)
    return await _call(
        _runtime_client(request).subscribe_event(
            thing_id=body.thing_id,
            event_name=body.event_name,
            subscription_input=body.subscription_input,
            subscription_input_content_type=body.subscription_input_content_type,
            subscription_input_base64=body.subscription_input_base64,
            uri_variables=body.uri_variables,
            form_index=body.form_index,
        )
    )


@router.post("/renew-subscription")
async def renew_subscription(
    body: RenewSubscriptionBody,
    request: Request,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    """Keep a subscription past its idle lease. Unknown or foreign ones: ``renewed: false``."""
    return await _call(
        _runtime_client(request).renew_subscription(subscription_id=body.subscription_id)
    )


@router.post("/remove-subscription")
async def remove_subscription(
    body: RemoveSubscriptionBody,
    request: Request,
    _user: User = Depends(require_scopes(["things:read"])),
) -> dict[str, Any]:
    return await _call(
        _runtime_client(request).remove_subscription(
            subscription_id=body.subscription_id,
            cancellation_input=body.cancellation_input,
            cancellation_input_content_type=body.cancellation_input_content_type,
            cancellation_input_base64=body.cancellation_input_base64,
        )
    )


async def _renew_all(runtime: WotRuntimeClient, subscription_ids: dict[str, str]) -> float:
    """Drop ended subscriptions and return the earliest monotonic renewal time."""
    # Each renewal makes its own HTTP requests. Bound concurrent connections
    # when one stream watches many subscriptions.
    slots = asyncio.Semaphore(8)

    async def renew(subscription_id: str) -> float:
        try:
            async with slots:
                result = await runtime.renew_subscription(subscription_id=subscription_id)
            if not result.get("renewed"):
                subscription_ids.pop(subscription_id, None)
            elif expires_at := result.get("expiresAt"):
                remaining = (datetime.fromisoformat(expires_at) - utc_now()).total_seconds()
                # Leave half the remaining lease for transport delays and retries.
                return monotonic() + max(0.1, remaining / 2)
        except Exception:  # the runtime may be restarting
            logger.warning("Renewing subscription %s failed", subscription_id, exc_info=True)
            return monotonic() + 1
        return float("inf")

    next_check = monotonic() + _MAX_RENEW_INTERVAL_SECONDS
    deadlines = await asyncio.gather(*(renew(identifier) for identifier in subscription_ids))
    return min([next_check, *deadlines])


def _ended_event(subscription_id: str) -> str:
    """Tells the client to subscribe again. Named, so ``onmessage`` never sees it."""
    return f"event: subscription_ended\ndata: {json.dumps({'subscriptionId': subscription_id})}\n\n"


async def _event_stream(
    request: Request,
    *,
    redis_url: str,
    stream: str,
    subscription_ids: dict[str, str],
    runtime: WotRuntimeClient,
    ended: list[str],
):
    client = redis.from_url(redis_url, decode_responses=True)
    allowed = stream_guard(request)
    try:
        # Resolve the tail once. Reusing "$" after a timeout would skip events
        # published during renewal, including the very first delivery.
        tail = await client.xrevrange(stream, count=1) if subscription_ids else []
        last_id = tail[0][0] if tail else "0-0"
        # Prime the SSE so the browser's EventSource opens promptly.
        yield ": connected\n\n"
        for identifier in ended:
            yield _ended_event(identifier)
        tenant = current_tenant_id()
        renew_at = 0.0
        while subscription_ids and not await request.is_disconnected():
            if monotonic() >= renew_at:
                before = list(subscription_ids)
                renew_at = await _renew_all(runtime, subscription_ids)
                for identifier in before:
                    if identifier not in subscription_ids:
                        yield _ended_event(identifier)
                if not subscription_ids:
                    break
            # BLOCK 0 would wait forever, even on a short lease.
            block_ms = min(_SSE_BLOCK_MS, max(1, int((renew_at - monotonic()) * 1000)))
            records = await client.xread({stream: last_id}, block=block_ms, count=20)
            if not await allowed():
                break
            if not records:
                continue
            for _stream_name, entries in records:
                for entry_id, fields in entries:
                    last_id = entry_id
                    event = parse_runtime_stream_fields(fields)
                    if event["event_type"] not in _RELAYED_EVENT_TYPES:
                        continue
                    identifier = event["subscription_id"]
                    thing_id = subscription_ids.get(identifier)
                    if not thing_id or event["thing_id"] != thing_id:
                        continue
                    try:
                        user = await require_identity(
                            request, await asyncio.to_thread(get_current_user, request)
                        )
                        if current_tenant_id() != tenant or "things:read" not in (
                            user.scopes or ()
                        ):
                            return
                        op = (
                            "observeProperty"
                            if event["event_type"] == "property_observed"
                            else "subscribeEvent"
                        )
                        _check_view(request, user, op, thing_id, event["name"])
                        await asyncio.to_thread(require_visible_thing, thing_id)
                    except HTTPException:
                        return
                    except ThingNotVisibleError:
                        del subscription_ids[identifier]
                        yield _ended_event(identifier)
                        continue
                    message = {
                        "eventType": event["event_type"],
                        "subscriptionId": event["subscription_id"],
                        "thingId": event["thing_id"],
                        "name": event["name"],
                        "timestamp": event["timestamp"],
                        "value": decode_runtime_payload(
                            event["payload_base64"], event["content_type"]
                        ),
                    }
                    yield f"data: {json.dumps(message)}\n\n"
    finally:
        await client.aclose()


@router.get("/events")
async def events(
    request: Request,
    subscriptions: str = Query(..., description="Comma-separated subscription ids."),
    _user: User = Depends(require_scopes(["things:read"])),
) -> StreamingResponse:
    subscription_ids = {s for s in (subscriptions or "").split(",") if s}
    if not subscription_ids:
        raise HTTPException(status_code=400, detail="No subscription ids provided")
    # Only the caller's own; others' are reported as if they had ended.
    client = _runtime_client(request)
    readable = {}
    for subscription_id in subscription_ids:
        thing_id = await _call(client.readable_subscription(subscription_id))
        if thing_id:
            readable[subscription_id] = thing_id

    settings = getattr(request.app.state, "settings", None) or Settings()
    generator = _event_stream(
        request,
        redis_url=settings.redis_url,
        stream=settings.wot_runtime_stream,
        subscription_ids=readable,
        runtime=client,
        ended=sorted(subscription_ids - readable.keys()),
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
