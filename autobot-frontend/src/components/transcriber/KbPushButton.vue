<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025-2026 mrveiss -->
<script setup lang="ts">
import { BaseBadge, BaseButton, isHttpError } from '@autobot/ui'
import { computed, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { failureKey } from '@/composables/transcriber/failureReason'
import { useKbCollections } from '@/composables/transcriber/useKbCollections'
import { useKbStatus } from '@/composables/transcriber/useKbStatus'
import { useRunPolling } from '@/composables/transcriber/useRunPolling'
import { useTranscriberApi, type KbPushResult } from '@/composables/transcriber/useTranscriberApi'
import { useUserStore } from '@/stores/useUserStore'
import { createLogger } from '@/utils/debugUtils'

const logger = createLogger('KbPushButton')
const { t } = useI18n()
const props = defineProps<{
  recordingId: number
  /** The background run stored the transcript but could not add it (#23731). */
  addFailed?: boolean
  /** The recording's `failure_reason`, when `addFailed`. */
  failureReason?: string | null
}>()
const emit = defineEmits<{ (e: 'pushed'): void }>()
const api = useTranscriberApi()
const userStore = useUserStore()
const { status, refresh } = useKbStatus(props.recordingId)
const { collections, failed: collectionsFailed, load } = useKbCollections()

const pushing = ref(false)
const showForm = ref(false)
const collectionId = ref('') // '' is no collection
const result = ref<KbPushResult | null>(null)
const pushFailed = ref(false)
/** The server refused because the background run is adding this recording right now (409). */
const beingAdded = ref(false)

// Its end is not announced: the state is read until it shows as added, or the add is reported failed.
useRunPolling(computed(() => beingAdded.value && !status.value?.pushed), async () => {
  await refresh()
  if (status.value?.pushed) {
    beingAdded.value = false
    showForm.value = false
  }
  emit('pushed') // the parent reads the recording again: a failed add is recorded there
})
watch(
  () => props.addFailed,
  (failed) => {
    if (failed) beingAdded.value = false
  },
)

const failedText = computed(() => t(failureKey({ failure_stage: 'KnowledgeBase', failure_reason: props.failureReason })))

/** What the last push did, from its counts: `partial` and `failed` are answers, not exceptions (#17533). */
const messages = computed(() => {
  const outcome = result.value
  if (!outcome) return []
  const { status: kind, segments, indexed, duplicate, failed, collection } = outcome
  // The recording's own reason, once the parent has read it, says more than "nothing was added".
  if (kind === 'failed') return props.addFailed ? [] : [{ bad: true, text: t('transcriber.kbPush.allFailed') }]
  if (kind === 'ok') {
    const text = segments
      ? t('transcriber.kbPush.added', { indexed, duplicate })
      : t('transcriber.kbPush.alreadyStored')
    return [{ bad: false, text }]
  }
  const list = []
  if (failed) {
    const parts = { added: segments - failed, total: segments }
    list.push({ bad: true, text: t('transcriber.kbPush.partialFailed', parts) })
  }
  const joined = collection.added + collection.already_present
  // A transcript stored only in part has not been offered to the collection yet: it was not "not found".
  if (collectionId.value && (collection.missing || (!joined && !failed))) {
    list.push({ bad: true, text: t('transcriber.kbPush.collectionNotJoined') })
  }
  return list
})

function toggleForm() {
  showForm.value = !showForm.value
}

async function push() {
  pushing.value = true
  pushFailed.value = false
  beingAdded.value = false
  result.value = null
  try {
    result.value = await api.kbPush(props.recordingId, collectionId.value || undefined)
    await refresh()
    if (result.value?.status === 'ok') showForm.value = false
    emit('pushed')
  } catch (err) {
    if (isHttpError(err) && err.status === 409) {
      beingAdded.value = true
      await refresh()
    } else {
      logger.error('KB push failed', err)
      pushFailed.value = true
    }
  } finally {
    pushing.value = false
  }
}

onMounted(() => {
  void refresh()
  // Collections are managed by admins: the list route refuses anyone else.
  if (userStore.isAdmin) void load()
})
</script>

<template>
  <div class="kb-push flex flex-col items-start gap-1">
    <div v-if="addFailed" class="kb-add-failed flex flex-wrap items-center gap-2" role="alert">
      <span class="text-sm text-autobot-error">{{ failedText }}</span>
      <BaseButton class="kb-retry" size="sm" :loading="pushing" @click="push">{{ t('common.retry') }}</BaseButton>
    </div>
    <div class="flex flex-wrap items-center gap-2">
      <BaseBadge v-if="status?.pushed" class="kb-pushed-badge" variant="info">
        {{ t('transcriber.kbPush.inKnowledgeBase') }}
      </BaseBadge>
      <BaseButton
        class="kb-toggle"
        :variant="status?.pushed ? 'link' : 'outline'"
        size="sm"
        :aria-expanded="showForm"
        @click="toggleForm"
      >
        {{ status?.pushed ? t('transcriber.kbPush.reindex') : t('transcriber.kbPush.push') }}
      </BaseButton>
    </div>
    <div v-if="showForm" class="kb-push-form flex flex-wrap items-center gap-2">
      <label v-if="collections.length" class="flex items-center gap-2 text-sm">
        {{ t('transcriber.kbPush.collection') }}
        <select v-model="collectionId" class="rounded border border-autobot-border bg-autobot-bg-card p-1">
          <option value="">{{ t('transcriber.kbPush.noCollection') }}</option>
          <option v-for="item in collections" :key="item.id" :value="item.id">{{ item.name }}</option>
        </select>
      </label>
      <p v-if="collectionsFailed" class="text-sm text-autobot-error" role="alert">
        {{ t('transcriber.kbPush.collectionsFailed') }}
      </p>
      <BaseButton class="kb-confirm" size="sm" :disabled="pushing" @click="push">
        {{ pushing ? t('transcriber.kbPush.pushing') : t('transcriber.kbPush.confirm') }}
      </BaseButton>
    </div>
    <p v-if="beingAdded" class="kb-being-added text-sm text-autobot-text-secondary" role="status">
      {{ t('transcriber.kbPush.beingAdded') }}
    </p>
    <p v-if="pushFailed" class="text-sm text-autobot-error" role="alert">{{ t('transcriber.kbPush.pushFailed') }}</p>
    <p
      v-for="message in messages"
      :key="message.text"
      class="kb-outcome text-sm"
      :class="message.bad ? 'text-autobot-error' : 'text-autobot-text-secondary'"
      :role="message.bad ? 'alert' : 'status'"
    >
      {{ message.text }}
    </p>
  </div>
</template>
