from __future__ import annotations

import asyncio
from typing import Any

import aiohttp

from wotbot.auth.actor import OPERATOR, current_actor
from wotbot.catalog.sharing import require_usable_thing, require_writable_property
from wotbot.clients._base import setting_value as _setting_value
from wotbot.core.config import Settings
from wotbot.tenants.context import current_tenant_id
from wotbot.tenants.thing_ids import (
    internal_thing_id,
    parse_internal_thing_id,
    plain_thing_id,
    without_internal_ids,
)
from wotbot.tenants.visibility import ThingNotVisibleError, require_visible_thing


def subscriber() -> str:
    """Whose subscriptions the caller starts, sees and stops.

    The runtime keeps one subscription per namespace and target, and anyone who
    knows a subscription's ID could otherwise stop it or read its events. Each
    caller therefore subscribes in their own namespace: the user (or API key) in
    the tenant they act in. The operator's is empty and may reach every one.
    """
    actor = current_actor()
    if actor == OPERATOR:
        return ""
    tenant = current_tenant_id()
    if actor is not None and actor.view_subscriber:
        return f"view:{tenant}:{actor.view_subscriber}"
    # Personal keys also carry their owner's user ID for Thing sharing.
    if actor is not None and actor.api_key_id:
        return f"key:{tenant}:{actor.api_key_id}"
    if actor is not None and actor.user_id:
        return f"user:{tenant}:{actor.user_id}"
    return f"tenant:{tenant}"


def _namespace(given: str | None) -> str | None:
    owner = subscriber()
    if not owner:
        return given
    return f"{owner}|{given}" if given else owner


def _with_plain_ids(answer: dict[str, Any]) -> dict[str, Any]:
    """The runtime's answer with the Thing IDs the caller knows.

    Only where the runtime puts them, never in what a device returned.
    """
    plain = {
        key: plain_thing_id(value) if key in {"thing_id", "thingId"} else value
        for key, value in answer.items()
    }
    if isinstance(plain.get("subscription"), dict):
        plain["subscription"] = _with_plain_ids(plain["subscription"])
    return plain


