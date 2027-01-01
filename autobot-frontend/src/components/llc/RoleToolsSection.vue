<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Author: mrveiss -->
<!--
  The tools of one role on the Roles page (#14852, #14844): the attach picker over the company's
  catalogue, the shortfall, each tool's own view, and the question before a detach. The writes stay
  with the page, which reloads the role after them.
-->
<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton } from '@autobot/ui'
import RoleAttachmentPanel from './RoleAttachmentPanel.vue'
import RoleToolShortfall from './RoleToolShortfall.vue'
import ToolDetachConfirm from './ToolDetachConfirm.vue'
import ToolDetailDrawer from './ToolDetailDrawer.vue'
import { useToolCatalogue } from '@/composables/llc/useToolCatalogue'
import { useToolDetach } from '@/composables/llc/useToolDetach'

const props = defineProps<{ companyId: string; roleId: string; tools: string[]; busy: boolean }>()
const emit = defineEmits<{ (e: 'attach', toolName: string): void; (e: 'detach', toolName: string): void }>()
const { t } = useI18n()
const catalogue = useToolCatalogue(() => props.companyId)
const { question, request, confirm, cancel } = useToolDetach(
  () => props.companyId,
  (roleId, toolName) => {
    if (roleId === props.roleId) emit('detach', toolName)
  },
  // This section is rebuilt while the role reloads; the role's heading is not.
  () => document.querySelector<HTMLElement>('[data-tools-anchor]')?.focus(),
)
const openTool = ref('')

watch(
  () => props.companyId,
  (id) => {
    openTool.value = ''
    if (id) void catalogue.load()
  },
  { immediate: true },
)

/** `undefined`, not `[]`, without a catalogue: the panel then keeps its text box. */
const options = computed(() =>
  catalogue.entries.value?.length
    ? catalogue.entries.value.map((entry) => ({
        value: entry.name,
        label: entry.description ? `${entry.name} — ${entry.description}` : entry.name,
      }))
    : undefined,
)
</script>

<template>
  <div>
    <RoleAttachmentPanel
      panel-key="tools"
      :title="t('llcRoles.tools')"
      :items="tools"
      :options="options"
      :open-label="t('llc.toolScreens.open')"
      :add-label="t('llcRoles.attach')"
      :remove-label="t('llcRoles.detach')"
      :empty-label="t('llcRoles.noTools')"
      :placeholder="t('llcRoles.toolPlaceholder')"
      :busy="busy"
      @open="openTool = $event"
      @add="emit('attach', $event)"
      @remove="request(roleId, $event)"
    />
    <div v-if="catalogue.error.value" class="mt-2 flex flex-col items-start gap-2"
      data-testid="role-tools-catalogue-failed">
      <BaseAlert variant="warning" :message="t('llc.toolScreens.catalogueFailed')" />
      <BaseButton variant="secondary" size="sm" @click="catalogue.load()">{{ t('common.retry') }}</BaseButton>
    </div>
    <RoleToolShortfall :company-id="companyId" :role-id="roleId" />
    <ToolDetailDrawer :company-id="companyId" :tool-name="openTool" @close="openTool = ''" @saved="catalogue.load()" />
    <ToolDetachConfirm :question="question" @confirm="confirm" @cancel="cancel" />
  </div>
</template>
