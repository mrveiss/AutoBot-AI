// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** #24495: the Secrets form names the raw VNC port and the web (noVNC) port as two fields. */
import { describe, it, expect } from 'vitest'
import { mount } from '@vue/test-utils'
import { createI18n } from 'vue-i18n'
import en from '@/i18n/locales/en.json'
import { getConfig } from '@/config/ssot-config'
import HostVncFields from '../HostVncFields.vue'

const words = en.security.secretsManager

const mountFields = (props: { vncPort: number | null; webPort: number | null }) =>
  mount(HostVncFields, {
    props: { password: '', ...props },
    global: { plugins: [createI18n({ legacy: false, locale: 'en', messages: { en } })] },
  })

describe('HostVncFields', () => {
  it('names each port and says which part uses it', () => {
    const wrapper = mountFields({ vncPort: 5911, webPort: null })
    const raw = wrapper.get('[data-testid="host-vnc-port"]')
    const web = wrapper.get('[data-testid="host-web-port"]')
    expect(raw.text()).toContain(words.vncPort)
    expect(raw.text()).toContain(words.vncPortHint)
    expect(web.text()).toContain(words.vncWebPort)
    expect(web.get('input').attributes('placeholder')).toBe(String(getConfig().vnc.desktop.port))
  })

  it('emits a number for a typed port and null for an emptied one', async () => {
    const wrapper = mountFields({ vncPort: 5911, webPort: 6190 })
    const web = wrapper.get('[data-testid="host-web-port"] input')
    await web.setValue('6191')
    await web.setValue('')
    expect(wrapper.emitted('update:webPort')).toEqual([[6191], [null]])
  })

  it('says so under a port that is out of range', () => {
    const wrapper = mountFields({ vncPort: 70000, webPort: 6190 })
    expect(wrapper.get('[data-testid="host-vnc-port"] [role="alert"]').text()).toContain('65535')
    expect(wrapper.find('[data-testid="host-web-port"] [role="alert"]').exists()).toBe(false)
  })
})
