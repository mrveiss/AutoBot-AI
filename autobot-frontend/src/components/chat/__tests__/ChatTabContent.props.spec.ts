// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// #23149: the chat's old noVNC URL chain is gone; the noVNC tab takes its host from HostSelector (#715).

import { describe, it, expect } from 'vitest'
import ChatTabContent from '../ChatTabContent.vue'

describe('ChatTabContent props (#23149)', () => {
  it('asks its parent for no noVNC URL', () => {
    const { props } = ChatTabContent as unknown as { props: Record<string, unknown> }
    expect(Object.keys(props).sort()).toEqual(['activeTab', 'currentSessionId'])
  })
})
