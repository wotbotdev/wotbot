// Run from an npm service after npm ci. Next's standalone output omits many
// package files, so collect their terms before bundling or pruning the tree.
import assert from 'node:assert/strict';
import {
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  writeFileSync,
} from 'node:fs';
import { dirname, join, resolve } from 'node:path';

const docs =
  process.argv[2] ||
  process.env.WOTBOT_DOCS_DIR ||
  resolve(import.meta.dirname, '..');
const read = (file) => readFileSync(file, 'utf8').trim();
const document = (file) => read(join(docs, file));
const { name, packages: locked } = JSON.parse(read('package-lock.json'));
const ui = name === 'ui';

// Recheck the upstream terms when updating these packages.
const supplements = {
  '@bufbuild/protobuf@1.10.1': ['Apache-2.0', 'npm/googleproto'],
  '@cfworker/json-schema@4.1.1': ['npm/cfworker', 'npm/cfworker-3p'],
  '@rjsf/core@6.6.2': ['Apache-2.0'],
  '@rjsf/shadcn@6.6.2': ['Apache-2.0', 'npm/rjsf-shadcn'],
  '@rjsf/utils@6.6.2': ['Apache-2.0'],
  '@rjsf/validator-ajv8@6.6.2': ['Apache-2.0'],
  '@uiw/codemirror-extensions-basic-setup@4.25.10': ['npm/uiw'],
  '@uiw/react-codemirror@4.25.10': ['npm/uiw'],
  'byte-length@1.0.2': ['npm/byte-length'],
  'embla-carousel@8.6.0': ['npm/embla'],
  'embla-carousel-react@8.6.0': ['npm/embla'],
  'embla-carousel-reactive-utils@8.6.0': ['npm/embla'],
  'js-tiktoken@1.0.21': ['npm/tiktoken'],
  'langsmith@0.5.15': ['npm/langsmith'],
  'react-remove-scroll-bar@2.3.8': ['npm/remove-scroll'],
  'tr46@0.0.3': ['npm/tr46'],
  'uritemplate@0.3.4': ['npm/uritemplate'],
  'use-composed-ref@1.4.0': ['npm/use-composed-ref'],
};

const packages = {};
const texts = new Map();
function add(key, entries) {
  assert(entries.length, 'Missing license for ' + key);
  const ids = new Set(packages[key]);
  for (const text of entries) {
    assert(text, 'Empty license for ' + key);
    if (!texts.has(text)) texts.set(text, texts.size);
    ids.add(texts.get(text));
  }
  packages[key] = [...ids];
}

const terms = (file) => document('licenses/' + file + '.txt');
const css = new Set([
  'node_modules/tailwindcss',
  'node_modules/@tailwindcss/typography',
]);
for (const [dir, entry] of Object.entries(locked)) {
  if (!dir || (entry.dev && !css.has(dir))) continue;
  if (entry.optional && !existsSync(dir)) continue;
  const pkg = JSON.parse(read(join(dir, 'package.json')));
  const key = pkg.name + '@' + pkg.version;
  assert.equal(pkg.version, entry.version, 'Reinstall dependencies for ' + key);
  const license = pkg.license || pkg.licenses?.[0]?.type;
  assert(license, 'Missing license identifier for ' + key);
  const files = readdirSync(dir);
  const entries = files
    .filter((f) => /^(licen[cs]es?|copying)([.-]|$)/i.test(f))
    .map((file) => read(join(dir, file)));
  if (supplements[key]) entries.push(...supplements[key].map(terms));
  if (license === 'EPL-2.0 OR W3C-20150513') {
    entries.push(
      terms('EPL-2.0'),
      terms('W3C-20150513'),
      terms('Thingweb-NOTICE'),
    );
  } else if (license === 'W3C-20150513') {
    entries.push(terms('W3C-20150513'));
  } else if (/^@next\/(env|swc-.*)@16\.2\.1$/.test(key)) {
    entries.push(read('node_modules/next/license.md'));
  } else if (key === 'client-only@0.0.1') {
    entries.push(read('node_modules/react/LICENSE'));
  } else if (/^@img\/sharp-libvips-.*@1\.2\.4$/.test(key)) {
    entries.push(
      terms('sharp-libvips-NOTICES'),
      terms('LGPL-3.0'),
      terms('GPL-3.0'),
      terms('MPL-2.0'),
    );
  } else {
    assert(!/GPL/i.test(license), 'Review source distribution for ' + key);
  }
  // Some Node packages put their complete MIT terms in the README.
  if (!entries.length) {
    const file = files.find((f) => /^readme\.md$/i.test(f));
    const text = file && read(join(dir, file));
    if (
      text?.includes('Permission is hereby granted') &&
      text.includes('THE SOFTWARE IS PROVIDED')
    ) {
      entries.push(text);
    }
  }
  add(key, entries);
  if (key === 'node-mbus@2.2.6') {
    add(key, [
      read(join(dir, 'libmbus/LICENSE')),
      read(join(dir, 'libmbus/COPYING')),
    ]);
  }
  for (const file of files.filter((f) => /^notice([.-]|$)/i.test(f))) {
    add(key, [read(join(dir, file))]);
  }
}

if (ui) {
  add('Geist and Geist Mono', [terms('Geist-OFL')]);
  add('shadcn/ui', [terms('shadcn')]);
  add('Kenney Interface Sounds', [terms('CC0-1.0')]);
  // Next also ships dependencies inside its own distribution.
  const compiled = 'node_modules/next/dist/compiled';
  for (const file of readdirSync(compiled, { recursive: true }).sort()) {
    const path = file.replaceAll('\\', '/');
    if (/\/licen[cs]e(\.\w+)?$/i.test(path) || path.endsWith('.LEGAL.txt')) {
      const text = read(join(compiled, file));
      if (text)
        add('next/dist/compiled/' + path.slice(0, path.lastIndexOf('/')), [
          text,
        ]);
    }
  }
}

const data = {
  project: document('LICENSE'),
  notice: document('NOTICE.md'),
  thirdParty: document('THIRD_PARTY_NOTICES.md'),
  packages,
  texts: [...texts.keys()],
};
const output = ui ? 'public/licenses.json' : join(docs, 'licenses.json');
mkdirSync(dirname(output), { recursive: true });
writeFileSync(output, JSON.stringify(data, null, 2) + '\n');
console.log(
  'Collected notices for',
  Object.keys(packages).length,
  'entries in',
  output,
);
