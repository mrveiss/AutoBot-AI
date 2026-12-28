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
      <span class="tool-approval-title"><Icon name="shield-alt" /> {{ $t('chat.interface.toolApprovalTitle') }}</span>
    </template>
    <div class="tool-approval-body">
      <div class="tool-approval-row">
        <span class="tool-approval-label">{{ $t('chat.interface.toolApprovalTool') }}</span>
        <code class="tool-approval-value">{{ approval.tool_name }}</code>
      </div>
      <div class="tool-approval-row">
        <span class="tool-approval-label">{{ $t('chat.interface.toolApprovalRisk') }}</span>
        <span class="tool-approval-value" :class="`risk-${approval.risk_level.toLowerCase()}`">{{ approval.risk_level }}</span>
      </div>
      <div class="tool-approval-row">
        <span class="tool-approval-label">{{ $t('chat.interface.toolApprovalReason') }}</span>
        <span class="tool-approval-value">{{ approval.reason }}</span>
      </div>
      <div v-if="Object.keys(approval.arguments).length" class="tool-approval-row">
        <span class="tool-approval-label">{{ $t('chat.interface.toolApprovalArgs') }}</span>
        <pre class="tool-approval-args">{{ JSON.stringify(approval.arguments, null, 2) }}</pre>
      </div>
      <!-- Issue #4960: countdown timer -->
      <div class="tool-approval-countdown" role="timer" :aria-label="$t('chat.interface.toolApprovalCountdown', { seconds: secondsLeft })">
        <div class="tool-approval-countdown-bar-track">
          <div
            class="tool-approval-countdown-bar-fill"
            :style="{ width: `${(secondsLeft / Math.max(1, approval.timeout_seconds)) * 100}%` }"
            :class="secondsLeft <= 10 ? 'tool-approval-countdown-bar-fill--urgent' : ''"
          ></div>
        </div>
        <span class="tool-approval-countdown-label">{{ $t('chat.interface.toolApprovalCountdown', { seconds: secondsLeft }) }}</span>
      </div>
    </div>
    <template #actions>
      <button class="tool-approval-btn tool-approval-btn--deny" :disabled="submitting" @click="emit('deny')">
        <Icon name="times" />
        {{ $t('chat.interface.toolApprovalDeny') }}
      </button>
      <button class="tool-approval-btn tool-approval-btn--approve" :disabled="submitting" @click="emit('approve')">
        <Icon name="check" />
        {{ submitting ? $t('chat.interface.toolApprovalSubmitting') : $t('chat.interface.toolApprovalApprove') }}
      </button>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { BaseModal } from '@autobot/ui'
import Icon from '@/components/ui/Icon.vue'
import type { PendingToolApproval } from '@/composables/useToolApproval'

defineProps<{
  approval: PendingToolApproval
  secondsLeft: number
  submitting: boolean
}>()

const emit = defineEmits<{ approve: []; deny: [] }>()
</script>

<style scoped>
@reference "../../assets/tailwind.css";
.tool-approval-title { @apply flex items-center gap-3; }
.tool-approval-title .icon { color: var(--color-warning); width: 1.25rem; height: 1.25rem; }
.tool-approval-body { @apply flex flex-col gap-3; }
.tool-approval-row { @apply flex flex-col gap-1; }
.tool-approval-label { @apply text-xs font-medium; color: var(--text-tertiary); text-transform: uppercase; letter-spacing: 0.05em; }
.tool-approval-value { @apply text-sm; color: var(--text-primary); }
.tool-approval-value code { @apply font-mono text-xs px-2 py-0.5 rounded; background: var(--bg-tertiary); }
.tool-approval-args { @apply text-xs font-mono p-2 rounded overflow-auto max-h-32; background: var(--bg-tertiary); color: var(--text-primary); margin: var(--spacing-0); }
.risk-low    { color: var(--color-success); font-weight: 600; }
.risk-medium { color: var(--color-warning); font-weight: 600; }
.risk-high   { color: var(--color-error); font-weight: 600; }
.risk-critical { color: var(--color-error-hover); font-weight: 700; }
.tool-approval-btn { @apply flex items-center gap-2 px-4 py-2 rounded-lg text-sm font-medium transition-colors; }
.tool-approval-btn:disabled { opacity: 0.5; cursor: not-allowed; }
.tool-approval-btn--deny { background: var(--color-error-bg); color: var(--color-error); border: 1px solid var(--color-error-border); }
.tool-approval-btn--deny:hover:not(:disabled) { background: var(--color-error-solid); color: var(--text-on-error); }
.tool-approval-btn--approve { background: var(--color-success-bg); color: var(--color-success); border: 1px solid var(--color-success-border); }
.tool-approval-btn--approve:hover:not(:disabled) { background: var(--color-success); color: var(--text-on-success); }
/* Issue #4960: countdown timer */
.tool-approval-countdown { @apply flex flex-col gap-1 pt-1; }
.tool-approval-countdown-bar-track { @apply w-full rounded-full overflow-hidden; height: 4px; background: var(--bg-tertiary); }
.tool-approval-countdown-bar-fill { height: 4px; border-radius: 9999px; background: var(--color-warning); transition: width 1s linear, background 0.3s ease; }
.tool-approval-countdown-bar-fill--urgent { background: var(--color-error); }
.tool-approval-countdown-label { @apply text-xs; color: var(--text-tertiary); }
</style>
