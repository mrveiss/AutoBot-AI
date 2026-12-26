<template>
  <div class="flex flex-col gap-3">
    <h3 class="m-0">{{ $t('workflow.versions.title') }}</h3>

    <label for="vh-workflow-select">{{ $t('workflow.versions.selectWorkflow') }}</label>
    <select
      id="vh-workflow-select"
      ref="selectEl"
      class="p-2"
      :value="workflowId"
      @change="selectWorkflow(($event.target as HTMLSelectElement).value)"
    >
      <option value="">{{ $t('workflow.versions.chooseWorkflow') }}</option>
      <option v-for="wf in workflows" :key="wf.workflow_id" :value="wf.workflow_id">
        {{ wf.name }} ({{ wf.workflow_id.slice(0, 8) }})
      </option>
    </select>

    <div v-if="errorKey" class="text-autobot-error" role="alert">{{ $t(errorKey) }}</div>
    <p class="sr-only" role="status" aria-live="polite" data-test="restore-status">{{ statusMessage }}</p>
    <div v-if="reloadFailed" class="flex items-center gap-3">
      <p class="text-autobot-text-secondary m-0" data-test="restore-reload-failed">{{ statusMessage }}</p>
      <button type="button" class="px-3 py-1" data-test="reload-history" :disabled="loading" @click="reloadHistory">
        {{ $t('workflow.versions.reloadHistory') }}
      </button>
    </div>
    <LoadingSpinner v-if="loading" size="sm" :label="$t('workflow.versions.loading')" />
    <EmptyState
      v-else-if="workflowId && !errorKey && !reloadFailed && versions.length === 0"
      compact
      :description="$t('workflow.versions.empty')"
    />
    <p v-if="canRestore && versions.length && !restorable" id="vh-restore-hint" class="text-autobot-text-secondary" data-test="restore-hint">
      {{ $t('workflow.versions.restoreBlocked') }}
    </p>

    <ul v-if="versions.length" class="list-none p-0 m-0">
      <li v-for="v in versions" :key="v.version" data-test="version-row" class="flex items-center gap-3">
        <input
          type="checkbox"
          :checked="picked.includes(v.version)"
          :aria-label="$t('workflow.versions.pick', { version: v.version })"
          @change="togglePick(v.version)"
        />
        <span>{{ $t('workflow.versions.versionLabel', { version: v.version }) }}</span>
        <time class="text-autobot-text-secondary" :datetime="v.created_at">{{ formatDateTime(v.created_at) || v.created_at }}</time>
        <span class="flex-1">{{ noteText(v.notes) }}</span>
        <button
          v-if="canRestore"
          type="button"
          class="px-3 py-1"
          :disabled="busy || !restorable"
          :aria-describedby="restorable ? undefined : 'vh-restore-hint'"
          :title="restorable ? undefined : $t('workflow.versions.restoreBlocked')"
          @click="restore(v.version)"
        >
          {{ $t('workflow.versions.restore') }}
        </button>
      </li>
    </ul>

    <button
      v-if="versions.length < total"
      type="button"
      class="px-3 py-1"
      data-test="load-more"
      :disabled="loading"
      @click="loadMore"
    >
      {{ $t('workflow.versions.loadMore', { shown: versions.length, total }) }}
    </button>

    <button v-if="versions.length" type="button" class="px-3 py-1" :disabled="picked.length !== 2 || busy" @click="compare">
      {{ $t('workflow.versions.compare') }}
    </button>
    <p v-if="versions.length && picked.length !== 2" class="text-autobot-text-secondary">{{ $t('workflow.versions.pickTwo') }}</p>

    <div v-if="diff" data-test="diff">
      <h4>{{ $t('workflow.versions.diffTitle', { from: diff.from_version, to: diff.to_version }) }}</h4>
      <p v-if="noChanges" class="text-autobot-text-secondary">{{ $t('workflow.versions.noChanges') }}</p>
      <template v-for="kind in STEP_KINDS" :key="kind">
        <div v-if="diff[kind].length" :data-test="kind">
          <strong>{{ $t(`workflow.versions.${kind}`) }} ({{ diff[kind].length }})</strong>
          <ul>
            <li v-for="(step, i) in diff[kind]" :key="i">
              {{ stepLabel(step) }}
              <span v-if="kind === 'modified' && stepFields(step)" class="text-autobot-text-secondary">
                ({{ $t('workflow.versions.stepFieldsChanged', { fields: stepFields(step) }) }})
              </span>
            </li>
          </ul>
        </div>
      </template>
      <div v-if="changedFieldNames.length" data-test="changed-fields">
        <strong>{{ $t('workflow.versions.changedFields') }}</strong>
        <ul>
          <li v-for="name in changedFieldNames" :key="name">{{ fieldLabel(name) }}</li>
        </ul>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { EmptyState, formatDateTime } from '@autobot/ui'
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue'
import { useUserStore } from '@/stores/useUserStore'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import { useWorkflowVersions } from '@/composables/useWorkflowVersions'

