// AutoBot - AI-Powered Automation Platform
// Copyright (c) 2025 mrveiss
// Author: mrveiss

<script setup lang="ts">
import { BaseButton, BaseDropZone, BaseModal, httpErrorText, isHttpError, saveTextFile } from '@autobot/ui'
/**
 * VisionAnalysisModal — Modal dialog for image analysis from the chat input.
 *
 * Provides upload, intent selection, analysis results, and "Send to Chat"
 * to insert results into the conversation. Issue #1242.
 */

import Icon from '@/components/ui/Icon.vue'
import { formatFileSize } from '@/utils/formatHelpers'
import { ref, computed, onUnmounted } from 'vue'
import { useI18n } from 'vue-i18n'
import { createLogger } from '@/utils/debugUtils'
import { useFileRefusalText } from '@/composables/useFileRefusalText'
import { processImage } from '@/composables/useVisionApi'
import type { ProcessingIntent, MultiModalResponse } from '@/types/visionMultimodal'

const { t } = useI18n()
const logger = createLogger('VisionAnalysisModal')
const refusalText = useFileRefusalText(() => t('chat.vision.invalidImageFile'))

const emit = defineEmits<{
  (e: 'close'): void
  (e: 'send-to-chat', payload: {
    filename: string
    intent: ProcessingIntent
    question?: string
    result: MultiModalResponse
  }): void
}>()

// File state
const selectedFile = ref<File | null>(null)
const previewUrl = ref<string | null>(null)

// Options
const selectedIntent = ref<ProcessingIntent>('analysis')
const question = ref('')

// Processing state
const processing = ref(false)
const analysisResult = ref<MultiModalResponse | null>(null)
const error = ref<string | null>(null)
const showRawJson = ref(false)

const intentLabels = computed<Record<string, string>>(() => ({
  analysis: t('chat.vision.intentAnalysis'),
  visual_qa: t('chat.vision.intentVisualQA'),
  automation: t('chat.vision.intentAutomation'),
  content_generation: t('chat.vision.intentContentGeneration'),
}))

function selectFile(file: File): void {
  selectedFile.value = file
  analysisResult.value = null
  error.value = null
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  previewUrl.value = URL.createObjectURL(file)
  logger.debug('File selected:', file.name)
}

function clearFile(): void {
  selectedFile.value = null
  if (previewUrl.value) {
    URL.revokeObjectURL(previewUrl.value)
    previewUrl.value = null
  }
  analysisResult.value = null
}

async function analyzeImage(): Promise<void> {
  if (!selectedFile.value) return
  processing.value = true
  error.value = null
  try {
    const q = selectedIntent.value === 'visual_qa'
      ? question.value
      : undefined
    const response = await processImage(selectedFile.value, selectedIntent.value, q)
    analysisResult.value = response
    logger.debug('Analysis complete:', response)
  } catch (err) {
    if (isHttpError(err)) error.value = httpErrorText(err, t('chat.vision.analysisFailed'))
    else error.value = err instanceof Error ? err.message : t('common.unknownError')
    logger.error('Analysis error:', err)
  } finally {
    processing.value = false
  }
}

function sendToChat(): void {
  if (!analysisResult.value || !selectedFile.value) return
  emit('send-to-chat', {
    filename: selectedFile.value.name,
    intent: selectedIntent.value,
    question: selectedIntent.value === 'visual_qa'
      ? question.value
      : undefined,
    result: analysisResult.value,
  })
  emit('close')
}

function exportResults(): void {
  if (!analysisResult.value) return
  saveTextFile(JSON.stringify(analysisResult.value, null, 2), `analysis_${Date.now()}.json`, 'application/json')
}

onUnmounted(() => {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
})
</script>

