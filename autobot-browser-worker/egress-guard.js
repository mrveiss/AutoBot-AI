// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
'use strict';

/**
 * Puts the worker's browser behind the egress proxy (#16562).
 *
 * The address policy is not here: it is `autobot_shared/url_safety`, applied by the Python proxy
 * (`autobot_shared/browser/egress_proxy.py`) on every connection the browser opens. This module
 * starts and restarts that proxy, gives Chromium the flags that leave no way around it, and turns
 * its refusals into errors. No proxy, no page: nothing here falls back to a direct connection.
 */

const childProcess = require('child_process');
const http = require('http');
const net = require('net');
const path = require('path');

const PORTS_MARKER = 'AUTOBOT_EGRESS_PROXY_PORTS ';
const GUARD_HEADER = 'x-autobot-egress-guard';
// Chromium sends loopback addresses around a proxy unless this rule removes the implicit bypass.
const PROXY_BYPASS = '<-loopback>';
// Kept equal to BROWSER_GUARD_ARGS in autobot_shared/browser/egress_launch.py (a test compares them).
const BROWSER_GUARD_ARGS = [
  '--disable-quic',
  '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
  '--webrtc-ip-handling-policy=disable_non_proxied_udp',
  '--dns-prefetch-disable',
  '--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1',
];
const START_TIMEOUT_MS = 20000;
const CONNECT_TIMEOUT_MS = 2000;
const ASK_TIMEOUT_MS = 20000;
// Sent with the question: the proxy ends its lookup and connect attempts within it, so it answers before the above.
const ANSWER_WITHIN_HEADER = 'x-autobot-egress-answer-within';
const ANSWER_MARGIN_MS = 2000;

function port(value) {
  const parsed = parseInt(value || '', 10);
  return parsed > 0 && parsed < 65536 ? parsed : 0;
}

class EgressGuard {
  constructor(opts = {}) {
    this._env = opts.env || process.env;
    this._spawn = opts.spawn || childProcess.spawn;
    this._workerDir = opts.workerDir || __dirname;
    this._timeoutMs = opts.startTimeoutMs || START_TIMEOUT_MS;
    this._connect = opts.connect || ((p) => this._probe(p));
    this._log = opts.log || (() => {});
    this._child = null;
    this._ports = null;
    this._lastPorts = { public: 0, internal: 0 };
    this._starting = null;
  }

  /** Resolve only if both listeners answer, starting the proxy first; what `/health` reports. */
  async check() {
    const ports = await this.ensure();
    await Promise.all([ports.public, ports.internal].map((p) => this._connect(p)));
  }

  _probe(portNumber) {
    return new Promise((resolve, reject) => {
      const socket = net.connect({ host: '127.0.0.1', port: portNumber });
      const done = (error) => {
        socket.destroy();
        if (error) reject(new Error(`Browser egress guard is not running: ${error.message}`));
        else resolve();
      };
      socket.setTimeout(CONNECT_TIMEOUT_MS, () => done(new Error('no answer in time')));
      socket.once('connect', () => done());
      socket.once('error', done);
    });
  }

  /**
   * Whether *url* belongs on the internal listener: that listener is asked, so the address rules and
   * the name lookup stay in the proxy. For the operator's configured address only.
   */
  async needsInternal(url) {
    const { internal } = await this.ensure();
    const { hostname, port: named, protocol } = new URL(url);
    const authority = `${hostname}:${named || (protocol === 'https:' ? 443 : 80)}`;
    return new Promise((resolve, reject) => {
      const headers = { [ANSWER_WITHIN_HEADER]: String((ASK_TIMEOUT_MS - ANSWER_MARGIN_MS) / 1000) };
      const request = http.request({ host: '127.0.0.1', port: internal, method: 'CONNECT', path: authority, headers });
      request.setTimeout(ASK_TIMEOUT_MS, () => request.destroy(new Error('Browser egress guard: no answer')));
      request.once('connect', (response, socket) => {
        socket.destroy();
        resolve(response.statusCode !== 403);
      });
      request.once('error', reject);
      request.end();
    });
  }

  /** Ports of a proxy run by something else (a compose sidecar), or null. */
  _externalPorts() {
    const publicPort = port(this._env.AUTOBOT_BROWSER_GUARD_PUBLIC_PORT);
    const internalPort = port(this._env.AUTOBOT_BROWSER_GUARD_INTERNAL_PORT);
    return publicPort && internalPort ? { public: publicPort, internal: internalPort } : null;
  }

