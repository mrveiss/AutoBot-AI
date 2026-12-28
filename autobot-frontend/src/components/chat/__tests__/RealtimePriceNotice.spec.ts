// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #16326: an administrator gets the pricing page, anyone else is told to ask one.
import { describe, it, expect, vi } from 'vitest'
import { mount, RouterLinkStub } from '@vue/test-utils'

const user = vi.hoisted(() => ({ isAdmin: false }))
vi.mock('@/stores/useUserStore', () => ({ useUserStore: () => user }))

import RealtimePriceNotice from '../RealtimePriceNotice.vue'
import VoiceConversationNotices from '../VoiceConversationNotices.vue'
import { realtimePriceNotice } from '@/composables/realtimePriceNotice'

const mountNotice = () =>
  mount(RealtimePriceNotice, { global: { mocks: { $t: (k: string) => k }, stubs: { RouterLink: RouterLinkStub } } })

describe('RealtimePriceNotice', () => {
  it('links an administrator to the pricing page', () => {
    user.isAdmin = true
    expect(mountNotice().findComponent(RouterLinkStub).props('to')).toBe('/admin/pricing')
  })

  it('tells anyone else to ask an administrator', () => {
    user.isAdmin = false
    const wrapper = mountNotice()
    expect(wrapper.findComponent(RouterLinkStub).exists()).toBe(false)
    expect(wrapper.text()).toBe('chat.voice.realtimePriceAsk')
  })

  it('tells the voice window to close when the link is followed', async () => {
    user.isAdmin = true
    realtimePriceNotice.value = 'price unknown'
    const wrapper = mount(VoiceConversationNotices, {
      props: { error: 'price unknown', showInsecureContext: false, origin: '' },
      global: { mocks: { $t: (k: string) => k }, stubs: { RouterLink: RouterLinkStub } },
    })
    await wrapper.findComponent(RouterLinkStub).trigger('click')

    expect(wrapper.emitted('follow-link')).toHaveLength(1)
    realtimePriceNotice.value = ''
  })
})
