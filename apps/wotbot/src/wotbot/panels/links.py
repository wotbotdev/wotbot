"""Addresses of saved panels. Opening one always needs a sign-in."""

from urllib.parse import quote, urlencode


def panel_links(settings, panel_id: str, tenant_id: str) -> dict[str, str]:
    """``panelUrl`` opens the panel in WoTBot, ``embedUrl`` shows only the panel.

    ``embedUrl`` is for the pages of sites in ``EMBED_FRAME_ANCESTORS``. It names
    the tenant so that people can be signed in there without choosing one.
    """
    origin = settings.public_ui_origin.rstrip("/")
    panel, tenant = quote(panel_id, safe=""), urlencode({"tenant": tenant_id})
    return {
        "panelUrl": f"{origin}/panels?panelId={panel}",
        "embedUrl": f"{origin}/embed/panels/{panel}?{tenant}",
    }
