// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Test helper (#17564, #22007): token values of either app under a density scope, set on <html> or on a region.
import { regionResolver, tokenResolver, type App } from './tokenResolve'

export type Density = 'comfortable' | 'compact' | 'spacious'

const scope = (density: Density) => ({ 'data-layout-density': density })

/** The resolved value of `name` when the page is in the given density. */
export function resolveToken(name: string, density: Density, app: App = 'main'): string {
  return tokenResolver(app, scope(density))(name)
}

/** The resolved value of `name` inside a region with its own density, on a comfortable page. */
export function resolveInRegion(name: string, density: Density, app: App = 'main'): string {
  return regionResolver(app, scope('comfortable'), scope(density))(name)
}

/** Pixels of a length: `44px`, `1.25rem`, or `calc(<length> * <number>)`, which is all the density file uses. */
export function px(value: string): number {
  const product = value.match(/^calc\((.+?)\s*\*\s*([\d.]+)\)$/)
  if (product) return px(product[1]) * Number(product[2])
  const length = value.match(/^([\d.]+)(px|rem)$/)
  if (!length) throw new Error(`not a length: ${value}`)
  return Number(length[1]) * (length[2] === 'rem' ? 16 : 1)
}