class WotRuntimeClient:
    """Calls the WoT runtime, which knows Things of all tenants by internal IDs."""

    def __init__(self, settings: Settings | Any) -> None:
        self._base_url = str(
            _setting_value(
                settings,
                "WOT_RUNTIME_URL",
                "wot_runtime_url",
                default="http://localhost:3003",
            )
        ).rstrip("/")
        token = _setting_value(
            settings,
            "WOT_RUNTIME_API_TOKEN",
            "wot_runtime_api_token",
        )
        self._headers = {"Authorization": f"Bearer {token}"} if token else {}
        self._default_timeout = aiohttp.ClientTimeout(
            total=_setting_value(
                settings,
                "WOT_RUNTIME_TIMEOUT_SECONDS",
                "wot_runtime_timeout_seconds",
                default=15,
            )
        )
        self._subscription_timeout = aiohttp.ClientTimeout(
            total=_setting_value(
                settings,
                "WOT_RUNTIME_SUBSCRIPTION_TIMEOUT_SECONDS",
                "wot_runtime_subscription_timeout_seconds",
                default=20,
            )
        )
        self._action_timeout = aiohttp.ClientTimeout(
            total=_setting_value(
                settings,
                "WOT_RUNTIME_ACTION_TIMEOUT_SECONDS",
                "wot_runtime_action_timeout_seconds",
                default=135,
            )
        )

    async def get_runtime_health(self) -> dict[str, Any]:
        return await self._request("GET", "/health")

    @staticmethod
    async def _require_visible(thing_id: str) -> None:
        # The runtime itself sees every tenant, so check the caller's first.
        await asyncio.to_thread(require_visible_thing, thing_id)

    @staticmethod
    async def _require_usable(thing_id: str) -> None:
        # Writing and acting need the Thing shared for use (or managing it).
        from wotbot.tenants.policy import refresh

        (await refresh()).require("thing_operations")
        await asyncio.to_thread(require_usable_thing, thing_id)

    async def subscription_status(self, subscription_id):
        return await self._request(
            "POST", "/runtime/subscription-status", {"subscription_id": subscription_id}
        )

    @staticmethod
    def _owns_status(status: dict[str, Any]) -> bool:
        owner = subscriber()
        if not isinstance(status, dict) or not status.get("exists"):
            return False
        namespace = str(status.get("namespace") or "")
        return not owner or namespace == owner or namespace.startswith(owner + "|")

    async def owns_subscription(self, subscription_id: str) -> bool:
        # Cancellation must remain possible after losing access to the Thing.
        return not subscriber() or self._owns_status(
            await self.subscription_status(subscription_id)
        )

    async def readable_subscription(self, subscription_id: str) -> str | None:
        status = await self.subscription_status(subscription_id)
        if not self._owns_status(status):
            return None
        thing_id = status.get("thingId")
        if not isinstance(thing_id, str) or not thing_id:
            return None
        try:
            await self._require_visible(thing_id)
        except ThingNotVisibleError:
            return None
        return thing_id

    async def describe_endpoint(self, *, url: str) -> dict[str, Any]:
        return await self._request("POST", "/runtime/describe-endpoint", {"url": url})

    async def read_property(
        self,
        *,
        thing_id: str,
        property_name: str,
        uri_variables: dict[str, Any] | None = None,
        form_index: int | None = None,
    ) -> dict[str, Any]:
        await self._require_visible(thing_id)
        return await self._request(
            "POST",
            "/runtime/read-property",
            {
                "thing_id": internal_thing_id(thing_id),
                "property_name": property_name,
                "uri_variables": uri_variables or {},
                "form_index": form_index,
            },
        )

    async def write_property(
        self,
        *,
        thing_id: str,
        property_name: str,
        value: Any,
        value_content_type: str | None = None,
        value_base64: str | None = None,
        uri_variables: dict[str, Any] | None = None,
        form_index: int | None = None,
    ) -> dict[str, Any]:
        await self._require_usable(thing_id)
        await asyncio.to_thread(require_writable_property, thing_id, property_name)
        return await self._request(
            "POST",
            "/runtime/write-property",
            {
                "thing_id": internal_thing_id(thing_id),
                "property_name": property_name,
                "value": value,
                "value_content_type": value_content_type,
                "value_base64": value_base64,
                "uri_variables": uri_variables or {},
                "form_index": form_index,
            },
        )

    async def invoke_action(
        self,
        *,
        thing_id: str,
        action_name: str,
        input: Any = None,
        input_content_type: str | None = None,
        input_base64: str | None = None,
        uri_variables: dict[str, Any] | None = None,
        form_index: int | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        await self._require_usable(thing_id)
        return await self._request(
            "POST",
            "/runtime/invoke-action",
            {
                "thing_id": internal_thing_id(thing_id),
                "action_name": action_name,
                "input": input,
                "input_content_type": input_content_type,
                "input_base64": input_base64,
                "uri_variables": uri_variables or {},
                "form_index": form_index,
                "idempotency_key": idempotency_key,
            },
            timeout=self._action_timeout,
        )

    async def observe_property(
        self,
        *,
        thing_id: str,
        property_name: str,
        uri_variables: dict[str, Any] | None = None,
        form_index: int | None = None,
        subscription_namespace: str | None = None,
    ) -> dict[str, Any]:
        await self._require_visible(thing_id)
        return await self._request(
            "POST",
            "/runtime/observe-property",
            {
                "thing_id": internal_thing_id(thing_id),
                "property_name": property_name,
                "uri_variables": uri_variables or {},
                "form_index": form_index,
                "subscription_namespace": _namespace(subscription_namespace),
            },
            timeout=self._subscription_timeout,
        )

    async def subscribe_event(
        self,
        *,
        thing_id: str,
        event_name: str,
        subscription_input: Any = None,
        subscription_input_content_type: str | None = None,
        subscription_input_base64: str | None = None,
        uri_variables: dict[str, Any] | None = None,
        form_index: int | None = None,
        subscription_namespace: str | None = None,
    ) -> dict[str, Any]:
        await self._require_visible(thing_id)
        return await self._request(
            "POST",
            "/runtime/subscribe-event",
            {
                "thing_id": internal_thing_id(thing_id),
                "event_name": event_name,
                "subscription_input": subscription_input,
                "subscription_input_content_type": subscription_input_content_type,
                "subscription_input_base64": subscription_input_base64,
                "uri_variables": uri_variables or {},
                "form_index": form_index,
                "subscription_namespace": _namespace(subscription_namespace),
            },
            timeout=self._subscription_timeout,
        )

    async def remove_subscription(
        self,
        *,
        subscription_id: str,
        cancellation_input: Any = None,
        cancellation_input_content_type: str | None = None,
        cancellation_input_base64: str | None = None,
    ) -> dict[str, Any]:
        # Someone else's subscription looks the same as one that does not exist.
        if not await self.owns_subscription(subscription_id):
            return {"removed": False}
        return await self._request(
            "POST",
            "/runtime/remove-subscription",
            {
                "subscription_id": subscription_id,
                "cancellation_input": cancellation_input,
                "cancellation_input_content_type": cancellation_input_content_type,
                "cancellation_input_base64": cancellation_input_base64,
            },
            timeout=self._subscription_timeout,
        )

    async def renew_subscription(self, *, subscription_id: str) -> dict[str, Any]:
        """Extend the idle lease of one of the caller's subscriptions.

        Only while the caller may still read its Thing: otherwise it lapses.
        """
        if not await self.readable_subscription(subscription_id):
            return {"renewed": False}
        return await self._request(
            "POST", "/runtime/renew-subscription", {"subscription_id": subscription_id}
        )

    async def _request(
        self,
        method: str,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: aiohttp.ClientTimeout | None = None,
    ) -> dict[str, Any]:
        url = f"{self._base_url}{path}"
        request_timeout = timeout or self._default_timeout

        async with (
            aiohttp.ClientSession(timeout=request_timeout) as session,
            session.request(
                method,
                url,
                json=payload,
                headers=self._headers,
            ) as response,
        ):
            data = await response.json(content_type=None)
            if response.status >= 400:
                detail = data.get("detail") if isinstance(data, dict) else None
                if isinstance(detail, str):
                    detail = without_internal_ids(detail, current_tenant_id())
                if not detail and response.status == 413:
                    detail = "Request payload too large"
                raise ValueError(
                    detail or f"wot_runtime request failed with status {response.status}"
                )
            if not isinstance(data, dict):
                raise TypeError("wot_runtime returned a non-object response")
            if path == "/runtime/subscription-status" and isinstance(data.get("thingId"), str):
                # Check the tenant before discarding the internal prefix. An
                # identically named Thing may be visible in another tenant.
                target = parse_internal_thing_id(data["thingId"])
                if target and target[0] != current_tenant_id():
                    # Keep the handle available for operator cleanup.
                    data.pop("thingId")
            return _with_plain_ids(data)
