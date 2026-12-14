#!/usr/bin/env node
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

process.chdir(join(import.meta.dirname, '..'));
const read = (file) => readFileSync(file, 'utf8').trim();
const license = read('LICENSE');
const notice = read('NOTICE.md');
const thirdParty = read('THIRD_PARTY_NOTICES.md');

function source() {
  assert.match(license, /^MIT License\s+Copyright .*DFKI/);
  assert(notice.includes(license.split('\n')[2]));
  for (const [, file] of thirdParty.matchAll(/\]\((licenses\/[^)]+\.txt)\)/g)) {
    assert(read(file), file);
  }
  for (const [id, marker] of [
    ['Apache-2.0', 'Version 2.0, January 2004'],
    ['W3C-2023', 'W3C Software and Document License'],
    ['CC-BY-4.0', 'Creative Commons Attribution 4.0'],
    ['MPL-2.0', 'Mozilla Public License Version 2.0'],
    ['GPL-2.0', 'Version 2, June 1991'],
    ['GPL-3.0', 'Version 3, 29 June 2007'],
    ['LGPL-2.0', 'Version 2, June 1991'],
    ['LGPL-2.1', 'Version 2.1, February 1999'],
    ['LGPL-3.0', 'Version 3, 29 June 2007'],
    ['GCC-exception-3.1', 'GCC RUNTIME LIBRARY EXCEPTION'],
  ]) {
    const file = 'licenses/' + id + '.txt';
    assert(thirdParty.includes(file) && read(file).includes(marker), file);
  }
  assert.equal(
    read('licenses/Playwright.txt'),
    read('deploy/panel-validator-seccomp.LICENSE'),
  );
  for (const app of ['ui', 'virtual-servient', 'wot-runtime']) {
    assert.equal(
      JSON.parse(read('apps/' + app + '/package.json')).license,
      'MIT',
    );
    assert.equal(
      JSON.parse(read('apps/' + app + '/package-lock.json')).packages['']
        .license,
      'MIT',
    );
  }
  for (const app of ['wotbot', 'code-executor']) {
    assert.match(read('apps/' + app + '/pyproject.toml'), /^license = "MIT"$/m);
  }
}

function inventory(file, app) {
  const data = JSON.parse(read(file));
  assert.equal(data.project, license);
  assert.equal(data.notice, notice);
  assert.equal(data.thirdParty, thirdParty);
  for (const [key, ids] of Object.entries(data.packages)) {
    assert(
      ids.length &&
        ids.every((id) => Number.isInteger(id) && data.texts[id]?.trim()),
      key,
    );
  }
  const lock = JSON.parse(read('apps/' + app + '/package-lock.json'));
  for (const [dir, pkg] of Object.entries(lock.packages)) {
    if (!dir || pkg.dev || pkg.optional) continue;
    const key = dir.split('node_modules/').pop() + '@' + pkg.version;
    assert(data.packages[key], 'Missing package ' + key);
  }
  const checks =
    app === 'ui'
      ? [
          ['Geist and Geist Mono', 'Geist-OFL'],
          ['shadcn/ui', 'shadcn'],
          ['Kenney Interface Sounds', 'CC0-1.0'],
        ]
      : [
          ['@node-wot/core@0.9.2', 'Thingweb-NOTICE'],
          ['@node-wot/core@0.9.2', 'W3C-20150513'],
        ];
  for (const [key, terms] of checks) {
    assert(
      data.packages[key]?.some(
        (id) => data.texts[id] === read('licenses/' + terms + '.txt'),
      ),
      key,
    );
  }
}

// Inspect a stopped container so checks never run the application's entrypoint.
function image(app, ref) {
  assert(app && ref, 'Provide an app and image reference');
  const docker = (...args) =>
    execFileSync('docker', args, { encoding: 'utf8' }).trim();
  const temp = mkdtempSync(join(tmpdir(), 'wotbot-notices-'));
  let id;
  try {
    id = docker('create', '--pull=never', ref);
    const copy = (path) => docker('cp', id + ':' + path, temp);
    copy('/usr/share/doc/wotbot/.');
    for (const file of [
      'LICENSE',
      'NOTICE.md',
      'THIRD_PARTY_NOTICES.md',
      'licenses',
    ]) {
      execFileSync('diff', ['-r', file, join(temp, file)], {
        stdio: 'inherit',
      });
    }
    if (app === 'wotbot' || app === 'code-executor') {
      copy('/usr/local/lib/python3.12/LICENSE.txt');
      const site = '/usr/local/lib/python3.12/site-packages/';
      copy(site + 'certifi/core.py');
      if (app === 'wotbot') {
        copy(site + 'psycopg/__init__.py');
        copy(site + 'wotbot/catalog/td-schema.json');
        assert.equal(
          read(join(temp, 'td-schema.json')),
          read('apps/wotbot/src/wotbot/catalog/td-schema.json'),
        );
      }
    } else {
      copy('/usr/local/LICENSE');
      if (app === 'ui') copy('/app/public/licenses.json');
      inventory(join(temp, 'licenses.json'), app);
    }
  } finally {
    rmSync(temp, { recursive: true, force: true });
    if (id) docker('rm', '-v', id);
  }
}

const [, , mode, app, ref] = process.argv;
switch (mode) {
  case 'source':
    source();
    break;
  case 'compose':
    assert.equal(JSON.parse(read(0))['x-wotbot-license']?.trim(), license);
    break;
  case 'web':
    inventory('apps/ui/public/licenses.json', 'ui');
    break;
  case 'image':
    image(app, ref);
    break;
  default:
    throw new Error('Specify source, compose, web or image <app> <ref>');
}
console.log('License checks passed for', app || mode);
