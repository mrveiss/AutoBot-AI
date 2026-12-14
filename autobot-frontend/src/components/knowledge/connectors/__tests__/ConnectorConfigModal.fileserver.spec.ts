// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Tests for the file-server pattern fields in ConnectorConfigModal (#22442).
 *
 * An empty include/exclude field means "use the defaults" and `**` means "all files"; the
 * field hints say so. The modal still sends `[]` for an empty field: the connector treats an
 * empty list as unset, so no payload change is needed.
 */
import { describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'

import type { App } from 'vue'
import ConnectorConfigModal from '../ConnectorConfigModal.vue'

vi.mock('@/models/repositories/KnowledgeRepository', () => ({
  knowledgeRepository: {
    createConnector: vi.fn(),
    updateConnector: vi.fn(),
    testConnector: vi.fn()
  }
}))

vi.mock('vue-i18n', () => ({
  useI18n: () => ({ t: (k: string) => k })
}))

function mountModal() {
  return mount(ConnectorConfigModal, {
    props: { modelValue: true, editConnector: null },
    global: {
      mocks: { $t: (k: string) => k },
      stubs: {
        ConnectorOAuthButton: { template: '<button class="oauth-stub">Connect</button>' },
        BaseModal: { template: '<div><slot /><slot name="actions" /></div>' },
        BaseButton: { template: '<button><slot /></button>' }
      },
      plugins: [
        {
          install(app: App) {
            app.config.globalProperties.$t = (k: string) => k
          }
        }
      ]
    }
  })
}

describe('ConnectorConfigModal file-server patterns (#22442)', () => {
  it('hints that an empty field means the defaults and ** means all files', async () => {
    const wrapper = mountModal()
    const card = wrapper
      .findAll('.type-card')
      .find(c => c.text().includes('knowledge.connectors.config.typeFileServer'))!
    await card.trigger('click')
    await flushPromises()

    expect(wrapper.find('#fs-include-hint').text()).toBe('knowledge.connectors.config.includePatternsHint')
    expect(wrapper.find('#fs-exclude-hint').text()).toBe('knowledge.connectors.config.excludePatternsHint')
  })
})
