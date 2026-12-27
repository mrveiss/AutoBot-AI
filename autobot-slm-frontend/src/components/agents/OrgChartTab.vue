<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss
/**
 * Agent Org Chart Tab (#1405)
 *
 * Tree visualization of agent hierarchy with delegation controls.
 *
 * #13079: reaches the autobot backend through `useAutobotApi`, the SLM app's
 * single client for that backend, instead of a private `fetch` that sent only
 * `Bearer ${authStore.token}` (no `autobot_access_token` fallback, no 401
 * cleanup, no timeout).
 */

import { formatFleetDateTime } from '@/composables/useTimezone'
import { useI18n } from 'vue-i18n'
import { computed, onMounted, ref } from 'vue'
import {
  useAutobotApi,
  autobotApiErrorMessage,
  type AgentActivitySummary,
  type AgentDelegation,
  type AgentDirectReport,
  type AgentOrgNode,
} from '@/composables/useAutobotApi'
import { BaseFormField, BaseButton, BaseBadge, BaseTree } from '@autobot/ui'
import OrgTreeNode, { roleText, roleVariant } from './OrgTreeNode.vue'

const { t, te } = useI18n()
const api = useAutobotApi()
const tree = ref<AgentOrgNode[]>([])
const expandedIds = ref(new Set<string>())
const selectedId = computed(() => selectedNode.value?.agent_id ?? null)
const loading = ref(true)
const error = ref<string | null>(null)
const selectedNode = ref<AgentOrgNode | null>(null)
const directReports = ref<AgentDirectReport[]>([])
const activity = ref<AgentActivitySummary | null>(null)
const delegations = ref<AgentDelegation[]>([])
const showDelegateForm = ref(false)
const delegateForm = ref({ assignee_id: '', task_description: '' })
const delegateError = ref<string | null>(null)

const nodeKey = (node: AgentOrgNode): string => node.agent_id
const nodeName = (node: AgentOrgNode): string => node.name
const nodeChildren = (node: AgentOrgNode): AgentOrgNode[] => node.children

// The chart opens fully expanded: every agent id is in the expanded set (the user may still collapse).
function collectIds(nodes: AgentOrgNode[]): Set<string> {
  const ids = new Set<string>()
  const walk = (list: AgentOrgNode[]): void => {
    for (const node of list) {
      ids.add(node.agent_id)
      walk(node.children)
    }
  }
  walk(nodes)
  return ids
}

// Every agent starts expanded; a refetch opens only agents it has not seen, so a collapsed branch stays collapsed,
// and ids that left the tree are dropped from both sets.
const knownIds = new Set<string>()
function openNewNodes(ids: Set<string>): void {
  const next = new Set([...expandedIds.value].filter((id) => ids.has(id)))
  for (const id of ids) if (!knownIds.has(id)) next.add(id)
  knownIds.clear()
  ids.forEach((id) => knownIds.add(id))
  expandedIds.value = next
}

async function fetchTree() {
  loading.value = true
  error.value = null
  try {
    tree.value = await api.getAgentOrgTree()
    openNewNodes(collectIds(tree.value))
  } catch (err) {
    error.value = autobotApiErrorMessage(err, t('agents.orgChartTab.loadFailed'))
  } finally {
    loading.value = false
  }
}

async function selectNode(node: AgentOrgNode) {
  selectedNode.value = node
  showDelegateForm.value = false
  delegateError.value = null
  // `allSettled`, not `all`: the raw `fetch` this replaced never rejected on a
  // non-2xx, so one failing panel left the other two populated. Keep that
  // per-panel degradation rather than blanking the whole detail pane.
  const [reports, summary, recent] = await Promise.allSettled([
    api.getAgentDirectReports(node.agent_id),
    api.getAgentActivity(node.agent_id),
    api.getAgentDelegations(node.agent_id, { role: 'delegator', limit: 10 }),
  ])
  directReports.value = reports.status === 'fulfilled' ? reports.value : []
  activity.value = summary.status === 'fulfilled' ? summary.value : null
  delegations.value = recent.status === 'fulfilled' ? recent.value : []
}

async function submitDelegation() {
  if (!selectedNode.value) return
  delegateError.value = null
  try {
    await api.delegateAgentTask(selectedNode.value.agent_id, delegateForm.value)
    delegateForm.value = { assignee_id: '', task_description: '' }
    showDelegateForm.value = false
    await selectNode(selectedNode.value)
  } catch (err) {
    delegateError.value = autobotApiErrorMessage(err, t('agents.orgChartTab.delegationFailed'))
  }
}

function statusBadgeClass(status: string): string {
  const map: Record<string, string> = {
    pending: 'badge-gray',
    accepted: 'badge-blue',
    in_progress: 'badge-blue',
    completed: 'badge-green',
    failed: 'badge-red',
    escalated: 'badge-orange',
  }
  return map[status] || 'badge-gray'
}

