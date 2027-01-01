// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * The fleet diagnostic tools ToolsView and FleetToolsTab both offer (#15665).
 *
 * FleetToolsTab was extracted from ToolsView by copying its script. Once both
 * rendered the same i18n keys the two copies were token-identical and the SLM
 * duplication gate failed -- the copy was the defect; the shared keys only made
 * it visible. One implementation here; each view adds only what it alone offers.
 */

import { ref, computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { httpErrorText } from '@autobot/ui'
import { useFleetStore } from '@/stores/fleet'
import { slmApiClient } from '@/utils/ApiClient'
import { REMOTE_EXEC_TIMEOUT_MS } from '@/constants/api-timeouts'
import type { components } from '@/types/generated/api'
import { SERVICE_LOG_DEFAULT_LINES } from '@/constants/monitoring'

/**
 * Both command endpoints run over SSH, so they take the long remote-exec budget, not the client's 30s default
 * (#13140). The client adds the base URL, the bearer and the 401 handler. A refusal is the kit's `HttpError`, whose
 * `detail` `runTool` shows.
 */
const REMOTE = { timeout: REMOTE_EXEC_TIMEOUT_MS }

export function useFleetTools() {
  const { t } = useI18n()
  const fleetStore = useFleetStore()

  const activeTool = ref<string | null>(null)
  const loading = ref(false)
  const error = ref<string | null>(null)
  const result = ref<string | null>(null)

  // Tool-specific state
  const selectedNode = ref<string>('')
  const selectedService = ref<string>('')
  const redisCommand = ref<string>('PING')
  const shellCommand = ref<string>('uptime')
  const logLines = ref<number>(SERVICE_LOG_DEFAULT_LINES)

  // Available nodes, and the one selected
  const nodes = computed(() => fleetStore.nodeList)
  const selectedNodeDetails = computed(() => {
    if (!selectedNode.value) return null
    return nodes.value.find((n) => n.node_id === selectedNode.value) || null
  })

  /** Counts runs and tool changes, so an answer that comes after either is dropped. */
  let current = 0

  /** Clear the panel for whatever comes next, and return its number. */
  function startOver(): number {
    error.value = null
    result.value = null
    loading.value = false
    return ++current
  }

  function selectTool(toolId: string): void {
    activeTool.value = toolId
    startOver()
  }

  function closeTool(): void {
    activeTool.value = null
    startOver()
  }

  /** Show `messageKey` and refuse the run when `ok` is false. */
  function requireInput(ok: boolean, messageKey: string): boolean {
    if (!ok) error.value = t(messageKey)
    return ok
  }

  /**
   * Run one tool action: clear the last output, show progress, and put either
   * the result or the failure on screen. A refused request shows the backend's
   * own `detail`, never `HTTP <status>` (#16542); `fallbackKey` is the message
   * for a failure that carries none of its own. An answer that arrives after the
   * operator opened another tool is dropped: the panel is that tool's now.
   */
  async function runTool(task: () => Promise<string>, fallbackKey: string): Promise<void> {
    const run = startOver()
    loading.value = true
    try {
      const answer = await task()
      if (run === current) result.value = answer
    } catch (e) {
      if (run === current) error.value = httpErrorText(e, t(fallbackKey))
    } finally {
      if (run === current) loading.value = false
    }
  }

  async function runRedisCommand(): Promise<void> {
    if (!requireInput(!!redisCommand.value.trim(), 'toolsView.pleaseEnterARedis')) return
    await runTool(async () => {
      // Use the Redis node if available, otherwise the selected node
      const redisNode = nodes.value.find((n) => n.roles?.includes('redis'))
      const targetNode = redisNode || (selectedNode.value ? selectedNodeDetails.value : null)
      if (!targetNode) throw new Error(t('toolsView.runNoNodeSelected'))
      // The backend knows the port and the password Redis is configured with; this page does not (#23853).
      const data = await slmApiClient.call('post', '/api/nodes/{node_id}/redis-command', {
        ...REMOTE,
        path: { node_id: targetNode.node_id },
        body: { command: redisCommand.value },
      })
      // The Redis node answers whichever node is selected, so the output says which one it was.
      const asked = targetNode.hostname || targetNode.node_id
      if (!data.success) throw new Error(`${asked}: ${data.stderr || t('toolsView.redisCommandFailed')}`)
      const output = [data.stdout, data.stderr].filter(Boolean).join('\n')
      return t('toolsView.redisResponse', { output: `${asked}:\n${output || t('toolsView.noOutput')}` })
    }, 'toolsView.redisCommandFailed')
  }

  async function runShellCommand(): Promise<void> {
    if (!requireInput(!!selectedNode.value && !!shellCommand.value.trim(), 'toolsView.pleaseSelectANodeAnd')) return
    await runTool(async () => {
      const data = await slmApiClient.post<components['schemas']['NodeExecResponse']>(
        `/nodes/${selectedNode.value}/exec`,
        { command: shellCommand.value },
        REMOTE,
      )
      if (!data.success) {
        throw new Error([data.stdout, data.stderr].filter(Boolean).join('\n') || t('toolsView.commandExecutionFailed'))
      }
      return t('toolsView.commandOutputResult', {
        output: data.stdout || t('toolsView.noOutput'),
        stderr: data.stderr ? `Stderr:\n${data.stderr}` : '',
      })
    }, 'toolsView.commandExecutionFailed')
  }

  return {
    activeTool,
    loading,
    error,
    result,
    selectedNode,
    selectedService,
    redisCommand,
    shellCommand,
    logLines,
    nodes,
    selectedNodeDetails,
    selectTool,
    closeTool,
    requireInput,
    runTool,
    runRedisCommand,
    runShellCommand,
  }
}
