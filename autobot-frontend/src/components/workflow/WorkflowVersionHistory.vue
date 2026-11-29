<template>
  <div class="version-history">
    <h3 class="vh-title">{{ $t('workflow.versions.title') }}</h3>

    <label class="vh-label" for="vh-workflow-select">{{ $t('workflow.versions.selectWorkflow') }}</label>
    <select
      id="vh-workflow-select"
      ref="selectEl"
      class="vh-input"
      :value="workflowId"
      @change="selectWorkflow(($event.target as HTMLSelectElement).value)"
    >
      <option value="">{{ $t('workflow.versions.chooseWorkflow') }}</option>
      <option v-for="wf in workflows" :key="wf.workflow_id" :value="wf.workflow_id">
        {{ wf.name }} ({{ wf.workflow_id.slice(0, 8) }})
      </option>
    </select>

    <div v-if="errorKey" class="vh-error" role="alert">{{ $t(errorKey) }}</div>
    <p class="vh-sr-only" role="status" aria-live="polite" data-test="restore-status">{{ statusMessage }}</p>
    <LoadingSpinner v-if="loading" size="sm" :label="$t('workflow.versions.loading')" />
    <EmptyState
      v-else-if="workflowId && !errorKey && versions.length === 0"
      compact
      :description="$t('workflow.versions.empty')"
    />
    <p v-if="canRestore && versions.length && !restorable" id="vh-restore-hint" class="vh-muted" data-test="restore-hint">
      {{ $t('workflow.versions.restoreBlocked') }}
    </p>

    <ul v-if="versions.length" class="vh-list">
      <li v-for="v in versions" :key="v.version" class="vh-row">
        <input
          type="checkbox"
          :checked="picked.includes(v.version)"
          :aria-label="$t('workflow.versions.pick', { version: v.version })"
          @change="togglePick(v.version)"
        />
        <span class="vh-version">{{ $t('workflow.versions.versionLabel', { version: v.version }) }}</span>
        <time class="vh-muted" :datetime="v.created_at">{{ formatTime(v.created_at) }}</time>
        <span class="vh-notes">{{ v.notes || $t('workflow.versions.noNotes') }}</span>
        <button
          v-if="canRestore"
          type="button"
          class="vh-btn"
          :disabled="busy || !restorable"
          :aria-describedby="restorable ? undefined : 'vh-restore-hint'"
          :title="restorable ? undefined : $t('workflow.versions.restoreBlocked')"
          @click="restore(v.version)"
        >
          {{ $t('workflow.versions.restore') }}
        </button>
      </li>
    </ul>

    <button v-if="versions.length" type="button" class="vh-btn" :disabled="picked.length !== 2 || busy" @click="compare">
      {{ $t('workflow.versions.compare') }}
    </button>
    <p v-if="versions.length && picked.length !== 2" class="vh-muted">{{ $t('workflow.versions.pickTwo') }}</p>

    <div v-if="diff" class="vh-diff" data-test="diff">
      <h4>{{ $t('workflow.versions.diffTitle', { from: diff.from_version, to: diff.to_version }) }}</h4>
      <p v-if="noChanges" class="vh-muted">{{ $t('workflow.versions.noChanges') }}</p>
      <template v-for="kind in STEP_KINDS" :key="kind">
        <div v-if="diff[kind].length" :data-test="kind">
          <strong>{{ $t(`workflow.versions.${kind}`) }} ({{ diff[kind].length }})</strong>
          <ul>
            <li v-for="(step, i) in diff[kind]" :key="i">
              {{ stepLabel(step) }}
              <span v-if="kind === 'modified' && stepFields(step)" class="vh-muted">
                ({{ $t('workflow.versions.stepFieldsChanged', { fields: stepFields(step) }) }})
              </span>
            </li>
          </ul>
        </div>
      </template>
      <div v-if="changedFieldNames.length" data-test="changed-fields">
        <strong>{{ $t('workflow.versions.changedFields') }}</strong>
        <ul>
          <li v-for="name in changedFieldNames" :key="name">{{ name }}</li>
        </ul>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { EmptyState } from '@autobot/ui'
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue'
import { useUserStore } from '@/stores/useUserStore'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useWorkflowVersions } from '@/composables/useWorkflowVersions'

defineProps<{ workflows: Array<{ workflow_id: string; name: string }> }>()
const emit = defineEmits<{ (e: 'restored', payload: { workflowId: string; version: number }): void }>()

const STEP_KINDS = ['added', 'removed', 'modified'] as const

const { t } = useI18n()
const { confirm } = useConfirmDialog()
const userStore = useUserStore()
const { versions, restorable, diff, loading, busy, errorKey, loadVersions, loadDiff, restoreVersion, reset } =
  useWorkflowVersions()

/** Restore carries shell commands, so the backend needs an administrator (409/403 stay the backstop). */
const canRestore = computed(() => userStore.isAdmin)
const workflowId = ref('')
const statusMessage = ref('')
const selectEl = ref<HTMLSelectElement | null>(null)
const picked = ref<number[]>([])

const changedFieldNames = computed(() => Object.keys(diff.value?.changed_fields ?? {}))
const noChanges = computed(
  () => !!diff.value && STEP_KINDS.every((k) => diff.value![k].length === 0) && changedFieldNames.value.length === 0,
)

function formatTime(iso: string): string {
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? iso : d.toLocaleString()
}

function stepFields(step: Record<string, unknown>): string {
  return Object.keys((step.changed_fields as Record<string, unknown> | undefined) ?? {}).join(', ')
}

function stepLabel(step: Record<string, unknown>): string {
  const label = step.description ?? step.command ?? step.step_id
  return typeof label === 'string' ? label : JSON.stringify(step)
}

async function selectWorkflow(id: string): Promise<void> {
  workflowId.value = id
  picked.value = []
  statusMessage.value = ''
  reset()
  if (id) await loadVersions(id)
}

function togglePick(version: number): void {
  const at = picked.value.indexOf(version)
  if (at >= 0) picked.value.splice(at, 1)
  else picked.value = [...picked.value, version].slice(-2)
}

async function compare(): Promise<void> {
  const [from, to] = [...picked.value].sort((a, b) => a - b)
  await loadDiff(workflowId.value, from, to)
}

async function restore(version: number): Promise<void> {
  const ok = await confirm({
    title: t('workflow.versions.restoreTitle'),
    message: t('workflow.versions.restoreConfirm', { version }),
  })
  if (!ok) return
  const id = workflowId.value
  statusMessage.value = ''
  const created = await restoreVersion(id, version)
  if (created === null) return
  emit('restored', { workflowId: id, version: created })
  await loadVersions(id)
  statusMessage.value = t('workflow.versions.restored', { version: created })
  await nextTick()
  selectEl.value?.focus() // the restored row is gone from under the button; keep focus in the panel
}
</script>

<style scoped>
.version-history { display: flex; flex-direction: column; gap: var(--spacing-3, 0.75rem); }
.vh-row { display: flex; align-items: center; gap: var(--spacing-3, 0.75rem); }
.vh-list { list-style: none; padding: 0; margin: 0; }
.vh-notes { flex: 1; }
.vh-muted { color: var(--text-secondary); }
.vh-error { color: var(--color-error, var(--text-danger)); }
.vh-input { padding: var(--spacing-2, 0.5rem); }
.vh-sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
.vh-btn { padding: var(--spacing-1, 0.25rem) var(--spacing-3, 0.75rem); }
</style>
