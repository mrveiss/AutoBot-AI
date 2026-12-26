<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ListEmptyState — what a Company OS list shows when it has no rows (#12707): an icon, a title, an
  optional line that says what the list is for, and the one action that fills it.

  The create button is on screen once (#12703): here while the list is empty, in the page header
  otherwise. A view that passes `actionLabel` hides its header button while this is shown.

  Every text is translated by the view. Without `actionLabel` there is no button.
-->
<template>
  <EmptyState :title="title" :description="message">
    <template #icon>
      <Icon :name="icon" size="xl" />
    </template>
    <template v-if="actionLabel" #actions>
      <BaseButton variant="primary" size="sm" :disabled="actionDisabled" data-testid="empty-action" @click="$emit('action')">
        {{ actionLabel }}
      </BaseButton>
    </template>
  </EmptyState>
</template>

<script setup lang="ts">
import { BaseButton, EmptyState } from '@autobot/ui'
import Icon, { type IconName } from '@/components/ui/Icon.vue'

defineProps<{
  icon: IconName
  title: string
  message?: string
  actionLabel?: string
  actionDisabled?: boolean
}>()

defineEmits<{ action: [] }>()
</script>
