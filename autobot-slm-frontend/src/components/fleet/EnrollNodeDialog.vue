<script setup lang="ts">
// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Enroll a node, or recover the connection to one, optionally with a fresh SSH password (#12485).
 *
 * The server uses the password for this run only; without one it uses the password stored for the node.
 * The run takes minutes, so the dialog can be closed meanwhile; how it ended is then said in a toast.
 */

import { onBeforeUnmount, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseModal, createLogger, httpErrorText, isHttpError, useToast } from '@autobot/ui'
import { useFleetStore } from '@/stores/fleet'

const logger = createLogger('EnrollNodeDialog')

const props = defineProps<{ node: { node_id: string; hostname: string; status: string } }>()
const emit = defineEmits<{ close: [] }>()

const { t } = useI18n()
const { showToast } = useToast()
const fleetStore = useFleetStore()

// Read once: the store sets the node to 'enrolling' as soon as the run starts.
const isFirstEnrollment = props.node.status === 'pending'
const hostname = props.node.hostname

const password = ref('')
const isRunning = ref(false)
const failure = ref('')
let isOpen = true
onBeforeUnmount(() => {
  isOpen = false
})

/** A gateway's answer, a time limit or a lost connection says nothing about the run on the node. */
function failureText(err: unknown): string {
  if (!isHttpError(err) || err.status === 502 || err.status === 504) return t('fleet.enrollNodeDialog.noAnswer', { hostname })
  return t('fleet.enrollNodeDialog.failed', { hostname, message: httpErrorText(err, t('common.errors.unknown')) })
}

function reportFailure(err: unknown): void {
  logger.error('Failed to enroll node:', err)
  const message = failureText(err)
  if (isOpen) failure.value = message
  else showToast(message, 'error')
}

async function submit(): Promise<void> {
  if (isRunning.value) return
  isRunning.value = true
  failure.value = ''
  try {
    await fleetStore.enrollNode(props.node.node_id, password.value || undefined)
    showToast(t('fleet.enrollNodeDialog.done', { hostname }), 'success')
    if (isOpen) emit('close')
  } catch (err) {
    reportFailure(err)
  } finally {
    isRunning.value = false
  }
}
</script>

<template>
  <BaseModal
    :model-value="true"
    :title="isFirstEnrollment ? $t('fleet.enrollNodeDialog.enrollTitle', { hostname }) : $t('fleet.enrollNodeDialog.recoverTitle', { hostname })"
    size="sm"
    :close-label="$t('fleetOverview.close')"
    @close="emit('close')"
  >
    <form id="enroll-node-form" class="space-y-4" @submit.prevent="submit">
      <p class="text-sm text-autobot-text-secondary">{{ $t('fleet.enrollNodeDialog.whatHappens') }}</p>
      <BaseAlert v-if="failure" variant="error" :message="failure" />
      <!-- new-password: the browser must not fill in the password of this page's own login. -->
      <BaseInput
        v-model="password"
        type="password"
        autocomplete="new-password"
        :label="$t('fleet.enrollNodeDialog.sshCredential')"
        :helper-text="$t('fleet.enrollNodeDialog.sshCredentialHint')"
        :disabled="isRunning"
      />
      <p v-if="isRunning" class="text-sm text-autobot-text-secondary" role="status">{{ $t('fleet.enrollNodeDialog.running') }}</p>
    </form>
    <template #actions>
      <BaseButton variant="outline" @click="emit('close')">
        {{ isRunning ? $t('fleetOverview.close') : $t('fleetOverview.cancel') }}
      </BaseButton>
      <BaseButton type="submit" form="enroll-node-form" :loading="isRunning">
        {{ isFirstEnrollment ? $t('fleet.nodeCard.enrollNode') : $t('fleet.nodeCard.recoverConnection') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>
