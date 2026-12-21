"""View links: a panel, chart or image of an agent result, viewable without signing in.

A view link is how a chat client or another application shows a result
WoTBot produced for one of its API keys. It needs no sign-in, so it works in a
browser tab, in an iframe of another site, and inside an MCP Apps host.

The link carries a signed token naming the artifact and the API key it was
made for. Nothing is stored for it, and it does not expire. It works as long
as the key is active, the artifact still exists and the key's owner may still
see it, all checked on every request. Revoking the key revokes all of its
views, and changing the signing key revokes every view at once.

A panel view acts with the rights of the key, limited to the Things the panel
declares, and may write properties or invoke actions only when the panel
declares those operations. The Thing shares are checked on every call, as for
any other caller.
"""
