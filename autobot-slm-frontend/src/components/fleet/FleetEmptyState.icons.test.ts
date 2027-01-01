// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #24451: the empty fleet is the kit's EmptyState, with the kit's server drawing.

import { describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { EmptyState, ICONS } from '@autobot/ui'
import FleetEmptyState from './FleetEmptyState.vue'

const store = vi.hoisted(() => ({ nodesError: null as string | null }))

vi.mock('@/stores/fleet', () => ({ useFleetStore: () => store }))

const empty = () => mount(FleetEmptyState, { global: { mocks: { $t: (key: string) => key } } })

describe('FleetEmptyState (#24451)', () => {
  it('says that no nodes are registered and offers to add one', async () => {
    const wrapper = empty()
    const state = wrapper.getComponent(EmptyState)
    expect(state.get('svg.icon path').attributes('d')).toBe(ICONS.server)
    expect(state.get('h3').text()).toBe('fleetOverview.noNodesRegistered')

    await state.get('button').trigger('click')
    expect(wrapper.emitted('add')).toHaveLength(1)
  })
})
