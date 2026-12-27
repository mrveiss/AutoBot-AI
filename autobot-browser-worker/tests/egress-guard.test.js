// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
'use strict';

/**
 * The worker's browser is never without the egress guard (#16562). The address policy itself is
 * tested with the proxy (autobot_shared/browser/egress_proxy_test.py).
 * Run: node --test autobot-browser-worker/tests/egress-guard.test.js
 */

const test = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const { EventEmitter } = require('node:events');
const {
  EgressGuard,
  GUARD_HEADER,
  PORTS_MARKER,
  assertWebUrl,
  guardedGoto,
} = require('../egress-guard');
const { SessionViews } = require('../session-store');

function fakeProxy(spawned, ports = { public: 4001, internal: 4002 }) {
  return (command, args) => {
    const child = new EventEmitter();
    child.stdout = new EventEmitter();
    child.stderr = new EventEmitter();
    child.kill = () => {};
    spawned.push({ command, args, child });
    setImmediate(() => child.stdout.emit('data', `${PORTS_MARKER}${JSON.stringify(ports)}\n`));
    return child;
  };
}

function guardWith(spawned, env = {}) {
  return new EgressGuard({ env, spawn: fakeProxy(spawned), workerDir: '/srv/worker' });
}

test('nothing can be launched or opened before the guard runs', () => {
  const guard = guardWith([]);
  assert.throws(() => guard.launchOptions({ args: [] }), /not running/);
  assert.throws(() => guard.contextOptions(false), /not running/);
});

test('the browser gets the public proxy, no loopback bypass and the guard flags', async () => {
  const spawned = [];
  const guard = guardWith(spawned);
  await Promise.all([guard.ensure(), guard.ensure()]);
  const options = guard.launchOptions({ headless: true, args: ['--no-sandbox'] });

  assert.strictEqual(spawned.length, 1);
  assert.strictEqual(spawned[0].command, path.join('/srv/worker', 'venv', 'bin', 'python'));
  assert.deepStrictEqual(options.proxy, { server: 'http://127.0.0.1:4001', bypass: '<-loopback>' });
  assert.ok(options.args.includes('--no-sandbox') && options.args.includes('--disable-quic'));
});

test('only an explicit internal request is given the internal listener', async () => {
  const guard = guardWith([]);
  await guard.ensure();
  for (const notInternal of [false, undefined, 'true', 1]) {
    assert.strictEqual(guard.contextOptions(notInternal).proxy.server, 'http://127.0.0.1:4001');
  }
  assert.strictEqual(guard.contextOptions(true).proxy.server, 'http://127.0.0.1:4002');
});

test('a guard that dies is restarted on the ports the browser already uses', async () => {
  const spawned = [];
  const guard = guardWith(spawned);
  await guard.ensure();
  spawned[0].child.emit('exit', 1);
  assert.throws(() => guard.proxy(false), /not running/);

  await guard.ensure();
  const args = spawned[1].args;
  assert.strictEqual(args[args.indexOf('--public-port') + 1], '4001');
  assert.strictEqual(args[args.indexOf('--internal-port') + 1], '4002');
});

test('a proxy that cannot start refuses', async () => {
  const guard = new EgressGuard({
    env: {},
    spawn: () => {
      const child = new EventEmitter();
      child.stdout = new EventEmitter();
      child.stderr = new EventEmitter();
      child.kill = () => {};
      setImmediate(() => child.emit('error', new Error('spawn ENOENT')));
      return child;
    },
  });
  await assert.rejects(guard.ensure(), /not running: spawn ENOENT/);
  assert.throws(() => guard.proxy(false), /not running/);
});

test('the health check fails when a listener does not answer, even for an external proxy', async () => {
  const env = { AUTOBOT_BROWSER_GUARD_PUBLIC_PORT: '5001', AUTOBOT_BROWSER_GUARD_INTERNAL_PORT: '5002' };
  const answering = [];
  await new EgressGuard({ env, connect: async (p) => answering.push(p) }).check();
  assert.deepStrictEqual(answering, [5001, 5002]);

  const down = new EgressGuard({ env, connect: async () => { throw new Error('not running: refused'); } });
  await assert.rejects(down.check(), /not running/);
});

test('an externally run proxy is used without starting one', async () => {
  const spawned = [];
  const guard = guardWith(spawned, {
    AUTOBOT_BROWSER_GUARD_PUBLIC_PORT: '5001',
    AUTOBOT_BROWSER_GUARD_INTERNAL_PORT: '5002',
  });
  assert.deepStrictEqual(await guard.ensure(), { public: 5001, internal: 5002 });
  assert.strictEqual(spawned.length, 0);
});

test('only http and https can be navigated to', () => {
  for (const url of ['file:///x', 'data:text/html,x', 'view-source:http://a.example/', 'chrome://gpu', 'x']) {
    assert.throws(() => assertWebUrl(url), /only http and https/);
  }
  assertWebUrl('https://a.example/');
});

test('a refusal is an error, not page content', async () => {
  const refusedPage = { goto: async () => ({ headers: () => ({ [GUARD_HEADER]: 'refused' }) }) };
  const tunnel = { goto: async () => { throw new Error('net::ERR_TUNNEL_CONNECTION_FAILED at https://a/?k=v'); } };
  const down = { goto: async () => { throw new Error('net::ERR_PROXY_CONNECTION_FAILED'); } };
  for (const page of [refusedPage, tunnel, down]) {
    await assert.rejects(guardedGoto(page, 'https://a.example/', {}), /egress guard did not allow/);
  }
});

