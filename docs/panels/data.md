# Data attachments

Panels can carry data computed by the agent, without the model copying it into the HTML.

1. Code in `run_code` exports the result with `save_artifact(..., mime_type="application/json")` or
   `"application/geo+json"`.
2. The agent passes the artifact ID to `create_web_interface` in `data`, a mapping from names to IDs.
3. The panel reads it synchronously with `window.panelData.read("areas")`. Each read returns a fresh
   copy; `panelData.names()` lists the names.

The backend checks size, checksum and strict JSON and stores the content apart from the HTML. The model
sees only references and metadata. A panel may have up to eight attachments, 8 MiB together. With
attached data it needs no Thing capabilities, unless it also makes live calls.

## Editing and retention

The tool returns reusable `panel-data-...` references in its `data` field. An edit that omits `data`
keeps the current ones; an explicit mapping replaces them. Restoring a version restores its references.

Saved versions keep their data even after the export expires or the conversation is deleted. Data no
panel uses expires with its export, and deleting a panel removes data nothing else uses. Access follows
the panel's.
