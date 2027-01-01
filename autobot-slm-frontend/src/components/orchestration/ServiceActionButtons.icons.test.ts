// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the service buttons draw with the kit's Icon, and an action in progress spins.

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { BaseSpinner, ICONS } from '@autobot/ui'
import ServiceActionButtons from './ServiceActionButtons.vue'

const buttons = (status: 'running' | 'stopped', action: string | null = null) =>
  mount(ServiceActionButtons, {
    props: {
      serviceName: 'nginx',
      nodeId: 'n1',
      status,
      activeAction: action ? { nodeId: 'n1', serviceName: 'nginx', action } : null,
    },
    global: { mocks: { $t: (key: string) => key } },
  })

const drawings = (wrapper: ReturnType<typeof buttons>) =>
  wrapper.findAll('svg.icon path').map(path => path.attributes('d'))

describe('ServiceActionButtons icons (#24451)', () => {
  it('draws start and restart for a stopped service', () => {
    expect(drawings(buttons('stopped'))).toEqual([ICONS['play-solid'], ICONS.refresh])
  })

  it('draws stop and restart for a running service, the square filled', () => {
    const wrapper = buttons('running')
    expect(drawings(wrapper)).toEqual([ICONS['stop-solid'], ICONS.refresh])
    expect(wrapper.get('svg.icon').attributes('fill')).toBe('currentColor')
  })

  it('shows a BaseSpinner in place of the drawing of the action in progress', () => {
    const wrapper = buttons('stopped', 'start')
    expect(wrapper.findAllComponents(BaseSpinner)).toHaveLength(1)
    expect(drawings(wrapper)).toEqual([ICONS.refresh])
  })
})
