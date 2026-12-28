// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** #24116: an unhealthy node has the pill of an error, and not the idle one of a node that is offline. */

import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { NodeMetricsDetailed } from '@/composables/useFleetMetrics'
import NodeMetricsGrid from './NodeMetricsGrid.vue'

vi.mock('@/composables/useTimezone', () => ({ formatFleetDateTime: () => 'now' }))

const node = (status: string): NodeMetricsDetailed => ({
  node_id: 'n1',
  hostname: 'node-1',
  ip_address: '',
  status,
  cpu_percent: 1,
  memory_percent: 2,
  disk_percent: 3,
  last_heartbeat: null,
  services_running: 1,
  services_failed: 0,
})

describe('the status pill of a node', () => {
  it.each([
    ['online', 'ok'],
    ['degraded', 'warn'],
    ['unhealthy', 'bad'],
    ['Unhealthy', 'bad'],
    ['offline', 'idle'],
  ])('of status %s is the %s one', (status, tone) => {
    const wrapper = mount(NodeMetricsGrid, {
      props: { nodes: [node(status)] },
      global: { mocks: { $t: (key: string) => key } },
    })
    const pill = wrapper.findAll('span').find((span) => span.text() === status)
    expect(pill?.classes()).toEqual(expect.arrayContaining([`bg-autobot-pill-${tone}-bg`, `text-autobot-pill-${tone}-fg`]))
  })
})
