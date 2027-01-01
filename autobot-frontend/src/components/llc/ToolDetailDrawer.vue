<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  #14852: a tool's own view, on the kit drawer: registry details and the company's address, logo,
  price and renewal date; the roles that carry it; the workflows those roles run or own.
  Open while `toolName` is set; the drawer gives focus back to what opened it.
-->
<script setup lang="ts">
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseDrawer } from '@autobot/ui'
import ToolDetailBody from './ToolDetailBody.vue'

const props = defineProps<{ companyId: string; toolName: string }>()
const emit = defineEmits<{ (e: 'close'): void; (e: 'saved'): void }>()
const { t } = useI18n()

// The title holds through the drawer's leave transition.
const shownName = ref(props.toolName)
watch(
  () => props.toolName,
  (name) => {
    if (name) shownName.value = name
  },
)
</script>

<template>
  <BaseDrawer :model-value="toolName !== ''" :title="shownName" :close-label="t('common.close')" @close="emit('close')">
    <ToolDetailBody v-if="toolName && companyId" :key="`${companyId}:${toolName}`" :company-id="companyId"
      :tool-name="toolName" @saved="emit('saved')" />
  </BaseDrawer>
</template>
