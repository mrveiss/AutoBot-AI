<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0
  AutoBot - AI-Powered Automation Platform
  Author: mrveiss

  A button of a Codebase Analytics section header (#24631). Off, it stays focusable: `aria-disabled` with the
  click held back. A reason switches it off and is its title and its accessible description.
-->
<template>
  <BaseButton
    size="sm"
    :variant="variant"
    :loading="loading"
    :aria-disabled="off ? 'true' : undefined"
    :title="reason || label || undefined"
    :aria-describedby="reason ? reasonId : undefined"
    v-bind="$attrs"
    @click="press"
  >
    <template v-if="icon" #icon-left><Icon :name="icon" /></template>
    <slot>{{ label }}</slot>
  </BaseButton>
  <span v-if="reason" :id="reasonId" class="section-button-reason">{{ reason }}</span>
</template>

<script setup lang="ts">
import { computed, useId } from 'vue'
import { BaseButton, type ButtonVariant } from '@autobot/ui'
import Icon, { type IconName } from '@/components/ui/Icon.vue'

defineOptions({ inheritAttrs: false })

const props = withDefaults(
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

const emit = defineEmits<{ click: [event: MouseEvent] }>()
const off = computed(() => props.disabled || !!props.reason)
const press = (event: MouseEvent) => {
  if (!off.value) emit('click', event)
}

const reasonId = `section-button-reason-${useId()}`
</script>

<style scoped src="@/components/analytics/styles/section-header.css"></style>
