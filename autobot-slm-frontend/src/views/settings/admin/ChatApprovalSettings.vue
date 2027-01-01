<!-- Copyright 2025-2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<script setup lang="ts">
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * ChatApprovalSettings - admin SLM panel for the two chat approval settings (#20465):
 * `chat.relaxed_approval_categories` and `chat.auto_approve_attachment_turns`.
 *
 * Reads and writes them through the generic SLM settings API (`useSlmJsonSetting`); the
 * write routes are admin-only and each change leaves an audit row server-side.
 */

import { BaseAlert, BaseButton, BaseSwitch } from '@autobot/ui'
import { onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import SettingConflictAlert from '@/components/common/SettingConflictAlert.vue'
import { useSlmJsonSetting, type SlmJsonSetting } from '@/composables/useSlmJsonSetting'
import {
  APPROVAL_CATEGORIES,
  AUTO_APPROVE_ATTACHMENT_KEY,
  RELAXED_CATEGORIES_KEY,
  parseAutoApprove,
  parseRelaxedCategories,
  type ApprovalCategory,
} from './chatApprovalSettings'

const { t } = useI18n()

const relaxedSetting = useSlmJsonSetting<unknown>(RELAXED_CATEGORIES_KEY)
const autoSetting = useSlmJsonSetting<unknown>(AUTO_APPROVE_ATTACHMENT_KEY)

const relaxed = ref<ApprovalCategory[]>([])
const autoApprove = ref(false)
const error = ref<string | null>(null)
// Both stored values read; until then the controls stay disabled so a save cannot write defaults over them.
const loaded = ref(false)

async function load(): Promise<void> {
  error.value = null
  try {
    relaxed.value = parseRelaxedCategories(await relaxedSetting.load())
    autoApprove.value = parseAutoApprove(await autoSetting.load())
    loaded.value = true
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.chatApprovalSettings.failedToLoad')
  }
}

function isRelaxed(category: ApprovalCategory): boolean {
  return relaxed.value.includes(category)
}

function setRelaxed(category: ApprovalCategory, on: boolean): void {
  relaxedSetting.saved.value = false
  const rest = relaxed.value.filter((c) => c !== category)
  relaxed.value = on ? APPROVAL_CATEGORIES.filter((c) => c === category || rest.includes(c)) : rest
}

async function persist(setting: SlmJsonSetting<unknown>, payload: unknown, description: string): Promise<void> {
  error.value = null
  try {
    const ok = await setting.save(payload, description)
    if (!ok && !setting.conflict.value) error.value = t('settings.chatApprovalSettings.failedToSave')
  } catch (e) {
    error.value = e instanceof Error ? e.message : t('settings.chatApprovalSettings.failedToSave')
  }
}

const saveRelaxed = () =>
  persist(relaxedSetting, relaxed.value, 'Chat approval categories an administrator has relaxed')

const saveAutoApprove = () =>
  persist(
    autoSetting,
    { enabled: autoApprove.value },
    'Auto-approve tool calls in chats that used an attached file',
  )

function setAutoApprove(on: boolean): void {
  autoSetting.saved.value = false
  autoApprove.value = on
}

onMounted(load)
</script>

<template>
  <div class="p-6 space-y-6">
    <BaseAlert v-if="error" variant="error" :message="error" />

    <section class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-(--aui-color-border) p-6" data-test="relaxed-section">
      <h2 class="text-lg font-semibold text-(--aui-color-text) mb-2">{{ $t('settings.chatApprovalSettings.relaxedTitle') }}</h2>
      <p class="text-sm text-(--aui-color-text-muted) mb-6">{{ $t('settings.chatApprovalSettings.relaxedHelp') }}</p>

      <SettingConflictAlert v-if="relaxedSetting.conflict.value" class="mb-4" @reload="load" />
      <BaseAlert
        v-if="relaxedSetting.saved.value"
        variant="success"
        class="mb-4"
        :message="$t('settings.chatApprovalSettings.saved')"
      />

      <ul class="space-y-3">
        <li v-for="category in APPROVAL_CATEGORIES" :key="category" class="flex items-center justify-between">
          <span class="text-sm text-(--aui-color-text)">{{ $t(`settings.chatApprovalSettings.categories.${category}`) }}</span>
          <BaseSwitch
            :model-value="isRelaxed(category)"
            :label="$t(`settings.chatApprovalSettings.categories.${category}`)"
            :disabled="!loaded"
            :data-test="`relax-${category}`"
            @update:model-value="setRelaxed(category, $event)"
          />
        </li>
      </ul>

      <div class="mt-8 pt-6 border-t border-(--aui-color-border) flex justify-end">
        <BaseButton data-test="save-relaxed" :disabled="!loaded" :loading="relaxedSetting.saving.value" @click="saveRelaxed">
          {{ $t('settings.chatApprovalSettings.save') }}
        </BaseButton>
      </div>
    </section>

    <section class="bg-autobot-bg-secondary rounded-lg shadow-xs border border-(--aui-color-border) p-6" data-test="auto-approve-section">
      <h2 class="text-lg font-semibold text-(--aui-color-text) mb-2">{{ $t('settings.chatApprovalSettings.autoApproveTitle') }}</h2>
      <p class="text-sm text-(--aui-color-text-muted) mb-4">{{ $t('settings.chatApprovalSettings.autoApproveHelp') }}</p>

      <BaseAlert
        variant="warning"
        class="mb-4"
        data-test="auto-approve-risk"
        :message="$t('settings.chatApprovalSettings.autoApproveRisk')"
      />
      <SettingConflictAlert v-if="autoSetting.conflict.value" class="mb-4" @reload="load" />
      <BaseAlert
        v-if="autoSetting.saved.value"
        variant="success"
        class="mb-4"
        :message="$t('settings.chatApprovalSettings.saved')"
      />

      <div class="flex items-center justify-between">
        <span class="text-sm font-medium text-(--aui-color-text)">{{ $t('settings.chatApprovalSettings.autoApproveLabel') }}</span>
        <BaseSwitch
          :model-value="autoApprove"
          :disabled="!loaded"
          @update:model-value="setAutoApprove"
          data-test="auto-approve-switch"
          :label="$t('settings.chatApprovalSettings.autoApproveLabel')"
        />
      </div>

      <div class="mt-8 pt-6 border-t border-(--aui-color-border) flex justify-end">
        <BaseButton data-test="save-auto-approve" :disabled="!loaded" :loading="autoSetting.saving.value" @click="saveAutoApprove">
          {{ $t('settings.chatApprovalSettings.save') }}
        </BaseButton>
      </div>
    </section>
  </div>
</template>