test('an untrusted request never works in the internal context', () => {
  const views = new SessionViews();
  assert.strictEqual(views.navigate('s', 'internal'), true);
  assert.strictEqual(views.internalFor('s', undefined), false);
  assert.strictEqual(views.internalFor('s', 'operator'), true);
  assert.strictEqual(views.internalFor('other', 'operator'), false);
});

test('a public navigation moves the operator back to the public context', () => {
  const views = new SessionViews();
  for (const access of ['operator', undefined]) {
    views.navigate('s', 'internal');
    assert.strictEqual(views.navigate('s', access), false);
    assert.strictEqual(views.internalFor('s', 'operator'), false);
  }
});

test('the server opens no page, context or navigation around the guard', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'playwright-server.js'), 'utf8');
  const count = (pattern) => (source.match(pattern) || []).length;

  assert.strictEqual(count(/chromium\.launch\(/g), 1);
  assert.strictEqual(count(/chromium\.launch\(egressGuard\.launchOptions\(/g), 1);
  assert.strictEqual(count(/\.newContext\(/g), count(/\.newContext\(egressGuard\.contextOptions\(/g));
  assert.strictEqual(count(/b(rowser)?\.newPage\(/g), count(/\.newPage\(egressGuard\.contextOptions\(/g));
  assert.strictEqual(count(/page\.goto\(/g), 0, 'navigate with guardedGoto');
  assert.strictEqual(count(/\.request\.(get|post|fetch|newContext)\(/g), 0, 'direct requests skip the browser');
});

/** Every `logger.x(...)` call of *source*, with its whole argument list. */
function loggerCalls(source) {
  return [...source.matchAll(/logger\.(?:info|warn|error|debug)\(/g)].map((match) => {
    let depth = 1;
    let end = match.index + match[0].length;
    for (; depth > 0 && end < source.length; end += 1) {
      if (source[end] === '(') depth += 1;
      if (source[end] === ')') depth -= 1;
    }
    return source.slice(match.index, end);
  });
}

/** True when a logger call names typed text; its length may be logged. */
function printsTypedText(call) {
  const code = call.replace(/'[^']*'/g, "''").replace(/\b(?:text|value|message)\.length\b/g, '');
  return /(?<![.\w])(?:text|value|message)\b|params\.(?:text|value)\b|req\.body\.(?:text|value|message)\b/.test(code);
}

test('no log line carries text that is typed into a page (#24000)', () => {
  const source = fs.readFileSync(path.join(__dirname, '..', 'playwright-server.js'), 'utf8');
  const calls = loggerCalls(source);

  assert.ok(calls.length > 40, 'the logger calls were not found');
  assert.deepStrictEqual(calls.filter(printsTypedText), []);

  assert.ok(printsTypedText("logger.info('Type:', text.substring(0, 50))"));
  assert.ok(printsTypedText('logger.info(`Typing: ${message}`)'));
  assert.ok(printsTypedText('logger.error(action, params.value)'));
  assert.ok(!printsTypedText("logger.info('Type, characters:', text.length)"));
  assert.ok(!printsTypedText("logger.error('the text failed:', e.message)"));
});

for (const [status, internal] of [[200, true], [502, true], [403, false]]) {
  test(`internal listener answers ${status}: configured address is internal = ${internal}`, async () => {
    const asked = [];
    const proxy = require('node:http').createServer();
    proxy.on('connect', (request, socket) => {
      asked.push(request.url);
      assert.ok(Number(request.headers['x-autobot-egress-answer-within']) > 0);
      socket.end(`HTTP/1.1 ${status} x\r\n\r\n`);
    });
    await new Promise((resolve) => proxy.listen(0, '127.0.0.1', resolve));
    const { port } = proxy.address();
    const guard = guardWith([], {
      AUTOBOT_BROWSER_GUARD_PUBLIC_PORT: String(port),
      AUTOBOT_BROWSER_GUARD_INTERNAL_PORT: String(port),
    });

    assert.strictEqual(await guard.needsInternal('https://ui.example/app'), internal);
    assert.deepStrictEqual(asked, ['ui.example:443']);
    proxy.close();
  });
}

test('a view goes with its evicted context, not with a replacement made while it closes', async () => {
  const views = new SessionViews();
  views.navigate('s', 'internal');
  const close = views.forgetting(async () => {
    views.navigate('s', 'internal');
  });

  await close({}, 's');

  assert.strictEqual(views.internalFor('s', 'operator'), true);
});

test('a view is recorded once its page exists, and by the order the navigations were asked', async () => {
  const views = new SessionViews();
  await views.navigateWith('s', 'internal', async () => ({}));
  await assert.rejects(views.navigateWith('s', undefined, async () => { throw new Error('no page'); }));
  assert.strictEqual(views.internalFor('s', 'operator'), true);

  let finish;
  const slow = views.navigateWith('s', 'internal', () => new Promise((resolve) => { finish = resolve; }));
  await views.navigateWith('s', undefined, async () => ({}));
  finish({});
  await slow;

  assert.strictEqual(views.internalFor('s', 'operator'), false);
});
