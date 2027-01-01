// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24495: the chat picker passes a saved host's two VNC ports through, so viewer and controls reach one desktop. */
import { describe, it, expect, vi } from 'vitest'

vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }))
vi.mock('@/composables/api/useFetchEndpoint', async () => {
  const { ref } = await import('vue')
  return {
    useFetchEndpoint: (opts: { pickData: (raw: unknown) => unknown; onSuccess: (data: unknown) => void }) => ({
      loading: ref(false),
      load: async () => {
        const saved = { name: 'n', host: 'box.example.test', capabilities: ['vnc'] }
        const hosts = [
          { ...saved, id: 'custom', vnc_port: 5911, novnc_port: 6190 },
          { ...saved, id: 'older', vnc_port: 5911, novnc_port: null },
        ]
        opts.onSuccess(opts.pickData({ hosts }))
      }
    })
  }
})

import { useHostSelector } from '../useHostSelector'
import { buildVncBaseUrl, VNC_CLIENT_SCHEME } from '@/config/vnc-client'
import { getConfig } from '@/config/ssot-config'

describe('a saved host in the chat picker', () => {
  it("opens the viewer at the host's own web port, or the default when it has none", async () => {
    const picker = useHostSelector({ requiredCapability: 'vnc' })
    await picker.loadHosts()
    const [custom, older] = picker.hosts.value

    expect([custom.vnc_port, custom.novnc_port]).toEqual([5911, 6190])
    expect(buildVncBaseUrl(custom)).toBe(`${VNC_CLIENT_SCHEME}://box.example.test:6190`)
    expect(buildVncBaseUrl(older)).toBe(`${VNC_CLIENT_SCHEME}://box.example.test:${getConfig().vnc.desktop.port}`)
  })
})