<template>
  <BaseModal
    :model-value="true"
    :title="$t('chat.vision.title')"
    size="sm"
    :width="640"
    :close-label="$t('ui.modal.closeDialog')"
    @close="emit('close')"
  >
      <!-- Body -->
      <div class="modal-body">
        <!-- Upload Zone -->
        <BaseDropZone
          :variant="selectedFile ? 'overlay' : 'panel'"
          :title="$t('chat.vision.dropPrompt')"
          :hint="$t('chat.vision.formats')"
          :browse-label="$t('ui.fileDrop.browseOne')"
          accept="image/png,image/jpeg,image/webp,image/gif"
          :multiple="false"
          :refusal-text="refusalText"
          @files="selectFile($event[0])"
          @refused="error = refusalText($event[0])"
        >
          <template #icon><Icon name="cloud-upload-alt" /></template>
          <template #default="{ open }">
            <div v-if="selectedFile && previewUrl" class="file-preview">
              <img :src="previewUrl" :alt="$t('chat.vision.preview')" class="preview-image" loading="lazy" />
              <div class="file-info">
                <span class="filename">{{ selectedFile.name }}</span>
                <span class="filesize">{{ formatFileSize(selectedFile.size, { units: ['B', 'KB', 'MB'], decimals: 1, keepTrailingZeros: true, integerBase: true }) }}</span>
              </div>
              <BaseButton variant="outline" size="xs" @click="open">{{ $t('ui.fileDrop.replace') }}</BaseButton>
              <button type="button" @click="clearFile" class="btn-clear" :aria-label="$t('ui.fileDrop.remove', { name: selectedFile.name })">
                <Icon name="times" />
              </button>
            </div>
          </template>
        </BaseDropZone>

        <!-- Options -->
        <div class="options-row">
          <div class="option-group">
            <label>{{ $t('chat.vision.intent') }}</label>
            <select v-model="selectedIntent">
              <option v-for="(label, value) in intentLabels" :key="value" :value="value">{{ label }}</option>
            </select>
          </div>
          <div v-if="selectedIntent === 'visual_qa'" class="option-group flex-1">
            <label>{{ $t('chat.vision.question') }}</label>
            <input
              v-model="question"
              type="text"
              :placeholder="$t('chat.vision.questionPlaceholder')"
            />
          </div>
        </div>

        <!-- Analyze Button -->
        <BaseButton
          @click="analyzeImage"
          :disabled="!selectedFile || processing"
        >
          <Icon :name="processing ? 'spinner' : 'search'" :spin="processing" />
          {{ processing ? $t('chat.vision.analyzing') : $t('chat.vision.analyzeImage') }}
        </BaseButton>

        <!-- Error -->
        <div v-if="error" class="error-banner">
          <Icon name="exclamation-triangle" />
          <span>{{ error }}</span>
          <button @click="error = null" class="error-dismiss">
            <Icon name="times" />
          </button>
        </div>

        <!-- Results -->
        <div v-if="analysisResult" class="results-section">
          <div class="results-header">
            <h4><Icon name="check-circle" /> {{ $t('chat.vision.results') }}</h4>
            <div class="results-meta">
              <span class="meta-badge">
                {{ (analysisResult.confidence * 100).toFixed(1) }}%
              </span>
              <span class="meta-badge">
                {{ analysisResult.processing_time.toFixed(2) }}s
              </span>
              <span v-if="analysisResult.device_used" class="meta-badge">
                {{ analysisResult.device_used }}
              </span>
            </div>
          </div>

          <div class="results-content">
            <!-- Description -->
            <div
              v-if="(analysisResult.result_data as any)?.description"
              class="result-item"
            >
              <span class="result-label">{{ $t('chat.vision.description') }}</span>
              <p class="result-value">
                {{ (analysisResult.result_data as any).description }}
              </p>
            </div>

            <!-- Labels -->
            <div
              v-if="(analysisResult.result_data as any)?.labels?.length"
              class="result-item"
            >
              <span class="result-label">{{ $t('chat.vision.labels') }}</span>
              <div class="tags">
                <span
                  v-for="label in (analysisResult.result_data as any).labels"
                  :key="label"
                  class="tag"
                >{{ label }}</span>
              </div>
            </div>

            <!-- Objects -->
            <div
              v-if="(analysisResult.result_data as any)?.objects?.length"
              class="result-item"
            >
              <span class="result-label">{{ $t('chat.vision.detectedObjects') }}</span>
              <div class="objects-list">
                <div
                  v-for="(obj, idx) in (analysisResult.result_data as any).objects"
                  :key="idx"
                  class="object-row"
                >
                  <span>{{ obj.name || obj.label }}</span>
                  <span v-if="obj.confidence" class="obj-confidence">
                    {{ (obj.confidence * 100).toFixed(0) }}%
                  </span>
                </div>
              </div>
            </div>

            <!-- Raw JSON toggle -->
            <BaseButton variant="ghost" size="xs" @click="showRawJson = !showRawJson">
              <Icon :name="showRawJson ? 'chevron-up' : 'chevron-down'" />
              {{ showRawJson ? $t('chat.vision.hideRawJson') : $t('chat.vision.showRawJson') }}
            </BaseButton>
            <pre v-if="showRawJson" class="json-display">{{
              JSON.stringify(analysisResult, null, 2)
            }}</pre>
          </div>
        </div>
      </div>

    <template #actions>
      <div class="modal-footer">
        <BaseButton variant="secondary" size="sm" @click="exportResults" :disabled="!analysisResult">
          <Icon name="download" /> {{ $t('chat.vision.exportJson') }}
        </BaseButton>
        <div class="footer-right">
          <BaseButton variant="secondary" size="sm" @click="emit('close')">{{ $t('common.cancel') }}</BaseButton>
          <BaseButton size="sm"
            @click="sendToChat"
            :disabled="!analysisResult"
          >
            <Icon name="paper-plane" /> {{ $t('chat.vision.sendToChat') }}
          </BaseButton>
        </div>
      </div>
    </template>
  </BaseModal>
