# Third-party notices

Each WoTBot build uses a subset of the components below. The project
[MIT license](LICENSE) covers DFKI's original work. Keep upstream credits,
terms and warranty disclaimers with redistributed copies. Before distributing
a build, check the actual packages and versions in its layers and supply
corresponding source where required. Base images and Python dependencies
can change between builds.

## Catalog and device access

- `catalog/td-schema.json` includes material from the
  [Web of Things Thing Description validation schema](https://github.com/w3c/wot-thing-description/blob/main/validation/td-json-schema-validation.json)
  (1.1-24-May-2023). Copyright © 2023 World Wide Web Consortium.
  See the [W3C Software and Document License](licenses/W3C-2023.txt).
- The enrichment vocabulary uses names and identifiers from
  [SOSA](https://www.w3.org/ns/sosa/) (copyright 2017 W3C/OGC,
  [W3C 2015 license](licenses/W3C-20150513.txt)) and the
  [QUDT schema and units vocabulary](https://www.qudt.org/) by QUDT.org
  ([CC BY 4.0](licenses/CC-BY-4.0.txt)). WoTBot selects terms, adds aliases
  and classifies them for local lookup.
- The WoT runtime and virtual servient use
  [Eclipse Thingweb node-wot 0.9.2](https://github.com/eclipse-thingweb/node-wot/tree/v0.9.2)
  and the [Thing Model tools](https://github.com/eclipse-thingweb/td-tools).
  Copyright © Contributors to the Eclipse Foundation. See the
  [Thingweb notice](licenses/Thingweb-NOTICE.txt),
  [EPL 2.0](licenses/EPL-2.0.txt) or [W3C 2015 license](licenses/W3C-20150513.txt).
  The [WoT scripting type definitions](https://github.com/w3c/wot-scripting-api)
  by the W3C Web of Things Working Group use the W3C 2015 license.

## Browser and user interface

Production builds serve project credits, font terms, package versions and
license texts at `/licenses.json`. Each package refers to zero-based entries
in `texts`. The inventory includes installed production dependencies, which
can include server code, and build dependencies used for the UI's CSS.

- [shadcn/ui](https://github.com/shadcn-ui/ui) supplied the starting point
  for local UI components. See its [MIT license](licenses/shadcn.txt).
- [Geist](https://github.com/google/fonts/tree/main/ofl/geist) and
  [Geist Mono](https://github.com/google/fonts/tree/main/ofl/geistmono)
  by the Geist Project Authors share the [SIL Open Font License 1.1](licenses/Geist-OFL.txt).
- `open_004.ogg` and `switch_007.ogg` come from Kenney's
  [Interface Sounds](https://kenney.nl/assets/interface-sounds)
  ([CC0 1.0](licenses/CC0-1.0.txt)).
- [React JSON Schema Form](https://github.com/rjsf-team/react-jsonschema-form/blob/v6.6.2/LICENSE.md)
  is copyright 2015–2026 rjsf-team. The repository uses
  [Apache 2.0](licenses/Apache-2.0.txt). The shadcn package also declares MIT.
- [Protobuf-ES](https://github.com/bufbuild/protobuf-es/tree/v1.10.1)
  is copyright 2021–2024 Buf Technologies, Inc. It uses Apache 2.0 and
  includes [Google Protocol Buffers terms](licenses/npm/googleproto.txt).
- [caniuse-lite](https://github.com/browserslist/caniuse-lite) includes
  browser data from Alexis Deveria and contributors under CC BY 4.0.
- The Next.js server can load [sharp-libvips](https://github.com/lovell/sharp-libvips/tree/v1.2.4).
  See its [library notices](licenses/sharp-libvips-NOTICES.txt), the
  LGPL and the MPL below. The installed platform package records the
  library versions in `versions.json`.

## Node.js packages

The runtime and virtual servient retain installed dependencies in
`/app/node_modules` and an inventory in `/usr/share/doc/wotbot/licenses.json`.
The M-Bus binding includes the rSCADA libmbus library by Raditex Control
and contributors. Its BSD terms and credits are in `node-mbus/libmbus/LICENSE`
and `node-mbus/libmbus/COPYING`.

The [supplemental texts](licenses/npm/) cover packages that omit standalone
terms from their npm archives. Sources include
[CFWorker](https://github.com/cfworker/cfworker/blob/main/THIRD_PARTY_NOTICES.md),
[uiw](https://github.com/uiwjs/react-codemirror/blob/v4.25.10/LICENSE),
[Embla](https://github.com/davidjerleke/embla-carousel/blob/v8.6.0/LICENSE),
[LangSmith](https://github.com/langchain-ai/langsmith-sdk/blob/main/LICENSE),
[js-tiktoken](https://github.com/dqbd/tiktoken/blob/main/LICENSE),
[react-remove-scroll-bar](https://github.com/theKashey/react-remove-scroll-bar/blob/master/LICENSE)
and [tr46](https://github.com/Sebmaster/tr46.js/blob/master/LICENSE.md).
The MIT texts for [byte-length](https://github.com/DylanPiercey/byte-length),
[use-composed-ref](https://github.com/Andarist/use-composed-ref) and
[uritemplate](https://github.com/fxa/uritemplate-js) use the projects'
declared licenses and author credits.

## Optional discovery plugins

The separately distributed WoTBot discovery plugins include their own MIT
license, project notice and dependency notices. The Docker build keeps
these files in each installed wheel's `.dist-info/licenses/` directory.
See the plugin repository for credits and license texts for RDFLib and PyYAML.

## Python and browser automation

Python packages keep their metadata and included notices under
`/usr/local/lib/python3.12/site-packages`. This includes the separately
installed [Psycopg](https://github.com/psycopg/psycopg) packages under
[LGPL v3](licenses/LGPL-3.0.txt) and the [certifi](https://github.com/certifi/python-certifi)
certificate bundle under [MPL 2.0](licenses/MPL-2.0.txt).
The backend build also uses [orjson](https://pypi.org/project/orjson/),
[meteorjson](https://pypi.org/project/meteorjson/) and
[tqdm](https://github.com/tqdm/tqdm/blob/v4.70.1/LICENCE), which include
MPL-covered material. See the [tqdm credits](licenses/tqdm.txt) and the
license files in the installed distributions. Use the versions recorded
in the image's `.dist-info` directories to identify the matching sources.

The [Playwright 1.63.0 seccomp profile](https://github.com/microsoft/playwright/blob/v1.63.0/utils/docker/seccomp_profile.json)
includes portions copyright Microsoft Corporation and copyright 2017
Google Inc. WoTBot also permits `chroot`. See the accompanying
[Apache 2.0 terms](licenses/Playwright.txt). The backend installs Playwright's
headless Chromium distribution under `/opt/playwright`. Retain its own
[Chromium credits](https://www.chromium.org/chromium-projects/), including
`LICENSE.headless_shell` in the browser directory.

## Runtime and system packages

- The Dockerfiles use Debian-based Node.js and Python images. See the
  [Debian copyright files](https://www.debian.org/doc/debian-policy/ch-docs.html#copyright-information)
  under `/usr/share/doc`, the installed package database and
  [Debian sources](https://sources.debian.org/). The language runtimes carry
  upstream notices in `/usr/local/LICENSE` (Node.js) and
  `/usr/local/lib/python3.12/LICENSE.txt` (Python).
- GNU components come without warranty. See [GPL v2](licenses/GPL-2.0.txt),
  [GPL v3](licenses/GPL-3.0.txt), [Library GPL v2](licenses/LGPL-2.0.txt),
  [LGPL v2.1](licenses/LGPL-2.1.txt), [LGPL v3](licenses/LGPL-3.0.txt) and
  the [GCC Runtime Library Exception](licenses/GCC-exception-3.1.txt)
  where applicable. Users may replace LGPL libraries with compatible
  modified versions and reverse engineer the application to debug those changes.
- Compose pulls [PostgreSQL with pgvector](https://github.com/pgvector/pgvector)
  and [Valkey](https://github.com/valkey-io/valkey) separately. Each
  distribution carries its own terms.
