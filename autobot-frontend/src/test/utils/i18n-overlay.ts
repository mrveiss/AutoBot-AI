// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// #22746: a non-English locale file stores only what differs from English and
// renders the rest through `fallbackLocale: 'en'`. A test that asserts the text
// a locale RENDERS must read the same effective catalogue: the locale's own
// value laid over English, never the bare locale file (a pruned key is absent).

/** Deep-merge `own` over `base`; a key `own` omits keeps the `base` value. */
export const overlay = (base: unknown, own: unknown): unknown =>
  base && own && typeof base === 'object' && typeof own === 'object'
    ? Object.fromEntries(
        [...new Set([...Object.keys(base), ...Object.keys(own)])].map((k) => [
          k,
          overlay((base as Record<string, unknown>)[k], (own as Record<string, unknown>)[k]),
        ]),
      )
    : own ?? base

/** The catalogue `locale` renders: its own text over English. */
export const effectiveCatalogue = <T>(en: T, locale: unknown): T => overlay(en, locale) as T
