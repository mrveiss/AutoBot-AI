// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// Test helper (#17564): the value of a token for the main app under a density scope.
import { tokenResolver } from './tokenResolve'

export type Density = 'comfortable' | 'compact' | 'spacious'

/** The resolved value of `name` for an element under the given density scope. */
export function resolveToken(name: string, density: Density): string {
  // comfortable is the base: the app sets no attribute for it
  return tokenResolver('main', density === 'comfortable' ? {} : { 'data-layout-density': density })(name)
}
