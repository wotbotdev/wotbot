# Browser validation

`create_web_interface` delivers a generated or edited panel only after it has loaded correctly in a real
browser. The separate `panel-validator` service does this; edits made directly through the panel API are
not checked.

## What is checked

The panel must

- load without runtime errors, console errors or failed resources
- report a `panelChecks` verdict in which every declared check passes
- show something other than a uniform, blank page

The validator takes a screenshot at 1000×650, resizes the same panel to 390×650 and takes another. It
clicks nothing, so controls remain untested, and it does not judge whether the content is right.

| Result | Meaning | What the agent does |
| --- | --- | --- |
| Failed | The panel is broken | Gets the diagnostics and may repair it |
| Inconclusive or unavailable | Timeout, dependency, device or validator outage | Stops retrying; no panel is delivered |

Each panel gets one attempt and two repairs per user turn (`PANEL_MAX_REPAIRS`). Changing the title or
data does not reset the count; success or a new user message does. Simultaneous panel calls in one turn
are rejected. A missing or expired export can be repaired; an unreachable executor cannot.

## Live device data

Panels can read real property values during validation: at most 20 reads, five seconds each, within the
panel's declared Things and properties. A failed read makes the result inconclusive, even if the panel
catches the error.

Writes, actions, observations and event subscriptions are blocked and reported as untested. Using one
while loading makes the result inconclusive. Panels should therefore use reads for their initial state.

## Visual review

If the main model accepts images (`OPENAI_MODEL_SUPPORTS_VISION=true`) or `PANEL_VISUAL_REVIEW_MODEL` names
one that does, that model looks at both screenshots for empty content, missing map tiles, visible errors, clipped labels and
overlap. Findings are **advisory** warnings: they never change the result or trigger a repair. An outage
is reported as unavailable, not as a clean review.

The model sees only the screenshots, which can contain device values. An override model runs on the same
endpoint. `PANEL_VISUAL_REVIEW_ENABLED=false` turns the review off. There is one request per review, limited to 30 seconds
and 2500 output tokens. The report records model, rubric version, latency, tokens and, if the provider
reports it, cost.

## Reports

Each attempt saves its diagnostics, checks, document hash and screenshots in Postgres (up to 128 KiB plus
4 MiB per screenshot). If saving fails, the panel is not delivered.

- `GET /api/panel-validation/{id}`
- `GET /api/panel-validation/{id}/screenshot?viewport=normal` or `narrow`

They need the panel read scope and do not serve reports from A2A and MCP conversations. Reports expire
after 30 days or with their conversation.

## Running the validator

Compose starts it and sets `PANEL_VALIDATOR_URL`, unless panels are [left out](../deployment/minimal.md). It uses the WoTBot image, which includes headless
Chromium. For a backend on the host, set `PANEL_VALIDATOR_URL=http://localhost:8919` and use the
development Compose override, or install it yourself:

```bash
pip install -e "apps/wotbot[browser]" && playwright install chromium
uvicorn wotbot.panels.browser_validator:app --host 127.0.0.1 --port 8919 \
  --ws-max-size 134217728
```

It runs one browser at a time with a 25-second limit. Up to four more requests wait as long as 30 seconds;
chart pictures may take only the first two places. Others are refused as busy.

## Isolation

- The validator has no backend credentials and no persistent storage. Property reads go over a WebSocket to
  the calling process, which holds the credentials; both ends check the panel's capabilities.
- Chromium keeps its sandbox. The host must support unprivileged user namespaces; otherwise validation
  fails.
- Chromium itself has no network or DNS. The validator fetches approved dependencies for it, so nothing a
  panel does, including WebRTC, reaches another server.
- The panel runs under the UI's CSP. Only approved HTTPS dependencies load, and redirects are checked before
  they are followed. The iframe's origin and sandbox flags match production; deployment-specific
  permissions and sign-in are not reproduced.
- Compose applies `deploy/panel-validator-seccomp.json`,
  [Playwright's profile](https://github.com/microsoft/playwright/blob/v1.63.0/utils/docker/seccomp_profile.json)
  plus `chroot`. With another Compose project directory, set `PANEL_VALIDATOR_SECCOMP_PROFILE` to its
  absolute path.

See [panel browser tests](../development/panel-tests.md) for the regression tests.
