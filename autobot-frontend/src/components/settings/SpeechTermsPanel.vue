<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!--
  The user's own names and project terms, a hint to speech recognition (#20099). Where an external provider is chosen
  this says that the terms are not sent to it. Nothing can be changed until the stored list has been read, so a
  failed read never ends in a save that replaces it.
-->
<script setup lang="ts">
import { computed, nextTick, onMounted, ref, useId } from 'vue'
import { getApiBase } from '@/config/ssot-config'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('SpeechTermsPanel')
const inputId = `speech-term-${useId()}`
const hintId = `speech-terms-hint-${useId()}`

interface SpeechTerms {
  terms: string[]
  max_terms: number
  max_chars: number
}
const stored = ref<SpeechTerms | null>(null)
const external = ref(false)
const draft = ref('')
const saving = ref(false)
const errorKey = ref('')
const input = ref<HTMLInputElement | null>(null)

const full = computed(() => !!stored.value && stored.value.terms.length >= stored.value.max_terms)
const canAdd = computed(() => !!stored.value && !saving.value && !full.value && !!draft.value.trim())

const url = () => `${getApiBase()}/users/me/speech-terms`

async function load(): Promise<void> {
  errorKey.value = ''
  try {
    stored.value = await apiClient.get<SpeechTerms>(url())
  } catch (error) {
    errorKey.value = 'speechTerms.loadFailed'
    logger.warn('Could not read the speech terms', error)
  }
}

async function readProvider(): Promise<void> {
  try {
    const setup = await apiClient.get<{ external?: boolean }>(`${getApiBase()}/voice/speech-setup/status`)
    external.value = !!setup?.external
  } catch (error) {
    logger.warn('Could not read which speech recognition is used', error)
  }
}

async function save(terms: string[]): Promise<boolean> {
  saving.value = true
  errorKey.value = ''
  try {
    stored.value = await apiClient.put<SpeechTerms>(url(), { terms })
    return true
  } catch {
    errorKey.value = 'speechTerms.saveFailed'
    logger.warn('Could not save the speech terms') // the error may quote the terms: it is not logged
    return false
  } finally {
    saving.value = false
  }
}

async function add(): Promise<void> {
  if (!canAdd.value || !stored.value) return
  const submitted = draft.value
  const saved = await save([...stored.value.terms, submitted.trim()])
  if (saved && draft.value === submitted) draft.value = '' // what was typed during the save stays
}

async function remove(term: string): Promise<void> {
  if (!stored.value || saving.value) return
  await save(stored.value.terms.filter((kept) => kept !== term))
  await nextTick() // the input is enabled again once the shorter list is shown
  input.value?.focus() // the button that had the focus is gone
}

onMounted(() => Promise.all([load(), readProvider()]))
</script>

<template>
  <section class="px-[var(--spacing-md)] pb-[var(--spacing-sm)]" data-testid="speech-terms">
    <h4 class="m-0">{{ $t('speechTerms.title') }}</h4>
    <p :id="hintId" class="text-sm text-secondary">{{ $t('speechTerms.hint') }}</p>
    <p v-if="external" class="text-sm" data-testid="speech-terms-not-sent">{{ $t('speechTerms.external') }}</p>

    <ul v-if="stored?.terms.length" class="m-0 list-none p-0">
      <li v-for="term in stored.terms" :key="term" class="flex items-center justify-between gap-2">
        <span class="break-all">{{ term }}</span>
        <button
          type="button"
          class="cancel-btn"
          :disabled="saving"
          :aria-label="$t('speechTerms.removeNamed', { term })"
          @click="remove(term)"
        >
          {{ $t('speechTerms.remove') }}
        </button>
      </li>
    </ul>
    <p v-else-if="stored" class="text-sm text-secondary">{{ $t('speechTerms.empty') }}</p>

    <form class="flex flex-wrap items-end gap-2" @submit.prevent="add">
      <label :for="inputId" class="text-sm">{{ $t('speechTerms.newTerm') }}</label>
      <input
        :id="inputId"
        ref="input"
        v-model="draft"
        type="text"
        class="form-input"
        :maxlength="stored?.max_chars"
        :aria-describedby="hintId"
        :disabled="!stored || full"
      />
      <button type="submit" class="submit-btn" :disabled="!canAdd">{{ $t('speechTerms.add') }}</button>
    </form>
    <p v-if="full && stored" class="text-sm text-secondary">{{ $t('speechTerms.full', { max: stored.max_terms }) }}</p>
    <p v-if="errorKey" class="text-sm" role="alert">{{ $t(errorKey) }}</p>
    <button v-if="errorKey && !stored" type="button" class="cancel-btn" data-testid="speech-terms-retry" @click="load">
      {{ $t('common.retry') }}
    </button>
  </section>
</template>
