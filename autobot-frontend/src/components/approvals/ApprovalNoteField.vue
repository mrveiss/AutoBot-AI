<!--
  Copyright 2025-2026 mrveiss
  SPDX-License-Identifier: Apache-2.0

  ApprovalNoteField — the note typed with a decision (#23882). It takes no more characters than the
  server stores, and says how many are left or that it is full.
-->
<script setup lang="ts">
import { BaseFormField, BaseTextarea } from '@autobot/ui'
import { computed } from 'vue'
import { useI18n } from 'vue-i18n'
import { APPROVAL_NOTE_MAX_CHARS } from '@/utils/approvalVersion'

const note = defineModel<string>({ required: true })

const { t } = useI18n()

const left = computed(() => APPROVAL_NOTE_MAX_CHARS - note.value.length)
const full = computed(() => (left.value > 0 ? '' : t('approvals.note.full', { count: APPROVAL_NOTE_MAX_CHARS })))
</script>

<template>
  <BaseFormField :label="t('approvals.note.label')" :hint="full || t('approvals.note.left', { count: left })" required>
    <template #default="{ id, describedBy, required }">
      <BaseTextarea
        :id="id"
        v-model="note"
        :rows="3"
        :maxlength="APPROVAL_NOTE_MAX_CHARS"
        :aria-describedby="describedBy"
        :required="required"
      />
      <!-- The hint is read on focus only; that no more can be typed is said when it happens. -->
      <span class="sr-only" role="status">{{ full }}</span>
    </template>
  </BaseFormField>
</template>
