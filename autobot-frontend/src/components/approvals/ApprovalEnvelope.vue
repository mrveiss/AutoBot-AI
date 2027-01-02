<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalEnvelope — the one frame for "a person must decide" (#13421). Every approval
  surface shares the title, the risk tier (RiskBadge, the single vocabulary of #13422) and
  the approve / reject pair; what is being approved (a workflow plan, an experiment, a
  command, a capability) stays bespoke and goes in the default slot.

  The envelope decides nothing: it emits `approve` / `reject` and the owner calls its own
  API. `deciding` disables both buttons while that call is in flight, so a decision cannot
  be sent twice. `approveLabel` / `rejectLabel` default to the generic verbs; a surface
  whose action is more specific ("Approve and run") passes its own.
-->
<script setup lang="ts">
import { BaseButton, BaseCard, RiskBadge } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import Icon, { type IconName } from '@/components/ui/Icon.vue'
import type { RiskTier } from '@/types/riskTier'

withDefaults(
  defineProps<{
    title: string
    /** The record's risk tier, when it carries one as a whole. */
    risk?: RiskTier
    icon?: IconName
    approveLabel?: string
    rejectLabel?: string
    deciding?: boolean
    /** Approve waits for something the person has not done yet (#23882); reject does not. */
    approveBlocked?: boolean
    /** The id of the text saying why it waits. */
    approveDescribedby?: string
    /** The id of the text saying why neither can be decided now; setting it blocks both. */
    blockedDescribedby?: string
  }>(),
  {
    risk: undefined,
    icon: undefined,
    approveLabel: undefined,
    rejectLabel: undefined,
    deciding: false,
    approveBlocked: false,
    approveDescribedby: undefined,
    blockedDescribedby: undefined,
  },
)

defineEmits<{
  approve: []
  reject: []
}>()

const { t } = useI18n()
</script>

<template>
  <BaseCard variant="bordered" :title="title">
    <template v-if="icon || risk" #actions>
      <Icon v-if="icon" :name="icon" />
      <RiskBadge v-if="risk" :tier="risk" :label="t(`common.riskTier.${risk}`)" />
    </template>
    <slot />
    <template #footer>
      <div class="flex flex-wrap justify-end gap-3">
        <slot name="beside-approve" />
        <BaseButton variant="success" size="sm" :disabled="deciding || approveBlocked || !!blockedDescribedby" :aria-describedby="blockedDescribedby ?? (approveBlocked ? approveDescribedby : undefined)" @click="$emit('approve')">
          {{ approveLabel ?? t('approvals.envelope.approve') }}
        </BaseButton>
        <BaseButton variant="error" size="sm" :disabled="deciding || !!blockedDescribedby" :aria-describedby="blockedDescribedby" @click="$emit('reject')">
          {{ rejectLabel ?? t('approvals.envelope.reject') }}
        </BaseButton>
      </div>
    </template>
  </BaseCard>
</template>
