// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseCheckbox (#22022): a native checkbox that shows what the props say (checked, mixed,
// disabled), and has an accessible name from its slot, an aria-label or BaseFormField.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, nextTick, ref } from 'vue'
import BaseCheckbox from '../BaseCheckbox.vue'
import BaseFormField from '../BaseFormField.vue'
import checkboxSource from '../BaseCheckbox.vue?raw'

type Wrapper = ReturnType<typeof mount>
const input = (w: Wrapper) => w.get('input').element as HTMLInputElement

async function click(w: Wrapper): Promise<void> {
  input(w).click()
  await nextTick()
  await nextTick()
}

describe('BaseCheckbox', () => {
  it('v-model works in both directions', async () => {
    const w = mount(
      defineComponent({
        components: { BaseCheckbox },
        setup: () => ({ value: ref(false) }),
        template: '<BaseCheckbox v-model="value">Audit logging</BaseCheckbox>',
      }),
      { attachTo: document.body },
    )
    expect(input(w).checked).toBe(false)
    await click(w)
    expect(w.vm.value).toBe(true)
    expect(input(w).checked).toBe(true)
    w.vm.value = false
    await nextTick()
    expect(input(w).checked).toBe(false)
    w.unmount()
  })

  it('runs a change handler after v-model, so the handler reads the new value', async () => {
    const seen: boolean[] = []
    const w = mount(
      defineComponent({
        components: { BaseCheckbox },
        setup() {
          const value = ref(false)
          return { value, save: () => seen.push(value.value) }
        },
        template: '<BaseCheckbox v-model="value" @change="save" />',
      }),
      { attachTo: document.body },
    )
    await click(w)
    expect(seen).toEqual([true])
    w.unmount()
  })

  it('shows the mixed state, and a click asks to check', async () => {
    const w = mount(BaseCheckbox, { props: { indeterminate: true }, attachTo: document.body })
    expect(input(w).indeterminate).toBe(true)
    await click(w)
    expect(w.emitted('update:modelValue')).toEqual([[true]])
    await w.setProps({ modelValue: true, indeterminate: false })
    expect([input(w).checked, input(w).indeterminate]).toEqual([true, false])
    w.unmount()
  })

  it('keeps showing the props when the parent refuses the change', async () => {
    const w = mount(BaseCheckbox, { props: { modelValue: false, indeterminate: true }, attachTo: document.body })
    await click(w)
    expect([input(w).checked, input(w).indeterminate]).toEqual([false, true])
    w.unmount()
  })

  it('disabled disables the native control, looks disabled and emits nothing', async () => {
    const w = mount(BaseCheckbox, { props: { disabled: true }, attachTo: document.body })
    expect(input(w).disabled).toBe(true)
    expect(w.classes()).toContain('aui-checkbox--disabled')
    await click(w)
    expect(w.emitted('update:modelValue')).toBeUndefined()
    w.unmount()
  })

  it('takes its accessible name from the slot label, which is clickable', async () => {
    const w = mount(BaseCheckbox, { slots: { default: 'Notify on failure' }, attachTo: document.body })
    expect(w.element.tagName).toBe('LABEL')
    expect(input(w).labels?.[0]?.textContent?.trim()).toBe('Notify on failure')
    ;(w.element as HTMLLabelElement).click()
    await nextTick()
    expect(w.emitted('update:modelValue')).toEqual([[true]])
    w.unmount()
  })

  it('without a slot it takes aria-label on the input and renders no empty label', () => {
    const w = mount(BaseCheckbox, { attrs: { 'aria-label': 'Select row 3', class: 'mine', 'data-test': 'row' } })
    expect(w.find('label').exists()).toBe(false)
    expect(w.get('input').attributes('aria-label')).toBe('Select row 3')
    expect(w.classes()).toContain('mine')
    expect(w.attributes('data-test')).toBe('row')
  })

  it('inside BaseFormField it carries the label and the error', () => {
    const w = mount(
      defineComponent({
        components: { BaseCheckbox, BaseFormField },
        template: `<BaseFormField id="shell" label="Shell access" error="Required" required
          v-slot="{ id, describedBy, invalid, required }">
          <BaseCheckbox :id="id" :aria-describedby="describedBy" :aria-invalid="invalid" :required="required" />
        </BaseFormField>`,
      }),
      { attachTo: document.body },
    )
    const control = w.get('input')
    expect(input(w).labels?.[0]?.textContent).toContain('Shell access')
    expect(control.attributes('aria-describedby')).toBe('shell-error')
    expect(control.attributes('aria-invalid')).toBe('true')
    expect(control.attributes('required')).toBeDefined()
    expect(w.get('#shell-error').text()).toBe('Required')
    w.unmount()
  })

  it('resets what an app stylesheet may set on every input', () => {
    const css = checkboxSource.split('<style scoped>')[1]
    expect(css).toMatch(/\[data-slot="checkbox-input"\] \{[^}]*padding: 0;/)
    expect(css).toMatch(/\[data-slot="checkbox-input"\]:disabled \{\s*opacity: 1;/)
  })

  it('a ticked invalid box shows its edge apart from the fill, also where both have one colour', () => {
    const css = checkboxSource.split('<style scoped>')[1]
    const rule = css.match(/\[aria-invalid="true"\]:checked,\s*[^{]*\[aria-invalid="true"\]:indeterminate \{([^}]*)\}/)?.[1]
    expect(rule).toContain('background-clip: content-box;')
    expect(rule).toContain('padding: 1px;')
  })

  it('uses tokens only: no shadow and no literal colour', () => {
    const css = checkboxSource.split('<style scoped>')[1]
    expect(css).not.toMatch(/box-shadow(?!: none)/)
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(/)
  })
})
