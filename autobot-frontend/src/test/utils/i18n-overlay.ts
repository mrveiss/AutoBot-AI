// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #22746: a non-English locale file stores only what differs from English and
// renders the rest through `fallbackLocale: 'en'`. A test that asserts the text
// a locale RENDERS must read the same effective catalogue: the locale's own
// value laid over English, never the bare locale file (a pruned key is absent).

const isPlain = (v: unknown): v is Record<string, unknown> =>
  typeof v === 'object' && v !== null && !Array.isArray(v)

/**
 * Deep-merge `own` over `base`; a key `own` omits keeps the `base` value. Only
 * two plain objects merge: an array (or any other non-plain value) in `own`
 * wins whole, as it does in vue-i18n's fallback (#22804).
 */
export const overlay = (base: unknown, own: unknown): unknown => {
  if (own === undefined || own === null) return base
  if (!isPlain(base) || !isPlain(own)) return own
  return Object.fromEntries(
    [...new Set([...Object.keys(base), ...Object.keys(own)])].map((k) => [k, overlay(base[k], own[k])]),
  )
}

/** The catalogue `locale` renders: its own text over English. */
export const effectiveCatalogue = <T>(en: T, locale: unknown): T => overlay(en, locale) as T
