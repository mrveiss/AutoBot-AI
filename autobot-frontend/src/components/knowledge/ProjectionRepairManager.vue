<script setup lang="ts">
/**
 * ProjectionRepairManager — rebuild what Redis holds about facts from the stored rows (#24338).
 *
 * The route is admin-only and deletes nothing; the report says what was restored and what cannot be.
 */
import { ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, isHttpError } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import type { components } from '@/types/generated/api'

type Report = components['schemas']['ProjectionRepairResponse']

const logger = createLogger('ProjectionRepairManager')
const { t } = useI18n()

const running = ref(false)
const failed = ref(false)
const busy = ref(false)
const report = ref<Report | null>(null)

async function rebuild() {
  running.value = true
  failed.value = false
  busy.value = false
  report.value = null
  try {
    report.value = await apiClient.call('post', '/api/knowledge-maintenance/rebuild-projections')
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
      <p v-if="report.failed > 0">{{ t('knowledge.projectionRepair.failed', { count: report.failed }) }}</p>
      <p>{{ t(`knowledge.projectionRepair.counters.${report.counters}`) }}</p>
      <p>{{ t('knowledge.projectionRepair.notRestored') }}</p>
      <ul class="list-disc ps-4">
        <li v-for="kind in report.not_rebuilt" :key="kind">{{ t(`knowledge.projectionRepair.kinds.${kind}`) }}</li>
      </ul>
    </BaseAlert>
  </div>
</template>