onMounted(fetchTree)
</script>

<template>
  <div class="org-chart-tab">
    <div v-if="error" class="error-banner">
      {{ error }}
      <button @click="error = null">{{ $t('agents.orgChartTab.dismiss') }}</button>
    </div>

    <div v-if="loading" class="loading">{{ $t('agents.orgChartTab.loadingOrgTree') }}</div>

    <div v-else class="org-layout">
      <!-- Tree panel -->
      <div class="tree-panel">
        <h3>{{ $t('agents.orgChartTab.agentHierarchy') }}</h3>
        <div v-if="tree.length === 0" class="empty-state">
          {{ $t('agents.orgChartTab.noAgentsRegisteredIn') }}
        </div>
        <BaseTree
          v-else
          v-model:expanded="expandedIds"
          :selected="selectedId"
          :items="tree"
          :label="$t('agents.orgChartTab.agentHierarchy')"
          :get-key="nodeKey"
          :get-label="nodeName"
          :get-children="nodeChildren"
          class="tree-list"
          @activate="selectNode($event)"
        >
          <template #node="{ item }"><OrgTreeNode :node="item" /></template>
        </BaseTree>
      </div>

      <!-- Detail panel -->
      <div v-if="selectedNode" class="detail-panel">
        <div class="detail-header">
          <h3>{{ selectedNode.name }}</h3>
          <BaseBadge :variant="roleVariant(selectedNode.org_role)" size="xs" :rounded="false">{{
            roleText(t, te, selectedNode.org_role)
          }}</BaseBadge>
        </div>
        <p v-if="selectedNode.title" class="agent-title">{{ selectedNode.title }}</p>
        <p v-if="selectedNode.capabilities" class="capabilities">
          {{ selectedNode.capabilities }}
        </p>

        <div v-if="activity" class="activity-summary">
          <h4>{{ $t('agents.orgChartTab.delegationActivity') }}</h4>
          <div class="activity-grid">
            <div class="activity-stat">
              <span class="stat-value">{{ activity.total_delegated }}</span>
              <span class="stat-label">{{ $t('agents.orgChartTab.total') }}</span>
            </div>
            <div
              v-for="(count, status) in activity.by_status"
              :key="status"
              class="activity-stat"
            >
              <span class="stat-value">{{ count }}</span>
              <span class="stat-label">{{ status }}</span>
            </div>
          </div>
        </div>

        <div v-if="directReports.length" class="direct-reports">
          <h4>{{ $t('agents.orgChartTab.directReportsCount', { count: directReports.length }) }}</h4>
          <ul>
            <li v-for="r in directReports" :key="r.agent_id">
              <BaseBadge :variant="roleVariant(r.org_role)" size="xs" :rounded="false">{{
                roleText(t, te, r.org_role)
              }}</BaseBadge>
              {{ r.name }}
            </li>
          </ul>
        </div>

        <div v-if="directReports.length" class="delegate-section">
          <BaseButton
            v-if="!showDelegateForm"
            @click="showDelegateForm = true"
          >
            {{ $t('agents.orgChartTab.delegateTask') }}
          </BaseButton>
          <div v-else class="delegate-form">
            <h4>{{ $t('agents.orgChartTab.newDelegation') }}</h4>
            <div v-if="delegateError" class="error-inline">{{ delegateError }}</div>
            <BaseFormField id="delegate-assignee" :label="$t('agents.orgChartTab.assignTo')" v-slot="{ describedBy }">
              <select id="delegate-assignee" v-model="delegateForm.assignee_id" class="delegate-control" :aria-describedby="describedBy">
                <option value="" disabled>{{ $t('agents.orgChartTab.selectReport') }}</option>
                <option
                  v-for="r in directReports"
                  :key="r.agent_id"
                  :value="r.agent_id"
                >
                  {{ r.name }}
                </option>
              </select>
            </BaseFormField>
            <BaseFormField id="delegate-task" :label="$t('agents.orgChartTab.task')" v-slot="{ describedBy }">
              <textarea
                id="delegate-task"
                v-model="delegateForm.task_description"
                class="delegate-control"
                :aria-describedby="describedBy"
                rows="3"
                :placeholder="$t('agents.orgChartTab.describeTheTask')"
              />
            </BaseFormField>
            <div class="form-actions">
              <BaseButton @click="submitDelegation">{{ $t('agents.orgChartTab.submit') }}</BaseButton>
              <BaseButton variant="secondary" @click="showDelegateForm = false">{{ $t('agents.orgChartTab.cancel') }}</BaseButton>
            </div>
          </div>
        </div>

        <div v-if="delegations.length" class="delegations-list">
          <h4>{{ $t('agents.orgChartTab.recentDelegations') }}</h4>
          <div v-for="d in delegations" :key="d.id" class="delegation-item">
            <div class="delegation-header">
              <span :class="['status-badge', statusBadgeClass(d.status)]">{{ d.status }}</span>
              <span class="delegation-assignee">&rarr; {{ d.assignee_id }}</span>
            </div>
            <p class="delegation-desc">{{ d.task_description }}</p>
            <span v-if="d.created_at" class="delegation-time">{{ formatFleetDateTime(d.created_at) }}</span>
          </div>
        </div>
      </div>

      <div v-else class="detail-panel empty-state">
        {{ $t('agents.orgChartTab.selectAnAgentTo') }}
      </div>
    </div>
  </div>
