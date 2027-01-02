// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** A live score that differs from the loaded one reads the page's figures again, once per change. */
import { describe, expect, it, vi } from 'vitest'
import { useLiveScoreReload } from '../useLiveScoreReload'

const setup = () => {
  const reload = vi.fn(async () => undefined)
  return { reload, ...useLiveScoreReload(reload) }
}

describe('useLiveScoreReload', () => {
  it('reads again once for a changed score, however often it arrives', () => {
    const { reload, noteLoaded, checkLive } = setup()
    noteLoaded({ overall: 70, grade: 'C' })
    checkLive({ overall: 82, grade: 'B' })
    checkLive({ overall: 82, grade: 'B' })
    expect(reload).toHaveBeenCalledTimes(1)
    checkLive({ overall: 82, grade: 'A' })
    expect(reload).toHaveBeenCalledTimes(2)
  })

  it('reads nothing when the live score is the loaded one, or nothing is loaded yet', () => {
    const { reload, noteLoaded, checkLive } = setup()
    checkLive({ overall: 82, grade: 'B' })
    noteLoaded({ overall: 82, grade: 'B' })
    checkLive({ overall: 82, grade: 'B' })
    expect(reload).not.toHaveBeenCalled()
  })
})
