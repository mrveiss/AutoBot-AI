// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// GH#10531/#10532/#10534: shared source of a company's "people" for the
// assignee / reviewer / handoff pickers — AI agents (org chart) and human
// members. Agents expose `id` = AgentOrgNode UUID PK (the assignment keyspace,
// #10032), NOT the logical slug.
import { computed, ref } from 'vue'
import { useApiClient } from '@/plugins/api'
import { isMembersEnvelope, type MembersResponse } from '@/composables/llc/useCompanyMembers'
import { agentLabelMap, agentOptionText, type LabelledAgent } from '@/composables/llc/agentLabels'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('useCompanyPeople')

// `id` is the AgentOrgNode UUID PK — assignee_agent_id / target_agent_id. The shape is the one
// `agentLabelMap` labels, so a picker carries the server's can_run verdict (#20507) to its options.
export type AgentOption = LabelledAgent
export interface HumanOption {
  user_id: string
  name: string
  role: string
}

/**
 * Members who are still members but can no longer be given work (#13956) —
 * deactivated, or soft-deleted while their membership row remains.
 *
 * Reported separately rather than dropped on the floor. These pickers choose an
 * assignment *target*, so an inactive person must not be selectable; but a
 * surface that shows a shorter list with no explanation invites the reading
 * that those people are gone from the company, which is a different claim. A
 * picker can state the count; the org chart still shows the people themselves.
 */
export interface InactiveMember {
  user_id: string
  name: string
}

interface OrgNode {
  node_id: string
  name: string
  title?: string | null
  adapter_type?: string | null
  can_run?: boolean | null
  cannot_run_reason?: string | null
  is_human: boolean
  children?: OrgNode[]
}

function agentOption(n: OrgNode): AgentOption {
  return {
    id: n.node_id,
    name: n.name,
    title: n.title,
    adapter_type: n.adapter_type,
    can_run: n.can_run,
    cannot_run_reason: n.cannot_run_reason,
  }
}

function flattenAgents(nodes: OrgNode[], out: AgentOption[]): void {
  for (const n of nodes) {
    if (!n.is_human) out.push(agentOption(n))
    if (n.children?.length) flattenAgents(n.children, out)
  }
}

export function useCompanyPeople(companyId: string) {
  const agents = ref<AgentOption[]>([])
  const humans = ref<HumanOption[]>([])
  const agentLabels = computed(() => agentLabelMap(agents.value))
  // #20507: the option text for an agent -- disambiguated among its peers, marked when it cannot run.
  const optionText = (a: AgentOption, cannotRunText: string) => agentOptionText(a, agentLabels.value, cannotRunText)
  const inactiveHumans = ref<InactiveMember[]>([])
  const isLoading = ref(false)
  // #20542: the server's verdict on the owner/admin writes, read off the members response this load already makes.
  const viewerCanManage = ref(false)
  // #15945: an empty list after a failed load is not an empty company; a picker must tell them apart.
  const loadFailed = ref(false)

  // Of overlapping loads only the newest writes, so an older answer cannot leave `loadFailed` or its rows behind.
  let loadSeq = 0

  /** One request of the load: a failure costs its own half only, and marks the load failed. */
  async function part(mine: number, read: () => Promise<() => void>): Promise<void> {
    try {
      const apply = await read()
      if (mine === loadSeq) apply()
    } catch (err) {
      logger.error('Failed to load company people', err)
      if (mine === loadSeq) loadFailed.value = true
    }
  }

  async function readAgents(): Promise<() => void> {
    const org = await useApiClient().get<{ nodes: OrgNode[] }>(`/api/llc/companies/${companyId}/org-chart`)
    const flat: AgentOption[] = []
    flattenAgents(org?.nodes ?? [], flat)
    return () => {
      agents.value = flat
    }
  }

  async function readMembers(): Promise<() => void> {
    const members = await useApiClient().get<MembersResponse>(`/api/llc/companies/${companyId}/members`)
    // #21096: a reply without the envelope (a legacy array) is a failed load, not an empty company.
    if (!isMembersEnvelope(members)) throw new Error('members response is not the envelope')
    return () => applyMembers(members)
  }

  function applyMembers(members: MembersResponse): void {
    // #14939: `display_name` is never null -- `list_members` resolves the whole ladder server-side.
    // #21096: the verdict is the response's own, so a company with no rows still carries it.
    const rows = members.members
    viewerCanManage.value = members.viewer_can_manage === true
    // `is_active !== false` rather than a truthy test: a server that predates
    // this field omits it, and treating "absent" as inactive would empty
    // every picker during a rolling update.
    humans.value = rows
      .filter((m) => m.is_active !== false)
      .map((m) => ({
        user_id: m.user_id,
        name: m.display_name,
        role: m.role,
      }))
    inactiveHumans.value = rows
      .filter((m) => m.is_active === false)
      .map((m) => ({ user_id: m.user_id, name: m.display_name }))
  }

  async function load(): Promise<void> {
    const mine = ++loadSeq
    isLoading.value = true
    loadFailed.value = false
    // A failed half must not keep an earlier load's answer.
    agents.value = []
    humans.value = []
    inactiveHumans.value = []
    viewerCanManage.value = false
    await Promise.all([part(mine, readAgents), part(mine, readMembers)])
    if (mine === loadSeq) isLoading.value = false
  }

  return { agents, optionText, humans, inactiveHumans, viewerCanManage, isLoading, loadFailed, load }
}
