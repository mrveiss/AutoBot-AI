// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

<script setup lang="ts">
/**
 * OauthBundleStripSection - which stored OAuth sign-ins hold a copy of an app's own credentials
 * (#22219). Before #13630 every sign-in kept one; refresh credentials that a person enters on the
 * Secrets page name no provider and hold the only copy, so those always have to stay.
 *
 * It shows what a clean-up would do, as counts per provider, and changes nothing. Where there are
 * copies to remove, OauthBundleStripProposal proposes it; a person approves that (#17038, #24102).
 *
 * Counted only on request: the backend opens every stored sign-in for it, and each one records
 * that access. Opening the page must not fill their access history.
 */
import { computed, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useOauthBundleStripApi, type OauthBundleStripPreview } from '@/composables/useOauthBundleStripApi'
import { BaseAlert, BaseButton, BaseTable, type BaseTableColumn, createLogger } from '@autobot/ui'
import OauthBundleStripProposal from './OauthBundleStripProposal.vue'

const logger = createLogger('OauthBundleStripSection')
const { getOauthBundleStripPreview } = useOauthBundleStripApi()
const { t } = useI18n()

const preview = ref<OauthBundleStripPreview | null>(null)
const loading = ref(false)
const loadError = ref('')
const approvalId = ref('') // kept here, so that a new count does not offer the same proposal again
const proposing = ref(false)

async function load(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    preview.value = await getOauthBundleStripPreview()
  } catch (err) {
    preview.value = null // counts from before the failure would read as current
    loadError.value = autobotApiErrorMessage(err, t('dataHygiene.oauthBundles.loadErrorFallback'))
    logger.error('Error loading the OAuth bundle strip preview:', err)
  } finally {
    loading.value = false
  }
}

// The outcomes a dry run can report (services/oauth_bundle_strip.py), most relevant first.
const OUTCOME_KEYS = new Map([
  ['stripped', 'dataHygiene.oauthBundles.outcomes.stripped'],
  ['skipped_unconfigured', 'dataHygiene.oauthBundles.outcomes.skippedUnconfigured'],
  ['unreadable', 'dataHygiene.oauthBundles.outcomes.unreadable'],
  ['clean', 'dataHygiene.oauthBundles.outcomes.clean'],
])
const OUTCOME_ORDER = [...OUTCOME_KEYS.keys()]

function outcomeRank(outcome: string): number {
  const index = OUTCOME_ORDER.indexOf(outcome)
  return index === -1 ? OUTCOME_ORDER.length : index
}

/** An outcome this page does not know is shown by its own name, never dropped. */
function outcomeLabel(outcome: string): string {
  const key = OUTCOME_KEYS.get(outcome)
  return key ? t(key) : outcome
}

/** The backend answers `unknown` for a provider that is not a registered one. */
function providerLabel(provider: string): string {
  return provider === 'unknown' ? t('dataHygiene.oauthBundles.unknownProvider') : provider
}

const rows = computed(() =>
  Object.entries(preview.value?.outcomes ?? {})
    .sort(([a], [b]) => outcomeRank(a) - outcomeRank(b))
    .flatMap(([outcome, providers]) =>
      Object.entries(providers).map(([provider, count]) => ({
        id: `${outcome}:${provider}`,
        provider: providerLabel(provider),
        outcome: outcomeLabel(outcome),
        count,
      })),
    ),
)
const hasRemovable = computed(() => Object.values(preview.value?.outcomes.stripped ?? {}).some((count) => count > 0))
const unreadableIds = computed(() => preview.value?.bundle_ids.unreadable ?? [])

const columns = computed<BaseTableColumn[]>(() => [
  { key: 'provider', label: t('dataHygiene.oauthBundles.provider') },
  { key: 'outcome', label: t('dataHygiene.oauthBundles.outcome'), wrap: true },
  { key: 'count', label: t('dataHygiene.oauthBundles.count'), numeric: true },
])
</script>

<template>
  <section class="bg-autobot-bg-secondary rounded-lg shadow p-6" aria-labelledby="data-hygiene-oauth-heading" data-testid="oauth-bundle-strip">
    <div class="flex items-center justify-between gap-4 mb-4">
      <div>
        <h2 id="data-hygiene-oauth-heading" class="text-lg font-semibold text-autobot-text-primary">
          {{ $t('dataHygiene.oauthBundles.title') }}
        </h2>
        <p class="text-sm text-autobot-text-secondary mt-1">{{ $t('dataHygiene.oauthBundles.subtitle') }}</p>
      </div>
      <BaseButton variant="secondary" size="sm" :disabled="loading || proposing" data-testid="oauth-bundle-check" @click="load">
        {{ $t('dataHygiene.oauthBundles.check') }}
      </BaseButton>
    </div>

    <BaseAlert v-if="loadError" variant="error" :message="loadError" />
    <template v-else-if="preview || loading">
      <BaseAlert
        v-if="!loading && unreadableIds.length > 0"
        variant="warning"
        :message="$t('dataHygiene.oauthBundles.unreadableIds', { ids: unreadableIds.join(', ') })"
        class="mb-3"
      />
      <BaseTable
        :columns="columns"
        :rows="rows"
        size="compact"
        :loading="loading"
        :loading-label="$t('dataHygiene.oauthBundles.loading')"
        :empty-title="$t('dataHygiene.oauthBundles.empty')"
        :aria-label="$t('dataHygiene.oauthBundles.title')"
      />
      <OauthBundleStripProposal
        v-if="hasRemovable && !loading"
        v-model:approval-id="approvalId"
        v-model:proposing="proposing"
        class="mt-4"
      />
    </template>
  </section>
</template>
