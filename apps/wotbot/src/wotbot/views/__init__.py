"""View links: a chart or picture of an agent result, viewable without signing in.

A view link is how a chat client or another application shows a result
WoTBot produced for one of its API keys. It needs no sign-in, so it works in a
browser tab, in an iframe of another site, and inside an MCP Apps host.

The link carries a signed token naming the artifact and the API key it was
made for. Nothing is stored for it. It works for a week after the result was made,
as long as the key is active and the artifact still exists, all checked on every
request. Revoking the key revokes all of its views, and changing the signing key
revokes every view at once.

View links reach no devices. Panels have none: people open them with their own
sign-in, or a host application shows them read-only for a person it vouches for
(``embeds.py``).
"""
