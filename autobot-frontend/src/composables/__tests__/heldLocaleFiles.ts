// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Stand-in for @/i18n/localeFiles (#24230): a test holds a language's load and finishes
 * it by hand, or makes it fail. State sits on globalThis so it outlives vi.resetModules().
 */
type Bundle = { default: Record<string, unknown> }
interface Pending {
  code: string
  resolve: (bundle: Bundle) => void
  reject: (error: Error) => void
}
interface LocaleLoads {
  held: Set<string>
  broken: Set<string>
  pending: Pending[]
}

const scope = globalThis as unknown as { localeLoads?: LocaleLoads }
export const loads: LocaleLoads = (scope.localeLoads ??= { held: new Set(), broken: new Set(), pending: [] })

const bundle = (code: string): Bundle => ({ default: { _meta: { dir: code === 'ar' ? 'rtl' : 'ltr' } } })
const failure = (code: string) => new Error(`no file for ${code}`)

export function importLocaleFile(code: string): Promise<Bundle> {
  if (loads.broken.has(code)) return Promise.reject(failure(code))
  if (!loads.held.has(code)) return Promise.resolve(bundle(code))
  return new Promise((resolve, reject) => loads.pending.push({ code, resolve, reject }))
}

function take(code: string): Pending[] {
  const taken = loads.pending.filter((load) => load.code === code)
  if (!taken.length) throw new Error(`no load of ${code} is pending`)
  loads.pending = loads.pending.filter((load) => load.code !== code)
  return taken
}

export const finishLoad = (code: string) => take(code).forEach((load) => load.resolve(bundle(code)))
export const failLoad = (code: string) => take(code).forEach((load) => load.reject(failure(code)))

export function resetLoads(): void {
  loads.held.clear()
  loads.broken.clear()
  loads.pending = []
}
