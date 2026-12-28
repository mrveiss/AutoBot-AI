// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #22349, #22365: the Chat files upload target -- the kit's drop zone, with a progress bar.
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import ChatFilePanelUpload from '../ChatFilePanelUpload.vue'

const mountUpload = (props: { loading?: boolean; progress?: number } = {}) =>
  mount(ChatFilePanelUpload, {
    props: { loading: false, progress: 0, ...props },
    global: { mocks: { $t: (k: string) => k }, stubs: { Icon: true } },
  })

const file = (name: string) => new File(['x'], name, { type: 'text/plain' })
const drag = (...files: File[]) => ({ dataTransfer: { types: ['Files'], files } })
const names = (wrapper: ReturnType<typeof mountUpload>) =>
  wrapper.emitted<[File[]]>('files')?.map(([files]) => files.map((f) => f.name))

describe('ChatFilePanelUpload (#22349)', () => {
  it('opens the file picker from a real button and hands over what was picked', async () => {
    const wrapper = mountUpload()
    const input = wrapper.get('input[type="file"]')
    const click = vi.spyOn(input.element as HTMLInputElement, 'click').mockImplementation(() => {})
    await wrapper.get('[data-testid="upload-target"] button').trigger('click')
    expect(click).toHaveBeenCalledTimes(1)

    Object.defineProperty(input.element, 'files', { value: [file('a.txt'), file('b.txt')], configurable: true })
    await input.trigger('change')
    expect(names(wrapper)).toEqual([['a.txt', 'b.txt']])
  })

  it('emits the dropped files as an array and leaves the drag state', async () => {
    const wrapper = mountUpload()
    const target = wrapper.get('[data-testid="upload-target"]')
    await target.trigger('dragenter', drag())
    expect(target.text()).toContain('chat.filePanel.dropFiles')
    await target.trigger('drop', drag(file('a.txt')))
    expect(names(wrapper)).toEqual([['a.txt']])
    expect(target.text()).toContain('chat.filePanel.clickOrDrag')
  })

  it('emits nothing for an empty drop', async () => {
    const wrapper = mountUpload()
    await wrapper.get('[data-testid="upload-target"]').trigger('drop', drag())
    expect(wrapper.emitted('files')).toBeUndefined()
  })

  it('takes no drop and opens no picker while loading', async () => {
    const wrapper = mountUpload({ loading: true })
    await wrapper.get('[data-testid="upload-target"]').trigger('drop', drag(file('a.txt')))
    expect(wrapper.emitted('files')).toBeUndefined()
    expect(wrapper.get('[data-testid="upload-target"] button').attributes('disabled')).toBeDefined()
  })

  it.each([[0, false], [1, true], [50, true], [99, true], [100, false]])(
    'progress %i renders the bar: %s',
    (progress, shown) => {
      const wrapper = mountUpload({ progress })
      expect(wrapper.find('[data-testid="upload-progress"]').exists()).toBe(shown)
      expect(wrapper.find('[role="progressbar"]').exists()).toBe(shown)
    }
  )
})
