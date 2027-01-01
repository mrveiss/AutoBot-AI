// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * Detaching a tool from a role (#14844): ask first when a workflow of the role needs it, when that
 * cannot be ruled out, or when the usage cannot be read. Otherwise detach straight away.
 */
import { nextTick, ref, watch } from 'vue'
import { useLatestRequest } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'

const logger = createLogger('useToolDetach')

type ToolUsage = components['schemas']['ToolUsage']

export interface DetachQuestion {
  roleId: string
  toolName: string
  /** Workflows of the role that would be left short. */
  needs: string[]
  /** Workflows of the role that do not declare all their tools. */
  unchecked: string[]
  /** The usage could not be read, so nothing is known. */
  unreadable: boolean
}

export function useToolDetach(
  companyId: () => string,
  remove: (roleId: string, toolName: string) => unknown,
  /** Moves focus after a confirmed detach: the button that asked is gone by then. */
  settle: () => void = () => {},
) {
  const api = useApiClient()
  const question = ref<DetachQuestion | null>(null)
  const checking = ref(false)
  const latest = useLatestRequest()

  /** The question to ask, or null when no workflow of the role is touched. */
  async function questionFor(company: string, roleId: string, toolName: string): Promise<DetachQuestion | null> {
    const asked = { roleId, toolName, needs: [] as string[], unchecked: [] as string[], unreadable: false }
    try {
      const usage = await api.get<ToolUsage>(`/api/llc/tools/${company}/${encodeURIComponent(toolName)}/usage`)
      if (!Array.isArray(usage?.role_ids)) throw new Error('the usage response has no roles')
      const ofRole = (refs: ToolUsage['required_by']) =>
        (refs ?? []).filter((pair) => pair.role_id === roleId).map((pair) => pair.workflow_id)
      asked.needs = ofRole(usage.required_by)
      asked.unchecked = ofRole(usage.not_measured)
    } catch (err: unknown) {
      logger.warn('Tool usage could not be read before a detach', err)
      return { ...asked, unreadable: true }
    }
    return asked.needs.length || asked.unchecked.length ? asked : null
  }

  async function request(roleId: string, toolName: string): Promise<void> {
    const company = companyId()
    if (!company || checking.value || question.value) return
    checking.value = true
    const mine = latest.begin()
    const found = await questionFor(company, roleId, toolName)
    if (!latest.isCurrent(mine)) return
    checking.value = false
    if (found) question.value = found
    else await remove(roleId, toolName)
  }

  async function confirm(): Promise<void> {
    const asked = question.value
    if (!asked) return
    question.value = null
    await remove(asked.roleId, asked.toolName)
    await nextTick()
    settle()
  }

  function cancel(): void {
    question.value = null
  }

  watch(companyId, () => {
    latest.invalidate()
    checking.value = false
    question.value = null
  })

  return { question, checking, request, confirm, cancel }
}
