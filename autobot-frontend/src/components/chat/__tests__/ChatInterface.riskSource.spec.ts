// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The command dialog's risk level is the backend's verdict (#15011): ChatInterface keeps no list of risky
// commands of its own.
import { describe, it, expect } from 'vitest'
import source from '../ChatInterface.vue?raw'

describe('ChatInterface command risk', () => {
  it('classifies no command itself', () => {
    expect(source).not.toMatch(/cmd\.includes\(/)
    expect(source).toContain('riskLevel: toolCall.riskLevel')
  })
})
