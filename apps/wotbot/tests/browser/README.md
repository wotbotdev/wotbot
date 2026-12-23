# Panel browser tests

```bash
cd apps/wotbot
uv pip install -e '.[browser]'
.venv/bin/playwright install chromium
.venv/bin/python -m pytest tests/browser -m browser
```

See [Panel browser tests](../../../../docs/development/panel-tests.md) for what they
cover, the model evaluation and the manual checks.
