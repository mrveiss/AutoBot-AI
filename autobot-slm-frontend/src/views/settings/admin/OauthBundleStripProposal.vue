// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

<script setup lang="ts">
/**
 * OauthBundleStripProposal - propose removing the old copies of OAuth app credentials (#24102).
 *
 * It creates an approval request and nothing else: a person decides in the Approvals inbox. The
 * request names a backup of the secrets store, chosen here from those the server would accept.
 * The approval it created is the parent's to keep: a new count takes this component away.
 */
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { autobotApiErrorMessage } from '@/composables/useAutobotApi'
import { useBackupRecordsApi, type SecretsBackupRules } from '@/composables/useBackupRecordsApi'
import { useOauthBundleStripApi } from '@/composables/useOauthBundleStripApi'
import { useSlmApi } from '@/composables/useSlmApi'
import { formatFleetDateTime } from '@/composables/useTimezone'
import type { Backup } from '@/types/slm'
import { BaseAlert, BaseButton, BaseSelectMenu, createLogger, httpErrorText } from '@autobot/ui'

/** The server's default for the oldest backup it accepts (services/secrets_backup_verifier.py). */
const MAX_AGE_HOURS = 24
const MS_PER_HOUR = 3_600_000
const MS_PER_SECOND = 1000

const logger = createLogger('OauthBundleStripProposal')
const { t } = useI18n()
const { getBackups } = useSlmApi()
const { proposeOauthBundleStrip } = useOauthBundleStripApi()
const { getSecretsBackupRules } = useBackupRecordsApi()

const completed = ref<Backup[]>([]) // as the server lists them, newest first
const backups = ref<Backup[]>([]) // those of them the server would accept now
const rules = ref<SecretsBackupRules | null>(null)
/** How far the server's clock is ahead of the browser's, in milliseconds. */
const clockOffset = ref(0)
const loading = ref(true)
const loadError = ref('')
const chosen = ref('')
const proposeError = ref('')
/** ID of the approval that was created; with one there is nothing left to propose. */
const approvalId = defineModel<string>('approvalId', { default: '' })
/** True while the proposal is being sent: a new count would take this component, and the answer with it, away. */
const proposing = defineModel<boolean>('proposing', { default: false })

/** Milliseconds since *backup* completed, by the server's clock; NaN with no time. */
function age(backup: Backup): number {
  return Date.now() + clockOffset.value - Date.parse(backup.completed_at ?? '')
}

/** Ahead of the server's clock by more than it tolerates: the verifier refuses that one too (#24267). */
function isAhead(backup: Backup): boolean {
  return age(backup) < -(rules.value?.clock_skew_tolerance_s ?? 0) * MS_PER_SECOND
}

function isRecent(backup: Backup): boolean {
  return !isAhead(backup) && age(backup) <= MAX_AGE_HOURS * MS_PER_HOUR // false as well with no time to read
}

function offerRecent(): void {
  backups.value = completed.value.filter(isRecent)
  if (!backups.value.some((backup) => backup.backup_id === chosen.value)) {
    chosen.value = backups.value[0]?.backup_id ?? ''
  }
}

/** Why none is offered, although the list may not be empty. */
const noneOffered = computed(() => {
  const key = 'dataHygiene.oauthBundles.proposal'
  if (completed.value.length === 0) return t(`${key}.backupMissing`)
  if (completed.value.every(isAhead)) return t(`${key}.backupAhead`)
  return t(`${key}.backupTooOld`, { hours: MAX_AGE_HOURS })
})

async function loadBackups(): Promise<void> {
  loading.value = true
  loadError.value = ''
  try {
    const [listed, found] = await Promise.all([
      getBackups({ service_type: 'secrets', status: 'completed' }),
      getSecretsBackupRules(),
    ])
    completed.value = listed
    rules.value = found
    clockOffset.value = Date.parse(found.server_time) - Date.now()
    offerRecent()
  } catch (err) {
    loadError.value = httpErrorText(err, t('dataHygiene.oauthBundles.proposal.loadErrorFallback'))
    logger.error('Error loading the backups of the secrets store:', err)
  } finally {
    loading.value = false
  }
}

const options = computed(() =>
  backups.value.map((backup) => ({
    value: backup.backup_id,
    label: t('dataHygiene.oauthBundles.proposal.backupOption', {
      id: backup.backup_id,
      time: formatFleetDateTime(backup.completed_at, '-'),
    }),
  })),
)

async function propose(): Promise<void> {
  proposeError.value = ''
  // Judged again now: the list may have been read long ago (#24267).
  const named = completed.value.find((backup) => backup.backup_id === chosen.value)
  if (!named || !isRecent(named)) {
    offerRecent()
    proposeError.value = t('dataHygiene.oauthBundles.proposal.noLongerUsable')
    return
  }
  proposing.value = true
  try {
    approvalId.value = (await proposeOauthBundleStrip(chosen.value)).approval_id
  } catch (err) {
    proposeError.value = autobotApiErrorMessage(err, t('dataHygiene.knowledge.proposeErrorFallback'))
    logger.error('Error proposing the removal of the OAuth credential copies:', err)
  } finally {
    proposing.value = false
  }
}

onMounted(loadBackups)
</script>

<template>
  <div data-testid="oauth-bundle-proposal">
    <h3 class="text-sm font-semibold text-autobot-text-primary mb-1">{{ $t('dataHygiene.oauthBundles.proposal.title') }}</h3>
    <p class="text-xs text-autobot-text-secondary mb-3">
      {{ $t('dataHygiene.oauthBundles.proposal.subtitle', { hours: MAX_AGE_HOURS }) }}
    </p>

    <p v-if="approvalId" class="text-sm text-autobot-success" role="status">
      {{ $t('dataHygiene.knowledge.proposed', { id: approvalId }) }}
    </p>
    <p v-else-if="loading" class="text-sm text-autobot-text-secondary">{{ $t('dataHygiene.oauthBundles.loading') }}</p>
    <template v-else-if="loadError">
      <BaseAlert variant="error" :message="loadError" class="mb-3" />
      <BaseButton variant="secondary" size="sm" @click="loadBackups">
        {{ $t('dataHygiene.oauthBundles.proposal.retry') }}
      </BaseButton>
    </template>
    <template v-else-if="backups.length === 0">
      <BaseAlert variant="warning" class="mb-3">
        {{ noneOffered }}
        <router-link :to="{ name: 'backups' }" class="font-medium underline">
          {{ $t('dataHygiene.oauthBundles.proposal.toBackups') }}
        </router-link>
      </BaseAlert>
      <BaseButton variant="secondary" size="sm" @click="loadBackups">
        {{ $t('dataHygiene.oauthBundles.proposal.lookAgain') }}
      </BaseButton>
    </template>
    <template v-else>
      <BaseAlert v-if="proposeError" variant="error" :message="proposeError" class="mb-3" />
      <div class="flex flex-wrap items-center gap-3">
        <BaseSelectMenu
          v-model="chosen"
          :options="options"
          :label="$t('dataHygiene.oauthBundles.proposal.backupLabel')"
          :disabled="proposing"
        />
        <BaseButton size="sm" :loading="proposing" data-testid="oauth-bundle-propose" @click="propose">
          {{ $t('dataHygiene.oauthBundles.proposal.propose') }}
        </BaseButton>
      </div>
    </template>
  </div>
</template>
