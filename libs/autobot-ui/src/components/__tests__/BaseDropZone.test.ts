// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// BaseDropZone and useFileDrop (#22365): which drags count, one check for dropped and picked files, the picker by
// button, and what is said about it. jsdom has no DragEvent, so a drag is a plain event with a `dataTransfer`.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { defineComponent, h, nextTick, ref } from 'vue'
import { mount, type VueWrapper } from '@vue/test-utils'
import BaseDropZone from '../BaseDropZone.vue'
import { LIVE_REGION_ID } from '../../composables/useAnnounce'
import { matchesAccept } from '../../composables/useFileDrop'

const file = (name: string, type = '', size = 1): File => {
  const made = new File(['x'], name, { type })
  Object.defineProperty(made, 'size', { value: size })
  return made
}

function drag(target: Element, type: string, files: File[] = [], types = ['Files'], relatedTarget: Element | null = null) {
  const event = new Event(type, { bubbles: true, cancelable: true })
  const dataTransfer = { types, files, dropEffect: 'none' }
  Object.assign(event, { dataTransfer, relatedTarget })
  target.dispatchEvent(event)
  return { prevented: event.defaultPrevented, dropEffect: dataTransfer.dropEffect }
}

let wrapper: VueWrapper
const TEXTS = { title: 'Drop files here', activeTitle: 'Release to add', hint: 'CSV up to 5 bytes', browseLabel: 'Browse files', refusalText: () => 'refused' }

function render(props: Record<string, unknown> = {}) {
  wrapper = mount(BaseDropZone, {
    props: { ...TEXTS, ...props },
    slots: props.variant === 'overlay' ? { default: () => h('p', { class: 'child' }, 'host') } : {},
    attachTo: document.body,
  })
  return wrapper
}

const root = () => wrapper.element as Element
const prompt = () => wrapper.find('[data-slot="drop-zone-prompt"]')
const said = () => document.getElementById(LIVE_REGION_ID)?.textContent
const names = (event: string) =>
  (wrapper.emitted(event) ?? []).map(([list]) => (list as Array<File | { file: File; reason: string }>)
    .map((entry) => ('reason' in entry ? `${entry.file.name}: ${entry.reason}` : entry.name)))

function pickFiles(...files: File[]) {
  const input = wrapper.get('input[type="file"]')
  const reset = vi.fn()
  Object.defineProperty(input.element, 'files', { value: files, configurable: true })
  Object.defineProperty(input.element, 'value', { set: reset, get: () => 'x', configurable: true })
  return { done: input.trigger('change'), reset }
}

beforeEach(() => {
  vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => cb(0))
})
afterEach(() => {
  wrapper?.unmount()
  vi.unstubAllGlobals()
  document.body.innerHTML = ''
})

describe('which drags count', () => {
  it('the overlay shows only while files are over the host, and stays over its children', async () => {
    render({ variant: 'overlay' })
    const child = wrapper.get('.child').element
    expect(prompt().exists()).toBe(false)
    drag(root(), 'dragenter')
    await nextTick()
    expect(prompt().text()).toContain('Release to add')
    drag(child, 'dragenter') // the child is entered before the host is left
    drag(root(), 'dragleave')
    await nextTick()
    expect(prompt().exists()).toBe(true)
    drag(child, 'dragleave')
    await nextTick()
    expect(prompt().exists()).toBe(false)
  })

  it('ends when the pointer goes outside, also after a child was removed under it', async () => {
    render({ variant: 'overlay' })
    drag(root(), 'dragenter')
    drag(wrapper.get('.child').element, 'dragenter') // and this child never says it was left
    drag(root(), 'dragleave', [], ['Files'], document.body)
    await nextTick()
    expect(prompt().exists()).toBe(false)
  })

  it.each(['dragenter', 'dragover', 'drop'])('a %s without files is left to the page', async (type) => {
    render({ variant: 'overlay' })
    expect(drag(root(), type, [], ['text/plain']).prevented).toBe(false)
    await nextTick()
    expect(prompt().exists()).toBe(false)
    expect([wrapper.emitted('files'), wrapper.emitted('refused')]).toEqual([undefined, undefined])
    expect(drag(root(), type).prevented).toBe(true) // the control
  })

  it('a drop ends the drag state', async () => {
    render()
    drag(root(), 'dragenter')
    await nextTick()
    expect(wrapper.classes()).toContain('aui-drop-zone--over')
    drag(root(), 'drop', [file('a.csv')])
    await nextTick()
    expect(wrapper.classes()).not.toContain('aui-drop-zone--over')
    expect(prompt().text()).toContain('Drop files here')
  })
})