  /** Resolve with the proxy's ports, starting it if it is not running. Rejects if it cannot run. */
  async ensure() {
    const external = this._externalPorts();
    if (external) this._ports = external;
    if (this._ports) return this._ports;
    if (!this._starting) {
      this._starting = this._start().finally(() => { this._starting = null; });
    }
    return this._starting;
  }

  _spawnProxy() {
    const python = this._env.AUTOBOT_BROWSER_GUARD_PYTHON || path.join(this._workerDir, 'venv', 'bin', 'python');
    const shared = path.resolve(this._workerDir, '..'); // holds autobot_shared/, in the repo and deployed
    // A restart asks for the same ports: the running browser already points at them.
    const args = [
      '-m', 'autobot_shared.browser.egress_proxy', '--exit-with-stdin',
      '--public-port', String(this._lastPorts.public),
      '--internal-port', String(this._lastPorts.internal),
    ];
    const env = { ...this._env, PYTHONPATH: shared };
    return this._spawn(python, args, { cwd: shared, env, stdio: ['pipe', 'pipe', 'pipe'] });
  }

  _start() {
    return new Promise((resolve, reject) => {
      const child = this._spawnProxy();
      this._child = child;
      let buffered = '';
      const fail = (reason) => {
        clearTimeout(timer);
        this._forget(child);
        child.kill();
        reject(new Error(`Browser egress guard is not running: ${reason}`));
      };
      const timer = setTimeout(() => fail('no answer in time'), this._timeoutMs);
      child.on('error', (e) => fail(e.message));
      child.on('exit', (code) => fail(`proxy exited with status ${code}`));
      child.stderr.on('data', (data) => this._log(String(data).trimEnd()));
      child.stdout.on('data', (data) => {
        buffered += String(data);
        const lines = buffered.split('\n');
        buffered = lines.pop();
        for (const line of lines) {
          if (!line.startsWith(PORTS_MARKER)) {
            this._log(line);
            continue;
          }
          clearTimeout(timer);
          this._ports = JSON.parse(line.slice(PORTS_MARKER.length));
          this._lastPorts = this._ports;
          resolve(this._ports);
        }
      });
    });
  }

  _forget(child) {
    if (this._child !== child) return;
    this._child = null;
    this._ports = null;
  }

  stop() {
    const child = this._child;
    if (!child) return;
    this._forget(child);
    child.kill();
  }

  /** The `proxy` option for a context: the public listener unless the backend asked for the internal one. */
  proxy(internal = false) {
    if (!this._ports) throw new Error('Browser egress guard is not running');
    const chosen = internal === true ? this._ports.internal : this._ports.public;
    return { server: `http://127.0.0.1:${chosen}`, bypass: PROXY_BYPASS };
  }

  /** Launch options with the guard flags and the public proxy as the browser-wide default. */
  launchOptions(options) {
    return { ...options, args: [...(options.args || []), ...BROWSER_GUARD_ARGS], proxy: this.proxy(false) };
  }

  contextOptions(internal = false) {
    return { proxy: this.proxy(internal) };
  }
}

/** Only web addresses are navigable: file:, data:, view-source: and chrome: never pass through a proxy. */
function assertWebUrl(url) {
  let protocol = null;
  try {
    ({ protocol } = new URL(url));
  } catch (_e) {
    protocol = null;
  }
  if (protocol !== 'http:' && protocol !== 'https:') {
    throw new Error('Refused: only http and https addresses can be opened');
  }
}

/** A plain-HTTP refusal arrives as a page the proxy wrote; make it an error instead of page content. */
function assertNotRefused(response) {
  if (response && response.headers()[GUARD_HEADER]) {
    throw new Error('Refused or unreachable: the browser egress guard did not allow this address');
  }
}

/** Navigate, refusing a non-web URL and any hop the guard stopped. */
async function guardedGoto(page, url, options) {
  assertWebUrl(url);
  let response;
  try {
    response = await page.goto(url, options);
  } catch (e) {
    if (/ERR_(TUNNEL|PROXY)_CONNECTION_FAILED/.test(e.message)) {
      throw new Error('Refused or unreachable: the browser egress guard did not allow this address');
    }
    throw e;
  }
  assertNotRefused(response);
  return response;
}

module.exports = {
  BROWSER_GUARD_ARGS,
  EgressGuard,
  GUARD_HEADER,
  PORTS_MARKER,
  PROXY_BYPASS,
  assertNotRefused,
  assertWebUrl,
  guardedGoto,
};
