// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the node metrics wait with the kit's BaseSpinner, which says what it waits for.

import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import { BaseSpinner } from '@autobot/ui'
import NodeMetricsGrid from './NodeMetricsGrid.vue'

const grid = (loading: boolean) =>
  mount(NodeMetricsGrid, { props: { nodes: [], loading }, global: { mocks: { $t: (key: string) => key } } })

describe('NodeMetricsGrid spinner (#24451)', () => {
  it('shows a large, labelled BaseSpinner while the metrics load', () => {
    const spinner = grid(true).getComponent(BaseSpinner)
    expect(spinner.classes()).toContain('aui-spinner--lg')
    expect(spinner.attributes('role')).toBe('status')
    expect(spinner.text()).toBe('settings.admin.configDefaultsSettings.loading')
  })

  it('shows none once they are read', () => {
    expect(grid(false).findComponent(BaseSpinner).exists()).toBe(false)
  })
})
