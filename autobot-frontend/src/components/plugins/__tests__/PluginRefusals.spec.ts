// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/** The plugins discovery refused are listed with their reasons, and nothing shows when there are none (#24007). */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import PluginRefusals from '../PluginRefusals.vue'

const global = { mocks: { $t: (key: string) => key } }

describe('PluginRefusals', () => {
  it('lists each refused plugin with its reason', () => {
    const refused = [{ name: 'child', reason: "parent 'x' is disabled" }]
    const wrapper = mount(PluginRefusals, { props: { refused }, global })
    expect(wrapper.text()).toContain('views.plugins.refused')
    expect(wrapper.find('li').text()).toBe("child: parent 'x' is disabled")
  })

  it('renders nothing when nothing was refused', () => {
    const wrapper = mount(PluginRefusals, { props: { refused: [] }, global })
    expect(wrapper.find('ul').exists()).toBe(false)
  })
})