describe('one check for dropped and picked files', () => {
  const some = () => [file('a.CSV'), file('b.exe'), file('c.csv', '', 9), file('d.csv'), file('e.csv')]
  const limits = { accept: '.csv', maxSize: 5, maxFiles: 2 }

  it.each(['drop', 'pick'])('%s: takes what fits and names the reason for the rest', async (way) => {
    render(limits)
    if (way === 'drop') drag(root(), 'drop', some())
    else await pickFiles(...some()).done
    expect(names('files')).toEqual([['a.CSV', 'd.csv']])
    expect(names('refused')).toEqual([['b.exe: type', 'c.csv: size', 'e.csv: count']])
  })

  it('takes one file when it is not `multiple`, and says nothing about files that all fit', () => {
    render({ multiple: false, maxFiles: 9 })
    drag(root(), 'drop', [file('a'), file('b')])
    expect(names('files')).toEqual([['a']])
    expect(names('refused')).toEqual([['b: count']])
    drag(root(), 'drop', [file('c')])
    expect(names('refused')).toHaveLength(1)
  })

  it('emits no empty list', () => {
    render(limits)
    drag(root(), 'drop', [file('b.exe')])
    expect(wrapper.emitted('files')).toBeUndefined()
  })

  it.each([
    ['a.txt', 'text/plain', '.md, .TXT', true],
    ['a.png', 'image/png', 'image/*', true],
    ['a.png', 'image/png', 'image/jpeg', false],
    ['a.json', 'application/json', 'application/json', true],
    ['image', '', 'image/*', false],
    ['any', '', undefined, true],
  ])('%s (%s) against %s: %s', (name, type, accept, taken) => {
    expect(matchesAccept(file(name, type), accept)).toBe(taken)
  })
})

describe('the picker', () => {
  it('is opened by a real button, and by the host through `open()`', async () => {
    render()
    const click = vi.spyOn(wrapper.get('input[type="file"]').element as HTMLInputElement, 'click').mockImplementation(() => {})
    const button = wrapper.get('button') // Enter and Space are the native button's own activation
    expect(button.text()).toBe('Browse files')
    await button.trigger('click')
    ;(wrapper.vm as unknown as { open(): void }).open()
    expect(click).toHaveBeenCalledTimes(2)
  })

  it('is opened by a click anywhere on the panel, once', async () => {
    render()
    const click = vi.spyOn(wrapper.get('input[type="file"]').element as HTMLInputElement, 'click').mockImplementation(() => {})
    await wrapper.get('[data-slot="drop-zone-title"]').trigger('click')
    expect(click).toHaveBeenCalledTimes(1)
    await wrapper.setProps({ disabled: true })
    await wrapper.get('[data-slot="drop-zone-title"]').trigger('click')
    expect(click).toHaveBeenCalledTimes(1)
  })

  it('keeps its input out of the tab order and hands it the same limits', () => {
    render({ accept: '.csv', multiple: false })
    const input = wrapper.get('input[type="file"]')
    expect(input.attributes('hidden')).toBeDefined()
    expect(input.attributes('accept')).toBe('.csv')
    expect(input.attributes('multiple')).toBeUndefined()
  })

  it('empties the input, so the same file can be picked twice', async () => {
    render()
    const { done, reset } = pickFiles(file('a.csv'))
    await done
    expect(reset).toHaveBeenCalledWith('')
    expect(names('files')).toEqual([['a.csv']])
  })
})

