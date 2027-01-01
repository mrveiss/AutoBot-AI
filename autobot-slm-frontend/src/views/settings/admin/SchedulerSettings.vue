<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  SchedulerSettings: which background jobs of the installation run, without a redeploy. Moved from the main app's
  preferences (#12820, #17813).
-->
<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseBadge, BaseButton, BaseSpinner, BaseSwitch, EmptyState, createLogger } from '@autobot/ui'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useLatestLoad } from '@/composables/useLatestLoad'
import { useSchedulerTogglesApi, type SchedulerState, type SchedulerToggleResult } from '@/composables/useSchedulerTogglesApi'

const NS = 'settings.schedulers'
const logger = createLogger('SchedulerSettings')
const { t } = useI18n()
const api = useSchedulerTogglesApi()

const schedulers = ref<SchedulerState[]>([])
const { loading, error: loadError, load: readLatest } = useLatestLoad()
const busy = ref(new Set<string>()) // every job with a request under way
const changeError = ref('')

const load = () =>
  readLatest(api.list, (list) => (schedulers.value = list), (err) => {
    schedulers.value = []
    logger.error('Failed to load schedulers', err)
    return autobotApiErrorMessage(err, t(`${NS}.loadFailed`))
  })

async function apply(job: SchedulerState, call: () => Promise<SchedulerToggleResult>, failed: string): Promise<void> {
  busy.value.add(job.name)
  changeError.value = ''
  try {
    const result = await call()
    // by name: a reload after another job's failure may have replaced the list
    const current = schedulers.value.find((entry) => entry.name === job.name)
    if (current) Object.assign(current, { enabled: result.enabled, override_active: result.override_active })
    // a list asked for before this change would put the old state back: ask again, which drops it
    if (loading.value) await load()
  } catch (err) {
    logger.error('Failed to change a scheduler', err)
    changeError.value = autobotApiErrorMessage(err, t(failed, { name: job.name }))
    await load() // show what the backend holds, not what was clicked
  } finally {
    busy.value.delete(job.name)
  }
}

const toggle = (job: SchedulerState, enabled: boolean) => apply(job, () => api.set(job.name, enabled), `${NS}.toggleFailed`)
const revert = (job: SchedulerState) => apply(job, () => api.reset(job.name), `${NS}.resetFailed`)

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-4">
    <div class="flex items-center justify-between gap-4">
      <div>
        <h2 class="text-lg font-semibold text-autobot-text-primary">{{ $t('settings.schedulers.title') }}</h2>
        <p class="text-sm text-autobot-text-tertiary">{{ $t('settings.schedulers.description') }}</p>
      </div>
      <BaseButton size="sm" variant="secondary" :disabled="loading" data-testid="schedulers-refresh" @click="load">
        {{ $t('common.refresh') }}
      </BaseButton>
    </div>

    <BaseAlert v-if="changeError" variant="error" :message="changeError" data-testid="scheduler-change-failed" />
    <div v-if="loading && !schedulers.length" class="flex items-center gap-2 text-sm text-autobot-text-tertiary">
      <BaseSpinner /> {{ $t('settings.schedulers.loading') }}
    </div>
    <BaseAlert v-else-if="loadError" variant="error" :message="loadError" data-testid="schedulers-failed" />
    <EmptyState v-else-if="!schedulers.length" :title="$t('settings.schedulers.empty')" />

    <div
      v-for="job in schedulers"
      :key="job.name"
      class="flex items-start justify-between gap-4 p-4 rounded-lg border border-autobot-border"
      :data-testid="`scheduler-${job.name}`"
    >
      <div class="space-y-1">
        <div class="flex items-center gap-2 font-semibold text-autobot-text-primary">
          {{ job.name }}
          <BaseBadge v-if="job.override_active" variant="warning" size="sm">{{ $t('settings.schedulers.overridden') }}</BaseBadge>
        </div>
        <p class="text-sm text-autobot-text-tertiary">{{ job.description }}</p>
        <p class="text-sm text-autobot-text-tertiary">
          {{ $t('settings.schedulers.defaultLabel') }}:
          <strong>{{ job.default_enabled ? $t('settings.schedulers.on') : $t('settings.schedulers.off') }}</strong>
          &middot; {{ $t('settings.schedulers.runtimeLabel') }}: <strong>{{ job.runtime }}</strong>
        </p>
        <BaseAlert v-if="job.inert_reason" variant="warning" size="compact" :message="job.inert_reason" />
      </div>
      <div class="flex flex-col items-end gap-2">
        <BaseSwitch
          :model-value="job.enabled"
          :disabled="busy.has(job.name)"
          :label="$t('settings.schedulers.toggleAria', { name: job.name })"
          :title="$t(job.enabled ? 'settings.schedulers.disableTitle' : 'settings.schedulers.enableTitle')"
          @change="toggle(job, $event)"
        />
        <BaseButton v-if="job.override_active" size="sm" variant="secondary" :disabled="busy.has(job.name)" @click="revert(job)">
          {{ $t('settings.schedulers.revertToDefault') }}
        </BaseButton>
      </div>
    </div>
  </div>
</template>
