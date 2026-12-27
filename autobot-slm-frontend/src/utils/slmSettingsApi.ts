// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * SLM settings/setup endpoints, expressed once against the canonical
 * `slmApiClient` (#13140, ADR-008 rule 3: "endpoint paths and payload types for
 * a backend live with that backend's client, not inline in the component that
 * happens to call them first").
 *
 * Before this module, five view/composable files each hand-rolled the same
 * settings transport on top of `authStore.getApiUrl()` + `getAuthHeaders()`:
 *
 *   * the base URL came from `stores/auth.ts:getApiUrl()`, which hard-returns
 *     `''` under `import.meta.env.DEV` and therefore ignores `VITE_API_URL`,
 *     while every other SLM call site resolves `getSlmApiBase()`
 *     (`VITE_API_URL + '/api'`). The two agree only while the SLM `dev` script
 *     leaves `VITE_API_URL` unset — a co-located (`/slm`) dev server silently
 *     addressed the wrong origin.
 *   * the bearer token came from the reactive `authStore.token` ref alone, with
 *     no `sessionStorage`/`localStorage` fallback, and `getAuthHeaders()`
 *     returns `{}` when that ref is null — so the request went out
 *     unauthenticated instead of failing.
 *   * a 401 was swallowed (`if (response.ok)` with no else), leaving the panel
 *     rendered with its hard-coded defaults; a subsequent "Save" then wrote
 *     those defaults over the real stored settings.
 *   * no timeout, so a hung SLM backend left the panel spinning forever.
 *
 * Routing through `slmApiClient` fixes all four in one place. `rawRequest` is
 * used wherever the caller's contract is status-code shaped (the PUT-then-POST
 * settings upsert, the "return null when absent" reads) — it is the seam that
 * applies base URL + token + timeout + the 401 session handler while still
 * handing back the `Response`, so those callers keep their existing semantics.
 */

import { slmApiClient, type RequestOptions } from '@/utils/ApiClient'
import type { components } from '@/types/generated/api'

/** `GET /api/settings/{key}` body. */
export type Setting = components['schemas']['SettingResponse']
/** `GET /api/settings` item: a setting with its version (#22424). */
export type ListedSetting = components['schemas']['ListedSetting']
/** Body of `PUT`/`POST /api/settings/{key}`. */
export type SettingUpdate = components['schemas']['SettingUpdate']
/** `GET`/`PUT /api/settings/time/config`. */
export type TimeConfig = components['schemas']['TimeConfig']
/** `POST /api/settings/time/sync` response. */
export type TimeSyncResult = components['schemas']['TimeSyncResult']
/** `GET /api/setup/status` response. */
export type WizardStatus = components['schemas']['WizardStatus']

/** Endpoints, relative to `getSlmApiBase()` (i.e. `/api` or `/slm/api`). */
const SETTINGS = '/settings'
const TIME_CONFIG = '/settings/time/config'
const TIME_SYNC = '/settings/time/sync'
const SETUP_STATUS = '/setup/status'
const SETUP_RESET = '/setup/reset'

function settingPath(key: string): string {
  return `${SETTINGS}/${encodeURIComponent(key)}`
}

/**
 * #18493: the ETag of each setting this session read or wrote. A write sends it as `If-Match`, so a
 * write made against a value someone else has since changed is refused (409) instead of overwriting it.
 * A key read through neither `getSetting` nor `listSettings` has no entry and is written unconditionally.
 */
const knownVersions = new Map<string, string>()

/**
 * #22424: the keys a read found missing. A write creates them, and only creates: when someone else has
 * created the setting meanwhile, the write is refused (409) like any other stale one.
 */
const knownMissing = new Set<string>()

/** The write was refused because the setting changed since it was read (HTTP 409, #18493). */
export class StaleSettingError extends Error {
  constructor(readonly key: string) {
    super(`Setting ${key} was changed by someone else`)
    this.name = 'StaleSettingError'
  }
}

function rememberVersion(key: string, res: Response): void {
  knownMissing.delete(key)
  const etag = res.headers.get('ETag')
  if (etag) knownVersions.set(key, etag)
  else knownVersions.delete(key)
}

/**
 * List every stored setting. Throws on a non-OK response (the client's
 * `HTTP <status>: <detail>` error) rather than silently yielding defaults.
 * Each version is remembered, so a later write from a list-fed panel is refused when stale (#22424);
 * a setting that is no longer listed was deleted, so its version is forgotten.
 */
