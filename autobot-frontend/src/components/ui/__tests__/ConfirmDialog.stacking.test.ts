// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// A confirmation asked from inside a dialog paints above it (#22023): both are on one layer,
// so the one teleported later wins, and the app-wide confirm dialog is mounted before any other.

import { describe, expect, it } from 'vitest'
import { defineComponent, h } from 'vue'
import { flushPromises, mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import { BaseModal } from '@autobot/ui'
import en from '@/i18n/locales/en.json'
import ConfirmDialog from '../ConfirmDialog.vue'
import { useConfirmDialog, _resetForTests } from '@/composables/useConfirmDialog'

describe('ConfirmDialog over an open dialog', () => {
  it('comes after the dialog that asked, in document order', async () => {
    _resetForTests()
    const app = defineComponent({
      render: () => [h(ConfirmDialog), h(BaseModal, { modelValue: true, title: 'Underneath' })],
    })
    const wrapper = mount(app, {
      attachTo: document.body,
      global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })], stubs: { teleport: false } },
    })
    const { confirm } = useConfirmDialog()
    void confirm({ title: 'Asked', message: 'm' })
    await flushPromises()
    const titles = [...document.body.querySelectorAll('.aui-dialog h3')].map((h3) => h3.textContent?.trim())
    expect(titles).toEqual(['Underneath', 'Asked'])
    wrapper.unmount()
    _resetForTests()
  })
})
