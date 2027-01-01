// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The one way the AutoBot MCP server runs a shell command.
 *
 * Kept apart from the server so its limits can be tested without starting it.
 */

import { execSync } from 'child_process';
import path from 'path';

/**
 * Run `command` with its working directory held inside `root`.
 *
 * A caller-supplied cwd is used only when it is `root` or below it; any other
 * path is silently clamped to `root`. `exec` is replaced by tests.
 */
export function runInRoot(root, command, options = {}, exec = execSync) {
  if (typeof command !== 'string' || command.length === 0) {
    throw new Error('Command must be a non-empty string');
  }
  try {
    const requested = options.cwd ? path.resolve(String(options.cwd)) : root;
    const rootPrefix = root.endsWith(path.sep) ? root : root + path.sep;
    const safeCwd = (requested === root || requested.startsWith(rootPrefix))
      ? requested
      : root;
    // codeql[js/shell-command-injection-from-environment] — callers pass hardcoded strings; local dev server only
    const result = exec(command, {
      encoding: 'utf8',
      maxBuffer: 1024 * 1024,
      ...options,
      cwd: safeCwd,
    });
    return result.toString().trim();
  } catch (error) {
    throw new Error(`Command failed: ${command}\n${error.message}`);
  }
}
