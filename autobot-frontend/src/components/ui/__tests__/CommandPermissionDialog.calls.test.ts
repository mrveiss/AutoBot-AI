// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The dialog shows every call an approval covers, not only the first (#23376, #23591).
import { describe, it, expect, vi } from 'vitest'
import { mount } from '@vue/test-utils'
import { ref } from 'vue'

vi.mock('@/composables/useCommandPermissions', () => ({
  useCommandPermissions: () => ({
    isProcessing: ref(false),
    error: ref(null),
    errorApprove: ref(null),
    errorComment: ref(null),
    approveOrDeny: vi.fn(),
    postComment: vi.fn(),
  }),
}))
vi.mock('@/composables/useModal', () => ({ useModal: () => ({ isOpen: ref(true) }) }))
vi.mock('vue-i18n', () => ({ useI18n: () => ({ t: (k: string) => `t:${k}` }) }))

import CommandPermissionDialog from '../CommandPermissionDialog.vue'
import type { ApprovalCall } from '@/utils/approvalCalls'

const items = (calls: ApprovalCall[]) => {
  const wrapper = mount(CommandPermissionDialog, {
    props: { show: true, command: 'ls -la', terminalSessionId: 's1', calls },
    global: { stubs: { StatusBadge: true, Icon: true, teleport: true } },
  })
  return { wrapper, lines: wrapper.findAll('[data-testid="dialog-approval-calls"] li').map((li) => li.text()) }
}

describe('CommandPermissionDialog calls', () => {
  it('lists each call with its tool and params, and how many there are', () => {
    const { wrapper, lines } = items([
      { tool: 'execute_command', params: { command: 'ls -la' } },
      { tool: 'browser_click', params: { role: 'button', name: 'Save' } },
      { tool: ' ' },
    ])
    expect(lines).toEqual([
      'execute_command {"command":"ls -la"}',
      'browser_click {"role":"button","name":"Save"}',
      't:chat.approval.unnamedTool',
    ])
    expect(wrapper.text()).toContain('(3)')
  })

  it('shows the command itself when there is no more than one call', () => {
    for (const calls of [[], [{ tool: 'execute_command', params: { command: 'ls -la' } }]]) {
      const { wrapper, lines } = items(calls)
      expect(lines).toEqual([])
      expect(wrapper.find('code.command').text()).toBe('ls -la')
    }
  })
})
