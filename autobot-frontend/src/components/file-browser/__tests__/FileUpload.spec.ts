// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import type { App } from 'vue'
import FileUpload from '../FileUpload.vue'

// vue-i18n: provide a minimal $t stub so template calls resolve to the key
const i18nPlugin = {
  install(app: App) {
    app.config.globalProperties.$t = (key: string) => key
  }
}

const mountFileUpload = () =>
  mount(FileUpload, { slots: { default: '<ul data-testid="list" />' }, global: { plugins: [i18nPlugin] } })

const file = (name: string) => new File(['x'], name, { type: 'text/plain' })
const drag = (...files: File[]) => ({ dataTransfer: { types: ['Files'], files } })
const names = (wrapper: ReturnType<typeof mountFileUpload>) =>
  wrapper.emitted<[File[]]>('files-selected')?.map(([files]) => files.map((f) => f.name))

describe('FileUpload (#22365)', () => {
  it('shows the list it wraps, and the drop text only while files are over it', async () => {
    const wrapper = mountFileUpload()
    const list = wrapper.get('[data-testid="list"]')
    expect(wrapper.text()).not.toContain('fileBrowser.upload.dropTitle')

    await list.trigger('dragenter', drag())
    expect(wrapper.text()).toContain('fileBrowser.upload.dropTitle')
    expect(wrapper.find('[data-testid="list"]').exists()).toBe(true)

    await list.trigger('drop', drag(file('a.txt'), file('b.md')))
    expect(names(wrapper)).toEqual([['a.txt', 'b.md']])
    expect(wrapper.text()).not.toContain('fileBrowser.upload.dropTitle')
  })

  it('triggerFileSelect opens the picker, and the picked files come in one event', async () => {
    const wrapper = mountFileUpload()
    const input = wrapper.get('input[type="file"]')
    const click = vi.spyOn(input.element as HTMLInputElement, 'click').mockImplementation(() => {})
    wrapper.vm.triggerFileSelect()
    expect(click).toHaveBeenCalledTimes(1)

    Object.defineProperty(input.element, 'files', { value: [file('a.txt'), file('b.md')], configurable: true })
    await input.trigger('change')
    expect(names(wrapper)).toEqual([['a.txt', 'b.md']])
  })

  it('emits nothing when the picker is closed without a file', async () => {
    const wrapper = mountFileUpload()
    await wrapper.get('input[type="file"]').trigger('change')
    expect(wrapper.emitted('files-selected')).toBeUndefined()
  })
})
