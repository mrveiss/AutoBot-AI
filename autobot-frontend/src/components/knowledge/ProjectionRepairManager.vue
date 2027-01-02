<script setup lang="ts">
/**
 * ProjectionRepairManager — rebuild what Redis holds about facts from the stored rows (#24338).
 *
 * The route is admin-only and deletes nothing; the report says what was restored and what cannot be.
 * Facts Redis does not hold at all are restored on confirmation.
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, isHttpError } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { useConfirmDialog } from '@/composables/useConfirmDialog'
import type { components } from '@/types/generated/api'

type Report = components['schemas']['ProjectionRepairResponse']

const logger = createLogger('ProjectionRepairManager')
const { t } = useI18n()
const { confirm } = useConfirmDialog()
const ROUTE = '/api/knowledge-maintenance/rebuild-projections'

const running = ref(false)
const failed = ref(false)
const busy = ref(false)
const report = ref<Report | null>(null)

function confirmRestore(count: number) {
  return confirm({ title: t('common.confirm'), message: t('knowledge.projectionRepair.confirmRestore', { count }) })
}

async function rebuild() {
  running.value = true
  failed.value = false
  busy.value = false
  report.value = null
  try {
    report.value = await apiClient.call('post', ROUTE)
    let waiting = report.value.awaiting_confirmation
    // A different number than confirmed comes back as a new count, which is asked about again.
    while (waiting > 0 && (await confirmRestore(waiting))) {
      report.value = await apiClient.call('post', ROUTE, {
        body: { confirm_restore: waiting, confirm_digest: report.value.awaiting_digest }
      })
      waiting = report.value.awaiting_confirmation
    }
  } catch (err) {
    logger.error('Failed to rebuild fact entries', err)
    if (isHttpError(err) && err.status === 409) busy.value = true
    else failed.value = true
  } finally {
    running.value = false
  }
}
</script>

<template>
  <div class="flex flex-col items-start gap-3 p-6">
    <h3>{{ t('knowledge.projectionRepair.title') }}</h3>
    <p>{{ t('knowledge.projectionRepair.description') }}</p>
    <BaseButton variant="secondary" data-testid="projection-repair-start" :loading="running" @click="rebuild">
      {{ t('knowledge.projectionRepair.start') }}
    </BaseButton>

    <BaseAlert v-if="busy" variant="warning" data-testid="projection-repair-busy">
      {{ t('knowledge.projectionRepair.alreadyRunning') }}
    </BaseAlert>

    <BaseAlert v-if="failed" variant="error" data-testid="projection-repair-error">
      {{ t('knowledge.projectionRepair.requestFailed') }}
    </BaseAlert>

    <BaseAlert
      v-if="report"
      :variant="report.status === 'success' ? 'success' : 'warning'"
      data-testid="projection-repair-report"
    >
      <p>{{ t('knowledge.projectionRepair.restored', { count: report.rebuilt }) }}</p>
      <p v-if="report.awaiting_confirmation > 0">
        {{ t('knowledge.projectionRepair.leftOut', { count: report.awaiting_confirmation }) }}
      </p>
      <p v-if="report.failed > 0">{{ t('knowledge.projectionRepair.failed', { count: report.failed }) }}</p>
      <p>{{ t(`knowledge.projectionRepair.counters.${report.counters}`) }}</p>
      <p v-if="report.vectors_checked === false">{{ t('knowledge.projectionRepair.vectorsNotChecked') }}</p>
      <p>{{ t('knowledge.projectionRepair.notRestored') }}</p>
      <ul class="list-disc ps-4">
        <li v-for="kind in report.not_rebuilt" :key="kind">{{ t(`knowledge.projectionRepair.kinds.${kind}`) }}</li>
      </ul>
    </BaseAlert>
  </div>
</template>