</template>

<style scoped>
/* Body */
.modal-body {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.modal-body > :deep(.aui-btn) {
  align-self: center;
}

/* Drop zone */
.file-preview {
  display: flex;
  align-items: center;
  gap: var(--spacing-3-5);
  padding: var(--spacing-4);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  width: 100%;
}

.preview-image {
  width: 80px;
  height: 80px;
  object-fit: cover;
  border-radius: var(--radius-lg);
  border: 1px solid var(--border-default);
}

.file-info {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
  text-align: left;
}

.filename {
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-primary);
  word-break: break-all;
}

.filesize {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
}

.btn-clear {
  padding: var(--spacing-2);
  background: var(--bg-tertiary);
  color: var(--text-secondary);
  border: none;
  border-radius: var(--radius-md);
  cursor: pointer;
}

.btn-clear:hover {
  background: var(--color-error-bg);
  color: var(--alert-text);
}

/* Options */
.options-row {
  display: flex;
  gap: var(--spacing-3);
  flex-wrap: wrap;
}

.option-group {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1-5);
  min-width: 160px;
}

.option-group label {
  font-size: var(--text-xs);
  font-weight: 500;
  color: var(--text-secondary);
}

.option-group select,
.option-group input {
  padding: var(--spacing-2) var(--spacing-3);
  background: var(--bg-tertiary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-md);
  font-size: var(--text-sm);
  color: var(--text-primary);
}

.option-group select:focus,
.option-group input:focus {
  outline: none;
  border-color: var(--color-primary);
}
.option-group select:focus-visible,
.option-group input:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

/* Error */
.error-banner {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  padding: var(--spacing-2-5) var(--spacing-3-5);
  background: var(--color-error-bg);
  border: 1px solid var(--color-error-border, var(--color-error));
  border-radius: var(--radius-lg);
  color: var(--alert-text);
  font-size: var(--text-sm);
}

.error-dismiss {
  margin-left: auto;
  background: none;
  border: none;
  color: inherit;
  cursor: pointer;
}

/* Results */
.results-section {
  background: var(--bg-tertiary);
  border-radius: var(--radius-xl);
  overflow: hidden;
}

.results-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-3) var(--spacing-4);
  background: var(--color-success-bg);
}

.results-header h4 {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--ok-fg);
  display: flex;
  align-items: center;
  gap: var(--spacing-1-5);
}

.results-meta {
  display: flex;
  gap: var(--spacing-2);
}

.meta-badge {
  font-size: var(--text-xs);
  padding: 3px 8px;
  border-radius: var(--radius-default);
  background: var(--bg-secondary);
  color: var(--text-secondary);
}

.results-content {
  padding: var(--spacing-4);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
}

.result-item {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.result-label {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.result-value {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-primary);
  line-height: 1.5;
}

.tags {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-1);
}

.tag {
  font-size: var(--text-xs);
  padding: 3px 8px;
  background: var(--color-primary-bg, rgba(59, 130, 246, 0.1));
  color: var(--color-primary);
  border-radius: var(--radius-xl);
}

.objects-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.object-row {
  display: flex;
  justify-content: space-between;
  padding: var(--spacing-1-5) var(--spacing-2-5);
  background: var(--bg-secondary);
  border-radius: var(--radius-default);
  font-size: var(--text-sm);
  color: var(--text-primary);
}

.obj-confidence {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
}

.json-display {
  padding: var(--spacing-3);
  background: var(--bg-secondary);
  border-radius: var(--radius-md);
  font-size: var(--text-xs);
  color: var(--text-secondary);
  overflow-x: auto;
  max-height: 200px;
  margin: var(--spacing-0);
}

/* Footer */
.modal-footer {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
}

.footer-right {
  display: flex;
  gap: var(--spacing-2);
}

</style>
