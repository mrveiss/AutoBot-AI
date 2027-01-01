// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * What every chat Desktop request names besides the host, decided in one place: the chat, for a host that
 * belongs to one (#22312), and the desktop node the viewer is connected to (#22311).
 * A general /secrets host adds nothing.
 */

import { ref } from 'vue'
import { DESKTOP_VM_HOST_ID } from '@/config/vnc-client'
import { useChatStore } from '@/stores/useChatStore'
import type { SelectorHost } from '@/composables/useHostSelector'

export function useDesktopScope(host: () => SelectorHost | null | undefined) {
  const chatStore = useChatStore()
  // Set from the server's answer when the viewer connects, and kept until it connects again.
  const viewerNodeId = ref<string | null>(null)

  /** The query parameters of a request about the shown host. */
  function scope(): Record<string, string> {
    const shown = host()
    const params: Record<string, string> = {}
    if (shown?.chatId && chatStore.currentSessionId) params.chat_id = chatStore.currentSessionId
    if (shown?.id === DESKTOP_VM_HOST_ID && viewerNodeId.value) params.node_id = viewerNodeId.value
    return params
  }

  /** `path` with {@link scope} appended to its query. */
  function scoped(path: string): string {
    const query = new URLSearchParams(scope()).toString()
    return query ? `${path}${path.includes('?') ? '&' : '?'}${query}` : path
  }

  return { viewerNodeId, scope, scoped }
}
