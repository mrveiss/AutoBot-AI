// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, expect, it } from 'vitest'
import { reactive } from 'vue'
import { importTreeTotal, readImportTree } from '../importTreeTotal'

describe('importTreeTotal (#24473)', () => {
  it('keeps the file count of a body beside its list, also through a reactive proxy', () => {
    const body = {
      status: 'success',
      import_tree: [{ name: 'm', path: 'm.py' }],
      summary: { total_files: 10800 },
    }
    const listed = readImportTree(body)!
    expect(importTreeTotal(reactive(listed))).toBe(10800)
  })

  it('keeps the count when the body it reads is itself reactive (#24541)', () => {
    // A background scan hands over a reactive body: the total was stored under the proxy and never found.
    const body = reactive({
      status: 'success',
      import_tree: [{ name: 'm', path: 'm.py' }],
      summary: { total_files: 10800 },
    })
    expect(importTreeTotal(readImportTree(body)!)).toBe(10800)
  })

  it('counts the list itself when the body names no total, and reads nothing from a refusal', () => {
    expect(importTreeTotal(readImportTree({ status: 'success', import_tree: [] })!)).toBe(0)
    expect(readImportTree({ status: 'error' })).toBeUndefined()
  })
})
