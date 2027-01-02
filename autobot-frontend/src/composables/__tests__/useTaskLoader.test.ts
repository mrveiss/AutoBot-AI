// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24631: a new run keeps the last result; a failed one leaves it and says so. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { ref } from 'vue'

const task = vi.hoisted(() => ({ run: null as null | (() => boolean), api: null as unknown }))

vi.mock('@/composables/useBackgroundTask', () => ({
  useBackgroundTask: () => {
    const api = {
      running: ref(false),
      progress: ref(0),
      currentStep: ref(null),
      error: ref<string | null>(null),
      wasInterrupted: ref(false),
      result: ref<Record<string, unknown> | null>(null),
      start: async () => {
        api.error.value = null
        api.result.value = null
        return task.run!()
      },
      reset: vi.fn(),
    }
    task.api = api
    return api
  },
}))

import { useTaskLoader } from '../useTaskLoader'

type Api = { error: { value: string | null }; result: { value: unknown } }
const answer = (result: Record<string, unknown>) => () => {
  ;(task.api as Api).result.value = result
  return true
}

describe('useTaskLoader keeps the last result (#24631)', () => {
  const make = () => useTaskLoader<number>('/x', (r) => r.n as number | undefined)
  beforeEach(() => { task.run = answer({ n: 1 }) })

  it('holds the earlier result while the new run is going, then takes the new one', async () => {
    const loader = make()
    await loader.load()
    let during: number | null = null
    task.run = () => {
      during = loader.data.value
      return answer({ n: 2 })()
    }
    await loader.load()
    expect(during).toBe(1)
    expect(loader.data.value).toBe(2)
  })

  it('a failed run leaves the result and reports the failure', async () => {
    const loader = make()
    await loader.load()
    task.run = () => {
      ;(task.api as Api).error.value = 'scan failed'
      return false
    }
    expect(await loader.load()).toBeNull()
    expect(loader.data.value).toBe(1)
    expect(loader.error.value).toBe('scan failed')
  })

  it('a completed run that answers with an error is a failure', async () => {
    const loader = make()
    await loader.load()
    task.run = answer({ status: 'error', message: 'no checkout' })
    await loader.load()
    expect(loader.data.value).toBe(1)
    expect(loader.error.value).toBe('no checkout')
  })
})
