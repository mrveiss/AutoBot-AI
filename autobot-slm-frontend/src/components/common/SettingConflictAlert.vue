<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!-- A save was refused because someone else changed the setting; offers to load the current values (#18493, #22424). -->
<script setup lang="ts">
import { BaseAlert, BaseButton } from '@autobot/ui'

const emit = defineEmits<{ reload: [] }>()
</script>

<template>
  <BaseAlert variant="warning" :message="$t('settings.settingConflict.message')">
    <template #actions>
      <BaseButton size="sm" data-test="reload-policy" @click="emit('reload')">{{ $t('settings.settingConflict.reload') }}</BaseButton>
    </template>
  </BaseAlert>
</template>