export async function listSettings(options: RequestOptions = {}): Promise<ListedSetting[]> {
  const listed = await slmApiClient.get<ListedSetting[]>(SETTINGS, options)
  knownVersions.clear()
  knownMissing.clear()
  for (const { key, version } of listed) {
    if (version) knownVersions.set(key, `"${version}"`)
  }
  return listed
}

/**
 * Copy the stored values a panel shows into its form, each as the type the form's default has.
 * A form field with no stored setting is remembered as missing (#22424).
 */
export function fillFromSettings(form: object, stored: Setting[]): void {
  const fields = form as Record<string, string | number | boolean>
  const names = new Set(Object.keys(fields))
  const storedKeys = new Set(stored.map((s) => s.key))
  for (const name of names) if (!storedKeys.has(name)) knownMissing.add(name)
  for (const { key, value } of stored) {
    if (value === null || value === undefined || !names.has(key)) continue
    const current = fields[key]
    if (typeof current === 'boolean') fields[key] = value === 'true'
    else if (typeof current === 'number') fields[key] = parseInt(value, 10)
    else fields[key] = value
  }
}

/**
 * Read one setting, or `null` when the key does not exist (404).
 * Keeps the "absent key is not an error" contract of the JSON-settings panels;
 * any other non-OK response throws, so a failed read stays distinguishable from
 * an absent setting and a panel never saves defaults over a value it could not read.
 */
export async function getSetting(key: string): Promise<Setting | null> {
  const res = await slmApiClient.rawRequest(settingPath(key))
  if (res.status === 404) {
    knownVersions.delete(key)
    knownMissing.add(key)
    return null
  }
  if (!res.ok) throw new Error(`HTTP ${res.status}`)
  rememberVersion(key, res)
  return (await res.json()) as Setting
}

/**
 * Upsert a setting: `PUT`, falling back to `POST` when the key does not exist
 * yet, or `POST` alone when a read already found it missing (the SLM settings
 * API has no single upsert route). Returns whether the write succeeded.
 * Throws `StaleSettingError` when the setting changed or was deleted since it was read (#18493, #22424).
 */
export async function upsertSetting(key: string, update: SettingUpdate): Promise<boolean> {
  const endpoint = settingPath(key)
  const create = () => slmApiClient.rawRequest(endpoint, { method: 'POST', body: update })
  const known = knownVersions.get(key)
  let res = knownMissing.has(key)
    ? await create()
    : await slmApiClient.rawRequest(endpoint, {
        method: 'PUT',
        body: update,
        headers: known ? { 'If-Match': known } : undefined,
      })
  if (res.status === 404) res = await create()
  if (res.status === 409) throw new StaleSettingError(key)
  if (res.ok) rememberVersion(key, res)
  return res.ok
}

/** Read the fleet time configuration, or `null` when it is unavailable. */
export async function getTimeConfig(): Promise<TimeConfig | null> {
  const res = await slmApiClient.rawRequest(TIME_CONFIG)
  if (!res.ok) return null
  return (await res.json()) as TimeConfig
}

/** Write the fleet time configuration. Throws on a non-OK response. */
export function putTimeConfig(config: TimeConfig): Promise<TimeConfig> {
  return slmApiClient.put<TimeConfig>(TIME_CONFIG, config)
}

/**
 * Trigger the Ansible time_sync role across fleet nodes.
 * `nodeIds === null` means "every node" (the backend's `TimeSyncRequest`).
 */
export function syncTimeToNodes(nodeIds: string[] | null = null): Promise<TimeSyncResult> {
  return slmApiClient.post<TimeSyncResult>(TIME_SYNC, { node_ids: nodeIds })
}

/** Read setup-wizard progress, or `null` when it is unavailable (non-critical). */
export async function getWizardStatus(): Promise<WizardStatus | null> {
  const res = await slmApiClient.rawRequest(SETUP_STATUS)
  if (!res.ok) return null
  return (await res.json()) as WizardStatus
}

/** Reset the setup wizard. Returns whether the reset succeeded. */
export async function resetWizard(): Promise<boolean> {
  const res = await slmApiClient.rawRequest(SETUP_RESET, { method: 'POST' })
  return res.ok
}
