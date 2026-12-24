<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2026 mrveiss -->
<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useTranscriberApi, type TranscriptVersion } from '@/composables/transcriber/useTranscriberApi'
import { createLogger } from '@/utils/debugUtils'

const props = defineProps<{
  recordingId: number
  /** Bumped by the parent when a run has ended: it may have added a version. */
  revision?: number
  /** Asked before the transcript is replaced; false keeps it. */
  mayReplace?: () => Promise<boolean>
}>()
const emit = defineEmits<{
  (e: 'restored'): void
  /** True while the shown transcript is being replaced. */
  (e: 'replacing', active: boolean): void
}>()

const { t } = useI18n()
const api = useTranscriberApi()
const logger = createLogger('TranscriptVersions')
/** Newest first. Runs that never finished leave gaps in the stored numbers, so a label counts the list instead. */
const versions = ref<TranscriptVersion[]>([])
const failed = ref(false)

async function load() {
  try {
    versions.value = (await api.listVersions(props.recordingId)) ?? []
  } catch (err) {
    failed.value = true
    logger.warn('Failed to list transcript versions', err)
  }
}

async function restore(version: number) {
  if (props.mayReplace && !(await props.mayReplace())) return
  failed.value = false
  emit('replacing', true)
  try {
    await api.restoreVersion(props.recordingId, version)
    emit('restored')
    await load()
  } catch (err) {
    failed.value = true
    logger.error('Failed to restore a transcript version', err)
  } finally {
    emit('replacing', false)
  }
}

watch(() => props.revision, load)
onMounted(load)
</script>

<template>
  <p v-if="failed" role="alert">{{ t('transcriber.versions.failed') }}</p>
  <details v-if="versions.length > 1" class="transcript-versions">
    <summary>{{ t('transcriber.versions.title') }}</summary>
    <ul>
      <li v-for="(item, index) in versions" :key="item.version">
        <span>{{ t('transcriber.versions.item', { version: versions.length - index }) }}</span>
        <span v-if="item.engine_used">{{ item.engine_used }}</span>
        <span v-if="item.is_current">{{ t('transcriber.versions.current') }}</span>
        <button v-else type="button" class="btn btn-sm restore-version" @click="restore(item.version)">
          {{ t('transcriber.versions.restore') }}
        </button>
      </li>
    </ul>
  </details>
</template>

<style scoped>
.transcript-versions li {
  display: flex;
  flex-wrap: wrap;
  gap: 0.75rem;
  align-items: center;
}
</style>
