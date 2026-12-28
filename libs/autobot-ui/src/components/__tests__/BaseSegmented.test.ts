// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseSegmented behavioural tests (#22021): one choice at a time, native radios, controlled by the caller.
import { afterEach, describe, expect, it, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { h, nextTick } from 'vue'
import BaseSegmented from '../BaseSegmented.vue'

const OPTIONS = [
  { value: 'force', label: 'Force' },
  { value: 'grid', label: 'Grid' },
  { value: 'circular', label: 'Circular' },
]

const make = (props: Record<string, unknown> = {}, attrs: Record<string, unknown> = { 'aria-label': 'Layout' }) =>
  mount(BaseSegmented, { props: { modelValue: 'force', options: OPTIONS, ...props }, attrs, attachTo: document.body })
const inputs = (w: ReturnType<typeof make>) => w.findAll<HTMLInputElement>('input[type="radio"]')
const chosen = (w: ReturnType<typeof make>) => inputs(w).filter((i) => i.element.checked).map((i) => i.element.value)

afterEach(() => {
  vi.restoreAllMocks()
  document.body.innerHTML = ''
})

describe('BaseSegmented', () => {
  it('is a named radiogroup whose options are named by their labels', () => {
    const w = make()
    expect(w.attributes('role')).toBe('radiogroup')
    expect(w.attributes('aria-label')).toBe('Layout')
    expect(inputs(w).map((i) => i.element.labels?.[0].textContent)).toEqual(['Force', 'Grid', 'Circular'])
  })

  it('has exactly one option chosen, and none when the value is none of them', async () => {
    const w = make()
    expect(chosen(w)).toEqual(['force'])
    await w.setProps({ modelValue: 'grid' })
    expect(chosen(w)).toEqual(['grid'])
    await w.setProps({ modelValue: 'constructor' })
    expect(chosen(w)).toEqual([])
  })

  it('emits the chosen value and follows a parent that takes it', async () => {
    const w = make({ 'onUpdate:modelValue': (value: string) => w.setProps({ modelValue: value }) })
    await inputs(w)[1].setValue(true)
    await nextTick()
    expect(w.emitted('update:modelValue')).toEqual([['grid']])
    expect(chosen(w)).toEqual(['grid'])
  })

  it('goes back to the old choice when the parent refuses the new one', async () => {
    const w = make()
    await inputs(w)[2].setValue(true)
    await nextTick()
    expect(chosen(w)).toEqual(['force'])
  })

  // jsdom does not move a radio group by arrow key, so this pins what makes the browser do it: enabled radios
  // with one shared name. The app's UiModeSettingsCard test drives the arrow keys themselves.
  it('is one keyboard group, apart from any other on the page', () => {
    const group = (label: string) => h(BaseSegmented, { options: OPTIONS, modelValue: 'force', 'aria-label': label })
    const page = mount(() => [group('Layout'), group('Depth')])
    const names = page.findAll('[role="radiogroup"]').map((g) => new Set(g.findAll('input').map((i) => i.attributes('name'))))
    expect(names.map((n) => n.size)).toEqual([1, 1])
    expect([...names[0]][0]).toBeTruthy()
    expect([...names[0]][0]).not.toBe([...names[1]][0])
    expect(page.findAll('input[tabindex]')).toHaveLength(0)
  })

  it('disables one option, or all of them', async () => {
    const w = make({ options: [OPTIONS[0], { ...OPTIONS[1], disabled: true }] })
    expect(inputs(w).map((i) => i.element.disabled)).toEqual([false, true])
    await w.setProps({ disabled: true })
    expect(inputs(w).map((i) => i.element.disabled)).toEqual([true, true])
  })

  it('warns when the group has no accessible name', () => {
    const warned = vi.spyOn(console, 'warn').mockImplementation(() => undefined)
    const said = () => warned.mock.calls.some((call) => String(call[0]).includes('no accessible name'))
    make({}, { 'aria-labelledby': 'title' })
    expect(said()).toBe(false)
    make({}, {})
    expect(said()).toBe(true)
  })

  it('lets the option slot add an icon beside the label', () => {
    const w = mount(BaseSegmented, {
      props: { modelValue: 'force', options: OPTIONS },
      attrs: { 'aria-label': 'Layout' },
      slots: { option: '<template #option="{ option }"><i data-testid="icon" />{{ option.label }}</template>' },
    })
    expect(w.findAll('[data-testid="icon"]')).toHaveLength(3)
    expect(w.text()).toContain('Circular')
  })
})
