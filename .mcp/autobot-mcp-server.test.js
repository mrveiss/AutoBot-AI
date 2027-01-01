// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Tests for AutoBot MCP Server — executeCommand PROJECT_ROOT enforcement
 *
 * Verifies that executeCommand pins cwd to PROJECT_ROOT (or an allowed
 * subdirectory) regardless of what the caller passes (issue #3216).
 *
 * Uses Node's built-in test runner (node:test), available since Node 18.
 * Run with: node --test autobot-mcp-server.test.js
 *
 * Strategy: call the server's own runInRoot with a fake execSync, so the real
 * logic (path resolution, spread order, guard checks) runs without spawning
 * shell processes. The last test pins the server's method to that function.
 */

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { runInRoot } from './execute-command.js';

const PROJECT_ROOT = '/home/user/project';

/** The server method's shape: async, with the root fixed. */
function makeExecuteCommand(fakeExecSync) {
  return async (command, options = {}) => runInRoot(PROJECT_ROOT, command, options, fakeExecSync);
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

test('executeCommand uses PROJECT_ROOT when no cwd supplied', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);

  await executeCommand('git status --porcelain');

  assert.equal(calls.length, 1);
  assert.equal(calls[0].opts.cwd, PROJECT_ROOT);
});

test('executeCommand allows subdirectory of PROJECT_ROOT', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);
  const frontendDir = path.join(PROJECT_ROOT, 'autobot-vue');

  await executeCommand('npm run build-only', { cwd: frontendDir });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].opts.cwd, frontendDir,
    'subdirectory inside PROJECT_ROOT must not be clamped');
});

test('executeCommand clamps outside path to PROJECT_ROOT', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);

  await executeCommand('ls', { cwd: '/tmp/attacker-controlled' });

  assert.equal(calls.length, 1);
  assert.equal(calls[0].opts.cwd, PROJECT_ROOT,
    'cwd outside PROJECT_ROOT must be clamped to PROJECT_ROOT');
});

test('executeCommand clamps path traversal attempt', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);

  await executeCommand('cat /etc/passwd', { cwd: PROJECT_ROOT + '/../../../etc' });

  assert.equal(calls[0].opts.cwd, PROJECT_ROOT,
    'path traversal outside PROJECT_ROOT must be clamped');
});

test('executeCommand preserves other caller options', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);

  await executeCommand('docker ps', { timeout: 5000 });

  assert.equal(calls[0].opts.timeout, 5000);
  assert.equal(calls[0].opts.cwd, PROJECT_ROOT);
});

test('executeCommand rejects empty command', async () => {
  const fakeExec = () => 'ok';
  const executeCommand = makeExecuteCommand(fakeExec);

  await assert.rejects(
    () => executeCommand(''),
    { message: 'Command must be a non-empty string' }
  );
});

test('executeCommand rejects non-string command', async () => {
  const fakeExec = () => 'ok';
  const executeCommand = makeExecuteCommand(fakeExec);

  await assert.rejects(
    () => executeCommand(42),
    { message: 'Command must be a non-empty string' }
  );
});

test('executeCommand always sets encoding utf8', async () => {
  const calls = [];
  const fakeExec = (cmd, opts) => { calls.push({ cmd, opts }); return 'ok'; };
  const executeCommand = makeExecuteCommand(fakeExec);

  await executeCommand('git log --oneline -5');

  assert.equal(calls[0].opts.encoding, 'utf8');
});

test('the server runs every command through runInRoot', async () => {
  const server = await readFile(new URL('./autobot-mcp-server.js', import.meta.url), 'utf8');

  assert.match(server, /return runInRoot\(PROJECT_ROOT, command, options\);/);
  assert.doesNotMatch(server, /child_process/);
});
