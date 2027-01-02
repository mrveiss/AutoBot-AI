<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  A button of a Codebase Analytics section header (#24631). When it is off for a reason, the reason is its
  title and its accessible description.
-->
<template>
  <BaseButton
    size="sm"
    :variant="variant"
    :loading="loading"
    :disabled="disabled || !!reason"
    :title="reason || label || undefined"
    :aria-describedby="reason ? reasonId : undefined"
    v-bind="$attrs"
  >
    <template v-if="icon" #icon-left><Icon :name="icon" /></template>
    <slot>{{ label }}</slot>
  </BaseButton>
  <span v-if="reason" :id="reasonId" class="section-button-reason">{{ reason }}</span>
</template>

<script setup lang="ts">
import { useId } from 'vue'
import { BaseButton, type ButtonVariant } from '@autobot/ui'
import Icon, { type IconName } from '@/components/ui/Icon.vue'

defineOptions({ inheritAttrs: false })

withDefaults(
  defineProps<{
    label?: string
    icon?: IconName
    variant?: ButtonVariant
    loading?: boolean
    disabled?: boolean
    /** Why the button is off; a non-empty reason switches it off. */
    reason?: string
  }>(),
  { label: '', icon: undefined, variant: 'secondary', loading: false, disabled: false, reason: '' },
)

const reasonId = `section-button-reason-${useId()}`
</script>

<style scoped src="@/components/analytics/styles/section-header.css"></style>
