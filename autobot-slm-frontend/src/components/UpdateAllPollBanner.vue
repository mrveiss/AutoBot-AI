<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  Update All polling banner (#12593, #20201). One state at a time, in order:
  session expired, gave up, lost contact, reconnecting.
-->
<script setup lang="ts">
import { computed } from 'vue'
import { BaseAlert, Icon } from '@autobot/ui'

const props = defineProps<{
  reconnecting: boolean
  lostContact: boolean
  gaveUp: boolean
  authFailed: boolean
  attempt: number
}>()

defineEmits<{ login: []; recheck: []; update: [] }>()

const visible = computed(() => props.authFailed || props.gaveUp || props.lostContact || props.reconnecting)
const spinning = computed(() => props.reconnecting && !props.lostContact && !props.gaveUp && !props.authFailed)
</script>

<template>
  <BaseAlert v-if="visible" variant="warning" class="mb-6" :icon="!spinning">
    <template #title>
      <Icon v-if="spinning" name="refresh" size="sm" spin class="mr-1.5" />
      <template v-if="authFailed">{{ $t('codeSyncView.pipelineSessionExpiredTitle') }}</template>
      <template v-else-if="gaveUp">{{ $t('codeSyncView.pipelineGaveUpTitle') }}</template>
      <template v-else>{{ $t('codeSyncView.sLMManagerRestarting') }}</template>
    </template>
    <span v-if="authFailed">{{ $t('codeSyncView.pipelineSessionExpired') }}</span>
    <span v-else-if="gaveUp">{{ $t('codeSyncView.pipelineGaveUp', { attempt }) }}</span>
    <span v-else-if="spinning">{{ $t('codeSyncView.pipelineReconnectingAttempt', { attempt }) }}</span>
    <span v-else>{{ $t('codeSyncView.codeSyncedSuccessfullyBackend') }}</span>
    <template v-if="authFailed || gaveUp || lostContact" #actions>
      <button v-if="authFailed" @click="$emit('login')" class="btn btn-secondary text-sm shrink-0">
        {{ $t('codeSyncView.pipelineLogInAgain') }}
      </button>
      <button v-else-if="gaveUp" @click="$emit('recheck')" class="btn btn-secondary text-sm shrink-0">
        {{ $t('codeSyncView.pipelineRecheckStatus') }}
      </button>
      <button v-else @click="$emit('update')" class="btn btn-secondary text-sm shrink-0">
        {{ $t('codeSyncView.updateAll') }}
      </button>
    </template>
  </BaseAlert>
</template>