defineProps<{ workflows: Array<{ workflow_id: string; name: string }> }>()
const emit = defineEmits<{ (e: 'restored', payload: { workflowId: string; version: number }): void }>()

const STEP_KINDS = ['added', 'removed', 'modified'] as const

const { t, te } = useI18n()
const { confirm } = useConfirmDialog()
const userStore = useUserStore()
const { versions, total, restorable, diff, loading, busy, errorKey, loadVersions, loadDiff, restoreVersion, reset } =
  useWorkflowVersions()

/** Restore carries shell commands, so the backend needs an administrator (409/403 stay the backstop). */
const canRestore = computed(() => userStore.isAdmin)
const workflowId = ref('')
const statusMessage = ref('')
const reloadFailed = ref(false)
const selectEl = ref<HTMLSelectElement | null>(null)
const picked = ref<number[]>([])

const changedFieldNames = computed(() => Object.keys(diff.value?.changed_fields ?? {}))
const noChanges = computed(
  () => !!diff.value && STEP_KINDS.every((k) => diff.value![k].length === 0) && changedFieldNames.value.length === 0,
)

function stepFields(step: Record<string, unknown>): string {
  return Object.keys((step.changed_fields as Record<string, unknown> | undefined) ?? {})
    .map(fieldLabel)
    .join(', ')
}

/** A definition field's translated label; a key the UI does not know yet is shown as it is. */
function fieldLabel(key: string): string {
  const path = `workflow.versions.fields.${key}`
  return te(path) ? t(path) : key
}

/** Notes the backend writes itself are translated; a note a person typed is shown as written. */
function noteText(note: string): string {
  if (!note) return t('workflow.versions.noNotes')
  if (note === 'initial version') return t('workflow.versions.notes.initial')
  if (note === 'notification config updated') return t('workflow.versions.notes.notificationUpdated')
  const restored = /^restored from version (\d+)$/.exec(note)
  return restored ? t('workflow.versions.notes.restoredFrom', { version: restored[1] }) : note
}

function stepLabel(step: Record<string, unknown>): string {
  const label = step.description ?? step.command ?? step.step_id
  return typeof label === 'string' ? label : JSON.stringify(step)
}

async function selectWorkflow(id: string): Promise<void> {
  workflowId.value = id
  picked.value = []
  statusMessage.value = ''
  reloadFailed.value = false
  reset()
  if (id) await loadVersions(id)
}

function togglePick(version: number): void {
  const at = picked.value.indexOf(version)
  if (at >= 0) picked.value.splice(at, 1)
  else picked.value = [...picked.value, version].slice(-2)
}

async function loadMore(): Promise<void> {
  await loadVersions(workflowId.value, versions.value.length)
}

async function compare(): Promise<void> {
  const [from, to] = [...picked.value].sort((a, b) => a - b)
  await loadDiff(workflowId.value, from, to)
}

// The restore itself succeeded; if only the history refresh failed, say so instead of the generic request error.
async function announceRestore(id: string, created: number): Promise<void> {
  const loaded = await loadVersions(id)
  if (workflowId.value !== id) return // selection changed while reloading: leave the new panel alone
  if (loaded) {
    statusMessage.value = t('workflow.versions.restored', { version: created })
    return
  }
  reset()
  reloadFailed.value = true
  statusMessage.value = t('workflow.versions.restoredReloadFailed', { version: created })
}

async function reloadHistory(): Promise<void> {
  if (!(await loadVersions(workflowId.value))) return
  reloadFailed.value = false
  statusMessage.value = ''
}

async function restore(version: number): Promise<void> {
  const ok = await confirm({
    title: t('workflow.versions.restoreTitle'),
    message: t('workflow.versions.restoreConfirm', { version }),
  })
  if (!ok) return
  const id = workflowId.value
  statusMessage.value = ''
  reloadFailed.value = false
  const created = await restoreVersion(id, version)
  if (created === null) return
  emit('restored', { workflowId: id, version: created })
  if (workflowId.value !== id) return // another workflow was selected meanwhile: its panel is not ours to refresh
  await announceRestore(id, created)
  if (workflowId.value !== id) return
  await nextTick()
  selectEl.value?.focus() // the restored row is gone from under the button; keep focus in the panel
}
</script>
