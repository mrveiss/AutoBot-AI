// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * The screens that take one file use the kit's drop zone (#22365): what fits is shown in its place, what does not
 * is refused in words, and a file can be taken back.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount, type VueWrapper } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'

const showToast = vi.fn()
vi.mock('@/composables/useNotificationBus', () => ({ useNotificationBus: () => ({ showToast }) }))
vi.mock('@/composables/useVisionApi', () => ({ processImage: vi.fn() }))
vi.mock('@/utils/fetchWithAuth', () => ({ fetchWithAuth: vi.fn() }))
vi.mock('vue-router', () => ({ useRoute: () => ({ params: { companyId: 'c1' } }) }))
vi.mock('@/composables/usePlugins', () => ({
  usePlugins: () => ({ installFromZip: vi.fn(), installFromGit: vi.fn(), error: { value: null } }),
}))

import VisionAnalysisModal from '@/components/chat/VisionAnalysisModal.vue'
import PluginInstallModal from '@/components/plugins/PluginInstallModal.vue'
import CompanyPortabilityView from '@/views/llc/CompanyPortabilityView.vue'

const i18n = createI18n({ legacy: false, locale: 'en', fallbackLocale: 'en', messages: { en } })
const modal = { template: '<div><slot /><slot name="actions" /><slot name="footer" /></div>' }
let wrapper: VueWrapper

function show(component: object, props: Record<string, unknown> = {}): void {
  wrapper = mount(component, { props, global: { plugins: [i18n], stubs: { Icon: true, BaseModal: modal } } })
}

async function drop(...files: File[]): Promise<void> {
  await wrapper.get('[data-slot="drop-zone"]').trigger('drop', { dataTransfer: { types: ['Files'], files } })
  await flushPromises()
}

const file = (name: string, type = '') => new File(['x'], name, { type })
const oneOnly = (name: string) => en.ui.fileDrop.oneOnly.replace('{name}', name)

describe('screens that take one file (#22365)', () => {
  beforeEach(() => {
    showToast.mockReset()
    URL.createObjectURL = vi.fn(() => 'blob:x')
    URL.revokeObjectURL = vi.fn()
  })

  afterEach(() => {
    wrapper.unmount()
  })

  it('image analysis: shows the picture, takes it back, and refuses anything else', async () => {
    show(VisionAnalysisModal)
    await drop(file('notes.txt', 'text/plain'))
    expect(wrapper.text()).toContain(en.chat.vision.invalidImageFile)

    await drop(file('cat.png', 'image/png'), file('dog.png', 'image/png'))
    expect(wrapper.text()).toContain('cat.png')
    expect(wrapper.text()).toContain(oneOnly('dog.png'))

    await drop(file('bird.png', 'image/png'))
    expect(wrapper.text()).toContain('bird.png')
    expect(wrapper.text()).not.toContain('cat.png')

    await wrapper.get('button[aria-label="Remove bird.png"]').trigger('click')
    expect(wrapper.text()).toContain(en.chat.vision.dropPrompt)
  })

  it('company import: shows the file and takes it back', async () => {
    show(CompanyPortabilityView, { companyId: 'c1' })
    await drop(file('company.zip', 'application/zip'))
    expect(showToast).toHaveBeenCalledWith(en.llc.portability.toastOnlyJson, 'error')
    expect(wrapper.find('[data-testid="import-file"]').exists()).toBe(false)

    await drop(file('company.json', 'application/json'))
    expect(wrapper.get('[data-testid="import-file"]').text()).toContain('company.json')

    const clear = wrapper.findAll('[data-testid="import-file"] button').find((b) => b.text() === en.llc.portability.clearFile)
    await clear!.trigger('click')
    expect(wrapper.find('[data-testid="import-file"]').exists()).toBe(false)
  })

  it('plugin install: names the archive in the zone, and refuses another type', async () => {
    show(PluginInstallModal, { open: true })
    await drop(file('plugin.tar.gz'))
    expect(wrapper.text()).toContain(en.views.plugins.install.zipOnly)

    await drop(file('plugin.zip'))
    expect(wrapper.get('[data-testid="plugin-zip"]').text()).toContain('plugin.zip')
    expect(wrapper.text()).not.toContain(en.views.plugins.install.zipOnly)
  })
})
