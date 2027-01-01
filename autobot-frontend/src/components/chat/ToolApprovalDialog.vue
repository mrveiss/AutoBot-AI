<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  The agent-loop tool approval (#4952). Mounted only while a request waits, so the kit modal is appended then and
  lies over whatever else is open (#18225). Escape denies, the safer answer to a security prompt; the backdrop
  does nothing, and Deny takes the first focus.
-->
<template>
  <BaseModal
    :model-value="true"
    :title="$t('chat.interface.toolApprovalTitle')"
    role="alertdialog"
    width="28rem"
    :show-close="false"
    :close-on-overlay="false"
    @close="submitting || emit('deny')"
  >
    <template #title>
      <span class="flex items-center gap-3"><Icon name="shield-alt" class="w-5 h-5 text-[var(--warn-fg)]" /> {{ $t('chat.interface.toolApprovalTitle') }}</span>
    </template>
    <div class="flex flex-col gap-3">
      <div class="flex flex-col gap-1">
        <span class="text-xs font-medium uppercase tracking-wider text-autobot-text-tertiary">{{ $t('chat.interface.toolApprovalTool') }}</span>
        <code class="font-mono text-xs px-2 py-0.5 rounded bg-autobot-bg-tertiary text-autobot-text-primary">{{ approval.tool_name }}</code>
      </div>
      <div class="flex flex-col gap-1">
        <span class="text-xs font-medium uppercase tracking-wider text-autobot-text-tertiary">{{ $t('chat.interface.toolApprovalRisk') }}</span>
        <span class="text-sm" :class="riskClass">{{ approval.risk_level }}</span>
      </div>
      <div class="flex flex-col gap-1">
        <span class="text-xs font-medium uppercase tracking-wider text-autobot-text-tertiary">{{ $t('chat.interface.toolApprovalReason') }}</span>
        <span class="text-sm text-autobot-text-primary">{{ approval.reason }}</span>
      </div>
      <div v-if="Object.keys(approval.arguments).length" class="flex flex-col gap-1">
        <span class="text-xs font-medium uppercase tracking-wider text-autobot-text-tertiary">{{ $t('chat.interface.toolApprovalArgs') }}</span>
        <pre class="m-0 max-h-32 overflow-auto rounded p-2 text-xs font-mono bg-autobot-bg-tertiary text-autobot-text-primary">{{ JSON.stringify(approval.arguments, null, 2) }}</pre>
      </div>
      <!-- Issue #4960: countdown timer -->
      <div class="flex flex-col gap-1 pt-1" role="timer" :aria-label="$t('chat.interface.toolApprovalCountdown', { seconds: secondsLeft })">
        <div class="h-1 w-full overflow-hidden rounded-full bg-autobot-bg-tertiary">
          <div
            class="h-1 rounded-full transition-[width,background] duration-1000 ease-linear"
            :style="{ width: `${(secondsLeft / Math.max(1, approval.timeout_seconds)) * 100}%` }"
            :class="secondsLeft <= 10 ? 'bg-autobot-error' : 'bg-autobot-warning'"
          ></div>
        </div>
        <span class="text-xs text-autobot-text-tertiary">{{ $t('chat.interface.toolApprovalCountdown', { seconds: secondsLeft }) }}</span>
      </div>
    </div>
    <template #actions>
      <BaseButton variant="error" data-testid="tool-deny" :disabled="submitting" @click="emit('deny')">
        <template #icon-left><Icon name="times" /></template>
        {{ $t('chat.interface.toolApprovalDeny') }}
      </BaseButton>
      <BaseButton variant="success" data-testid="tool-approve" :disabled="submitting" @click="emit('approve')">
        <template #icon-left><Icon name="check" /></template>
        {{ submitting ? $t('chat.interface.toolApprovalSubmitting') : $t('chat.interface.toolApprovalApprove') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { BaseButton, BaseModal, ownValue } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import type { PendingToolApproval } from '@/composables/useToolApproval'

const props = defineProps<{
  approval: PendingToolApproval
  secondsLeft: number
  submitting: boolean
}>()

const emit = defineEmits<{ approve: []; deny: [] }>()

// The inks that stay readable in every theme (#24016); the level itself is always written out.
const RISK_CLASSES = {
  low: 'font-semibold text-[var(--ok-fg)]',
  medium: 'font-semibold text-[var(--warn-fg)]',
  high: 'font-semibold text-[var(--alert-text)]',
  critical: 'font-bold text-[var(--alert-text)]',
}
const riskClass = computed(() => ownValue(RISK_CLASSES, props.approval.risk_level.toLowerCase(), 'text-autobot-text-primary'))
</script>
