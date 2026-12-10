// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { describe, expect, it } from 'vitest'

import { qualifyNodeId } from './useImpactAnalysis'

describe('qualifyNodeId (#21010)', () => {
  it('namespaces a module path with the selected source', () => {
    expect(qualifyNodeId('src-a', 'pkg.a.target')).toBe('src-a:pkg.a.target')
  })

  it('leaves an id that already carries the source alone', () => {
    expect(qualifyNodeId('src-a', 'src-a:pkg.a.target')).toBe('src-a:pkg.a.target')
  })
})
