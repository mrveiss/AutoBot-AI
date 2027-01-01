// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The one icon component of both apps (#24451).
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent } from 'vue'
import BaseIcon, { ICONS } from '../BaseIcon.vue'
import { Icon, ICONS as exported } from '../../../index'
import BaseCheckbox from '../BaseCheckbox.vue'

describe('BaseIcon (#24451)', () => {
  it('is what the kit exports as Icon, with its drawings', () => {
    expect(Icon).toBe(BaseIcon)
    expect(exported).toBe(ICONS)
  })

  it('draws the named path as a hidden, stroked svg of size md', () => {
    const svg = mount(BaseIcon, { props: { name: 'check' } })
    expect(svg.element.tagName.toLowerCase()).toBe('svg')
    expect(svg.classes()).toEqual(['icon', 'icon-md'])
    expect(svg.attributes()).toMatchObject({
      viewBox: '0 0 24 24',
      fill: 'none',
      stroke: 'currentColor',
      'aria-hidden': 'true',
    })
    expect(svg.get('path').attributes('d')).toBe(ICONS.check)
    expect(svg.get('path').attributes('stroke-width')).toBe('2')
  })

  it('takes size, spin, fill, stroke width and extra attributes', () => {
    const svg = mount(BaseIcon, {
      props: { name: 'star', size: 'xs', spin: true, filled: true, strokeWidth: 3 },
      attrs: { class: 'mine', 'data-slot': 'part' },
    })
    expect(svg.classes()).toEqual(expect.arrayContaining(['icon-xs', 'icon-spin', 'mine']))
    expect([svg.attributes('fill'), svg.attributes('stroke')]).toEqual(['currentColor', 'none'])
    expect(svg.get('path').attributes('stroke-width')).toBe('3')
    expect(svg.attributes('data-slot')).toBe('part')
  })

  it('is stubbed and found by the name Icon, which its file name is not', () => {
    const Host = defineComponent({ components: { Glyph: BaseIcon }, template: '<div><Glyph name="check" /></div>' })
    const host = mount(Host, { global: { stubs: { Icon: true } } })
    expect(host.find('svg').exists()).toBe(false)
    expect(host.findComponent({ name: 'Icon' }).exists()).toBe(true)
  })

  it('a checkbox shows the tick, and the dash while indeterminate', async () => {
    const box = mount(BaseCheckbox)
    const mark = () => box.get('[data-slot="checkbox-mark"] path').attributes('d')
    expect(mark()).toBe(ICONS['checkbox-check'])
    await box.setProps({ indeterminate: true })
    expect(mark()).toBe(ICONS['checkbox-dash'])
  })
})
