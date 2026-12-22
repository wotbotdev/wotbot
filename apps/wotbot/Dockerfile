FROM python:3.12-slim

WORKDIR /app

COPY apps/wotbot/pyproject.toml ./
COPY apps/wotbot/src/ src/
RUN pip install --no-cache-dir '.[browser]'
# alembic.ini and migrations/ ship inside the installed package (see
# pyproject force-include), so no separate COPY is needed.

# The default image serves the API, agent workers and isolated panel validator.
# Keep the browser install in its own layer; validation only needs headless Chromium.
ENV PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
RUN playwright install --with-deps --only-shell chromium \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home validator

# Install local wheels after the browser layer. No runtime installation.
RUN --mount=type=bind,source=deploy/discovery-plugins,target=/plugins \
    set -- /plugins/*.whl; \
    if [ -f "$1" ]; then pip install --no-cache-dir --no-index "$@"; fi

COPY LICENSE NOTICE.md THIRD_PARTY_NOTICES.md /usr/share/doc/wotbot/
COPY licenses/ /usr/share/doc/wotbot/licenses/

EXPOSE 8123 8919

CMD ["wotbot", "serve"]
