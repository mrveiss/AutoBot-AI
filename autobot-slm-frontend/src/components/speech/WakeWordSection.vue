<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- The installation's wake words, threshold, cooldown and on/off switch (#20976). -->
<script setup lang="ts">
import { computed, onMounted, ref } from 'vue'
import { useI18n } from 'vue-i18n'
import { BaseAlert, BaseButton, BaseInput, BaseSwitch, isHttpError } from '@autobot/ui'
import { useWakeWordApi, type WakeWordSettings } from '@/composables/useWakeWordApi'

const { t } = useI18n()
const api = useWakeWordApi()
const text = (key: string) => t(`settings.admin.wakeWordSettings.${key}`)

const saved = ref<WakeWordSettings | null>(null)
const words = ref<string[]>([])
const newWord = ref('')
const threshold = ref('')
const cooldown = ref('')
const busy = ref(false)
const error = ref('')

const inRange = (value: string, max: number) => value.trim() !== '' && Number(value) >= 0 && Number(value) <= max
const valid = computed(() => inRange(threshold.value, 1) && inRange(cooldown.value, Number.MAX_VALUE))
const changed = computed(
  () =>
    !!saved.value &&
    (Number(threshold.value) !== saved.value.confidence_threshold ||
      Number(cooldown.value) !== saved.value.cooldown_seconds),
)

/**
 * A 403 carries the server's own sentence (#24187), and so does a 503 on a change: it says what is missing.
 * Every other refusal is told by its status.
 */
function failure(e: unknown, refused: string, fallback: string): string {
  if (!isHttpError(e)) return text(fallback)
  const isChange = fallback !== 'failedToLoad'
  if (e.detail && (e.status === 403 || (e.status === 503 && isChange))) return e.detail
  if (e.status === 400 || e.status === 422) return text(refused)
  if (e.status === 404) return text('notFound')
  if (e.status === 503) return text('unavailable')
  return text(fallback)
}

function showNumbers(config: WakeWordSettings): void {
  saved.value = config
  threshold.value = String(config.confidence_threshold)
  cooldown.value = String(config.cooldown_seconds)
}

async function run(action: () => Promise<void>, refused: string, fallback = 'failedToSave'): Promise<void> {
  busy.value = true
  error.value = ''
  try {
    await action()
  } catch (e: unknown) {
    error.value = failure(e, refused, fallback)
  } finally {
    busy.value = false
  }
}

const load = () =>
  run(
    async () => {
      const [config, list] = await Promise.all([api.getConfig(), api.getWords()])
      words.value = list.wake_words
      showNumbers(config)
    },
    'refused',
    'failedToLoad',
  )

const add = () =>
  run(async () => {
    const answer = await api.addWord(newWord.value)
    words.value = answer.wake_words
    if (answer.success) newWord.value = ''
    else error.value = text('exists')
  }, 'wordLength')

const remove = (word: string) =>
  run(async () => {
    words.value = (await api.removeWord(word)).wake_words
  }, 'lastWord')

const save = () =>
  run(async () => {
    const changes = { confidence_threshold: Number(threshold.value), cooldown_seconds: Number(cooldown.value) }
    showNumbers(await api.saveConfig(changes))
  }, 'refused')

/** The switch shows the saved value, so it moves only after the answer. */
const toggle = (next: boolean) =>
  run(async () => {
    const { enabled } = await api.setEnabled(next)
    if (saved.value) saved.value = { ...saved.value, enabled }
  }, 'refused')

onMounted(load)
</script>

<template>
  <section data-test="wake-word" class="bg-autobot-bg-secondary border border-autobot-border rounded-lg p-6 space-y-4">
    <h3 class="text-sm font-semibold text-autobot-text-primary">{{ text('title') }}</h3>
    <p class="text-sm text-autobot-text-secondary">{{ text('notUsedYet') }}</p>
    <BaseAlert v-if="error" variant="error" :message="error" data-test="wake-word-error" />
    <BaseButton v-if="!saved" data-test="wake-word-retry" :disabled="busy" @click="load">{{ text('retry') }}</BaseButton>
    <template v-else>
      <div class="flex items-center justify-between">
        <span class="text-sm text-autobot-text-primary">{{ text('enabled') }}</span>
        <BaseSwitch :model-value="saved.enabled" :label="text('enabled')" :disabled="busy" @update:model-value="toggle" />
      </div>
      <ul class="space-y-2">
        <li v-for="word in words" :key="word" data-test="wake-word-item" class="flex items-center justify-between">
          <span class="text-sm text-autobot-text-primary">{{ word }}</span>
          <BaseButton
            variant="secondary"
            size="sm"
            data-test="wake-word-remove"
            :aria-label="t('settings.admin.wakeWordSettings.removeWord', { word })"
            :disabled="busy"
            @click="remove(word)"
          >
            {{ text('remove') }}
          </BaseButton>
        </li>
      </ul>
      <form class="flex items-end gap-2" data-test="wake-word-add" @submit.prevent="add">
        <BaseInput v-model="newWord" :label="text('newWord')" :disabled="busy" />
        <BaseButton type="submit" :disabled="busy || !newWord.trim()">{{ text('add') }}</BaseButton>
      </form>
      <form class="space-y-2" data-test="wake-word-config" @submit.prevent="save">
        <BaseInput v-model="threshold" type="number" step="any" :label="text('threshold')" :disabled="busy" />
        <BaseInput v-model="cooldown" type="number" step="any" :label="text('cooldown')" :disabled="busy" />
        <p v-if="!valid" role="alert" class="text-sm text-autobot-warning">{{ text('outOfRange') }}</p>
        <BaseButton type="submit" data-test="wake-word-save" :disabled="busy || !changed || !valid">
          {{ text('save') }}
        </BaseButton>
      </form>
    </template>
  </section>
</template>
