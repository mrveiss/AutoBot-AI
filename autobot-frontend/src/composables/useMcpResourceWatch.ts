// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Follows the MCP resource a viewer has open (#24551).
 *
 * `changed` turns true when the server says the resource changed, or that events may be missing.
 * A caller the server does not let subscribe still reads the resource; it is just not followed.
 */
import { onUnmounted, ref } from 'vue'
import { useEventBus } from '@/composables/useEventBus'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useMcpResourceWatch')

export type McpBridge = 'filesystem' | 'git' | 'knowledge'

export function useMcpResourceWatch() {
  const api = useApiClient()
  const { subscribe } = useEventBus()
  const changed = ref(false)
  let current = 0
  let stop: (() => void) | null = null

  // Each address is written out, so the API contract checks can match it to its route.
  // The git and knowledge routes declare no reply model, so what a reply holds is checked where it is read.
  type Reply = Record<string, unknown>
  type Body = { uri: string; session_id: string }
  const subscribeRoute: Record<McpBridge, (body: Body) => Promise<Reply>> = {
    filesystem: (body) => api.call('post', '/api/filesystem/mcp/resources/subscribe', { body }),
    git: (body) => api.call('post', '/api/git/mcp/resources/subscribe', { body }),
    knowledge: (body) => api.call('post', '/api/knowledge/mcp/resources/subscribe', { body }),
  }
  const unsubscribeRoute: Record<McpBridge, (body: Body) => Promise<unknown>> = {
    filesystem: (body) => api.call('post', '/api/filesystem/mcp/resources/unsubscribe', { body }),
    git: (body) => api.call('post', '/api/git/mcp/resources/unsubscribe', { body }),
    knowledge: (body) => api.call('post', '/api/knowledge/mcp/resources/unsubscribe', { body }),
  }

  function release(bridge: McpBridge, body: Body): void {
    unsubscribeRoute[bridge](body).catch((err: unknown) =>
      logger.debug('Unsubscribing a resource failed', err),
    )
  }

  /** Stop following the open resource, if one is followed. */
  function unwatch(): void {
    current++
    stop?.()
    stop = null
    changed.value = false
  }

  /** Follow `uri` instead of whatever was followed before. */
  async function watchResource(bridge: McpBridge, uri: string): Promise<void> {
    unwatch()
    const mine = current
    // One id per watch: ending a former watch of the same resource must not end this one.
    const body = { uri, session_id: crypto.randomUUID() }
    try {
      const reply = await subscribeRoute[bridge](body)
      const channel = reply?.channel
      if (typeof channel !== 'string' || !channel) return
      // The viewer moved on while the reply was on its way, or the server says no notice will come
      // (nothing publishes that resource's changes): end what was started.
      if (mine !== current || reply.notifications === false) return release(bridge, body)
      const mark = () => {
        changed.value = true
      }
      const stopEvents = subscribe(channel, mark, mark)
      stop = () => {
        stopEvents()
        release(bridge, body)
      }
    } catch (err) {
      logger.debug('This resource is not followed', err)
    }
  }

  onUnmounted(unwatch)

  return { changed, watchResource, unwatch }
}