describe('a zone that gives way to the chosen file', () => {
  const Screen = defineComponent({
    setup: () => ({ TEXTS, chosen: ref(false) }),
    components: { BaseDropZone },
    template: `
      <button id="elsewhere">elsewhere</button>
      <BaseDropZone v-bind="TEXTS" :variant="chosen ? 'overlay' : 'panel'" @files="chosen = true">
        <template #default="{ open }">
          <button id="replace" @click="open">replace</button><button id="remove" @click="chosen = false">remove</button>
        </template>
      </BaseDropZone>`,
  })
  const settle = async () => { for (let i = 0; i < 3; i++) await nextTick() }

  it('keeps the focus inside, and hands `open` to the content', async () => {
    wrapper = mount(Screen, { attachTo: document.body })
    ;(wrapper.get('[data-slot="drop-zone"] button').element as HTMLElement).focus()
    await pickFiles(file('a.csv')).done
    await settle()
    expect(document.activeElement?.id).toBe('replace')

    const click = vi.spyOn(wrapper.get('input[type="file"]').element as HTMLInputElement, 'click').mockImplementation(() => {})
    await wrapper.get('#replace').trigger('click')
    expect(click).toHaveBeenCalledTimes(1)

    ;(wrapper.get('#remove').element as HTMLElement).focus()
    await wrapper.get('#remove').trigger('click')
    await settle()
    expect(document.activeElement?.textContent?.trim()).toBe('Browse files')
  })

  it('leaves the focus alone when it is elsewhere', async () => {
    wrapper = mount(Screen, { attachTo: document.body })
    document.getElementById('elsewhere')?.focus()
    drag(wrapper.get('[data-slot="drop-zone"]').element, 'drop', [file('a.csv')])
    await settle()
    expect(wrapper.find('#replace').exists()).toBe(true)
    expect(document.activeElement?.id).toBe('elsewhere')
  })
})

describe('states', () => {
  it('disabled takes no drop and opens no picker, and the browser does not open the file', async () => {
    render({ disabled: true })
    const click = vi.spyOn(wrapper.get('input[type="file"]').element as HTMLInputElement, 'click')
    expect(wrapper.attributes('aria-disabled')).toBe('true')
    expect(wrapper.get('button').attributes('disabled')).toBeDefined()
    drag(root(), 'dragenter')
    expect(drag(root(), 'dragover')).toEqual({ prevented: true, dropEffect: 'none' })
    expect(drag(root(), 'drop', [file('a.csv')]).prevented).toBe(true)
    await nextTick()
    expect(wrapper.classes()).not.toContain('aui-drop-zone--over')
    ;(wrapper.vm as unknown as { open(): void }).open()
    expect(click).not.toHaveBeenCalled()
    expect(wrapper.emitted('files')).toBeUndefined()
  })

  it('a disabled overlay leaves its host enabled', () => {
    render({ variant: 'overlay', disabled: true })
    expect(wrapper.attributes('aria-disabled')).toBeUndefined()
  })

  it('names the zone by its title, and links the hint and the error to the button', () => {
    render({ error: 'The upload failed' })
    const textOf = (ids: string | undefined) => (ids ?? '').split(' ').map((id) => document.getElementById(id)?.textContent)
    expect(wrapper.attributes('role')).toBe('group')
    expect(textOf(wrapper.attributes('aria-labelledby'))).toEqual(['Drop files here'])
    expect(textOf(wrapper.get('button').attributes('aria-describedby'))).toEqual(['CSV up to 5 bytes', 'The upload failed'])
    expect(wrapper.get('[data-slot="drop-zone-error"]').text()).toBe('The upload failed')
    expect(said()).toBe('The upload failed')
  })

  it('announces the drag and each refused file', async () => {
    render({ accept: '.csv', refusalText: ({ file: f, reason }: { file: File; reason: string }) => `${f.name} refused (${reason}).` })
    drag(root(), 'dragenter')
    await nextTick()
    expect(said()).toBe('Release to add')
    drag(root(), 'drop', [file('a.exe'), file('b.exe')])
    expect(said()).toBe('a.exe refused (type). b.exe refused (type).')
  })
})
