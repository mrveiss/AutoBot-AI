// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the node metrics wait with the kit's BaseSpinner, which says what it waits for.

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { BaseSpinner } from '@autobot/ui'
import NodeMetricsGrid from './NodeMetricsGrid.vue'

const row = {
  node_id: 'n1',
  hostname: 'node-1',
  ip_address: '',
  status: 'online',
  cpu_percent: 1,
  memory_percent: 2,
  disk_percent: 3,
  last_heartbeat: null,
  services_running: 1,
  services_failed: 0,
}

const grid = (loading: boolean, nodes: (typeof row)[] = []) =>
  mount(NodeMetricsGrid, { props: { nodes, loading }, global: { mocks: { $t: (key: string) => key } } })

describe('NodeMetricsGrid spinner (#24451)', () => {
  it('shows a large, labelled BaseSpinner while the first metrics load', () => {
    const spinner = grid(true).getComponent(BaseSpinner)
    expect(spinner.classes()).toContain('aui-spinner--lg')
    expect(spinner.attributes('role')).toBe('status')
    expect(spinner.text()).toBe('settings.admin.configDefaultsSettings.loading')
  })

  it('keeps the rows, without a spinner, while a later poll loads', () => {
    const wrapper = grid(true, [row])
    expect(wrapper.findComponent(BaseSpinner).exists()).toBe(false)
    expect(wrapper.text()).toContain('node-1')
  })

  it('shows none once they are read', () => {
    expect(grid(false).findComponent(BaseSpinner).exists()).toBe(false)
  })
})
