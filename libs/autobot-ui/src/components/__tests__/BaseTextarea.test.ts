// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseTextarea (#22022): a native <textarea> with v-model, rows and disabled, that takes its
// label and error from BaseFormField.
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { defineComponent, ref } from 'vue'
import BaseFormField from '../BaseFormField.vue'
import BaseTextarea from '../BaseTextarea.vue'
import textareaSource from '../BaseTextarea.vue?raw'

describe('BaseTextarea', () => {
  it('v-model works in both directions, line breaks kept', async () => {
    const Host = defineComponent({
      components: { BaseTextarea },
      setup: () => ({ value: ref('first') }),
      template: '<BaseTextarea v-model="value" />',
    })
    const w = mount(Host)
    const el = w.get('textarea').element as HTMLTextAreaElement
    expect(el.value).toBe('first')
    await w.get('textarea').setValue('one\ntwo')
    expect(w.vm.value).toBe('one\ntwo')
    w.vm.value = 'from the parent'
    await w.vm.$nextTick()
    expect(el.value).toBe('from the parent')
  })

  it('renders the rows it is given, 4 by default', () => {
    expect(mount(BaseTextarea).attributes('rows')).toBe('4')
    expect(mount(BaseTextarea, { props: { rows: 10 } }).attributes('rows')).toBe('10')
  })

  it('disabled disables the native control', () => {
    expect(mount(BaseTextarea).attributes('disabled')).toBeUndefined()
    expect(mount(BaseTextarea, { props: { disabled: true } }).attributes('disabled')).toBeDefined()
  })

  it('passes other attributes to the native control', () => {
    const w = mount(BaseTextarea, { attrs: { 'aria-label': 'Notes', placeholder: 'Write', readonly: true, maxlength: 20 } })
    expect(w.attributes()).toMatchObject({ 'aria-label': 'Notes', placeholder: 'Write', maxlength: '20' })
    expect(w.attributes('readonly')).toBeDefined()
  })

  it('inside BaseFormField it carries the label, the hint and the error', () => {
    const w = mount(
      defineComponent({
        components: { BaseFormField, BaseTextarea },
        template: `<BaseFormField id="reason" label="Reason" hint="Shown to the requester" error="Give a reason" required
          v-slot="{ id, describedBy, invalid, required }">
          <BaseTextarea :id="id" :aria-describedby="describedBy" :aria-invalid="invalid" :required="required" />
        </BaseFormField>`,
      }),
    )
    const field = w.get('textarea')
    expect(w.get('label').attributes('for')).toBe(field.attributes('id'))
    expect(field.attributes('aria-describedby')).toBe('reason-hint reason-error')
    expect(field.attributes('aria-invalid')).toBe('true')
    expect(field.attributes('required')).toBeDefined()
    expect(w.get('#reason-error').text()).toBe('Give a reason')
  })

  it('uses tokens only: no shadow and no literal colour', () => {
    const css = textareaSource.split('<style scoped>')[1]
    expect(css).not.toMatch(/box-shadow(?!: none)/)
    expect(css).not.toMatch(/#[0-9a-fA-F]{3,8}\b|\b(?:rgb|hsl)a?\(/)
  })
})
