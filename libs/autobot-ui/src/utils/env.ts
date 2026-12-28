// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * @autobot/ui — the one numeric `VITE_*` reader (#20135, #19614).
 *
 * Both apps declared their own: the SLM's rejected 0 and negatives, the main
 * app's accepted them, including for ports. The kit cannot rely on each app's
 * `import.meta.env` (Vite replaces it per build), so the env object is an
 * argument: call `getEnvPositiveInt(import.meta.env, 'VITE_X', 30_000)`.
 */

/** The shape of `import.meta.env` the reader needs. */
export type EnvSource = Record<string, unknown>

/** Whole-value decimal digits: rejects unit suffixes ('30s'), exponents ('1e3') and decimals ('12.5'). */
const DIGITS_ONLY = /^\d+$/

/**
 * Read a numeric `VITE_*` variable as a positive integer.
 *
 * Every caller is a timeout, a count, a limit or a port, where 0 or a negative
 * value is a misconfiguration, not a request, so unset, empty, non-numeric,
 * zero and negative values all fall back to `defaultValue`. The whole trimmed
 * value must be decimal digits: a numeric prefix such as `10seconds` or `30s`
 * is a misconfiguration too and falls back, rather than reading as 10 or 30
 * (#23467). A number-typed value and surrounding whitespace are accepted.
 */
export function getEnvPositiveInt(env: EnvSource, key: string, defaultValue: number): number {
  const value = env[key]
  if (value === undefined || value === null || value === '') {
    return defaultValue
  }
  const text = String(value).trim()
  if (!DIGITS_ONLY.test(text)) {
    return defaultValue
  }
  const parsed = Number(text)
  return Number.isSafeInteger(parsed) && parsed > 0 ? parsed : defaultValue
}

/**
 * Read a root-relative path `VITE_*` variable with exactly one leading slash.
 *
 * Same rule as the backend's `_RootPath` (`autobot_shared/ssot_config.py`):
 * `"/" + str(v).lstrip("/")`, so `vnc.html`, `/vnc.html` and `//vnc.html` all
 * give `/vnc.html`. Unset, null or empty falls back to `defaultValue`. Like the
 * backend, whitespace is not trimmed, and a value of only slashes (`/`, `//`)
 * gives `/` rather than the default (#23447).
 */
export function getEnvRootPath(env: EnvSource, key: string, defaultValue: string): string {
  const value = env[key]
  if (value === undefined || value === null || value === '') {
    return defaultValue
  }
  return `/${String(value).replace(/^\/+/, '')}`
}