</template>

<style scoped>
.org-layout { display: grid; grid-template-columns: 380px 1fr; gap: var(--spacing-6); }
.tree-panel, .detail-panel { background: var(--bg-secondary); border-radius: var(--radius-xl); box-shadow: 0 1px 3px rgba(0,0,0,0.1); padding: var(--spacing-5); }
.tree-panel h3, .detail-panel h3 { font-size: var(--text-lg); font-weight: 600; margin: 0 0 var(--spacing-4) 0; color: var(--text-primary); }
.tree-list { max-height: 600px; overflow-y: auto; }
.badge-blue { background: var(--info-bg); color: var(--info-fg); }
.badge-green { background: var(--color-success-bg); color: var(--color-success-hover); }
.badge-gray { background: var(--bg-tertiary); color: var(--muted); }
.badge-red { background: var(--color-error-bg); color: var(--color-error-hover); }
.badge-orange { background: var(--color-warning-bg); color: var(--color-warning-hover); }
.agent-title { color: var(--text-secondary); font-size: var(--text-sm); margin: var(--spacing-1) 0 var(--spacing-4); }
.capabilities { font-size: 13px; color: var(--text-secondary); margin-bottom: var(--spacing-4); line-height: 1.5; }
.activity-summary, .direct-reports, .delegate-section, .delegations-list { margin-top: var(--spacing-5); padding-top: var(--spacing-4); border-top: 1px solid var(--border); }
h4 { font-size: var(--text-sm); font-weight: 600; margin: 0 0 var(--spacing-3) 0; color: var(--text-primary); }
.activity-grid { display: flex; gap: var(--spacing-4); flex-wrap: wrap; }
.activity-stat { text-align: center; }
.activity-stat .stat-value { display: block; font-size: var(--text-xl); font-weight: 700; color: var(--primary); }
.activity-stat .stat-label { font-size: 11px; color: var(--text-secondary); text-transform: capitalize; }
.direct-reports ul { list-style: none; padding: 0; margin: 0; }
.direct-reports li { padding: 6px 0; display: flex; align-items: center; gap: var(--spacing-2); font-size: var(--text-sm); }
.delegate-form { background: var(--surface2); border-radius: var(--radius-lg); padding: var(--spacing-4); }
.delegate-control { padding: var(--spacing-2) var(--spacing-3); border: 1px solid var(--border-strong); border-radius: var(--radius-lg); font-size: var(--text-sm); font-family: inherit; }
.form-actions { display: flex; gap: var(--spacing-2); }
.delegation-item { padding: 10px 0; border-bottom: 1px solid var(--bg-tertiary); }
.delegation-header { display: flex; align-items: center; gap: var(--spacing-2); }
.status-badge { font-size: 10px; padding: 2px var(--spacing-2); border-radius: var(--radius-default); font-weight: 600; text-transform: uppercase; }
.delegation-assignee { font-size: 13px; color: var(--text-secondary); }
.delegation-desc { font-size: 13px; margin: var(--spacing-1) 0 2px; color: var(--text-primary); }
.delegation-time { font-size: 11px; color: var(--text-secondary); }
.detail-panel.empty-state { display: flex; align-items: center; justify-content: center; min-height: 400px; color: var(--text-secondary); }
.empty-state { color: var(--text-secondary); text-align: center; padding: var(--spacing-10); }
.error-banner { background: var(--color-error-bg); border: 1px solid var(--color-error); color: var(--color-error-dark); padding: var(--spacing-3) var(--spacing-4); border-radius: var(--radius-lg); margin-bottom: var(--spacing-4); display: flex; justify-content: space-between; align-items: center; }
.error-inline { background: var(--color-error-bg); color: var(--color-error-dark); padding: var(--spacing-2) var(--spacing-3); border-radius: var(--radius-md); font-size: 13px; margin-bottom: var(--spacing-3); }
.loading { text-align: center; color: var(--text-secondary); padding: 60px; }
.detail-header { display: flex; align-items: center; gap: var(--spacing-3); margin-bottom: var(--spacing-2); }
</style>
