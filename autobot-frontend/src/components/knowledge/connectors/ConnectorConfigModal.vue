<script setup lang="ts">
/**
 * ConnectorConfigModal - Create/edit connector wizard (Issue #1255)
 *
 * Multi-step wizard:
 *  1. Type selection (file_server, web_crawler, database)
 *  2. Configuration (dynamic form per type)
 *  3. Schedule & verification mode
 *  4. Name, test connection, save
 */

import { ref, computed, watch } from 'vue'
import { connectorScheduleOptions } from './connectorScheduleOptions'
import type {
  ConnectorConfig,
  ConnectorType
} from '@/types/knowledgeBase'
import { knowledgeRepository } from '@/models/repositories/KnowledgeRepository'
import { BaseModal, BaseButton } from '@autobot/ui'
import ConnectorOAuthButton from '@/components/knowledge/connectors/ConnectorOAuthButton.vue'
import { createLogger } from '@/utils/debugUtils'
import { useI18n } from 'vue-i18n'

const logger = createLogger('ConnectorConfigModal')
const { t } = useI18n()

const props = defineProps<{
  modelValue: boolean
  editConnector: ConnectorConfig | null
}>()

const emit = defineEmits<{
  'update:modelValue': [value: boolean]
  saved: [config: ConnectorConfig, syncStarted: boolean]
}>()

// =========================================================================
// Wizard State
// =========================================================================

const currentStep = ref(1)
const totalSteps = 4
const saving = ref(false)
const testing = ref(false)
const testResult = ref<{ success: boolean; message: string } | null>(null)
const saveError = ref<string | null>(null)

// Form fields
const connectorType = ref<ConnectorType>('file_server')
const connectorName = ref('')
const verificationMode = ref<'autonomous' | 'collaborative'>('autonomous')
const scheduleCron = ref<string | null>(null)
const scheduleOption = ref('manual')
const enabled = ref(true)
const syncNow = ref(true)

// File server config
const fsBasePath = ref('')
const fsIncludePatterns = ref('')
const fsExcludePatterns = ref('')
const fsMaxFileSizeMb = ref(50)

// Web crawler config
const wcUrls = ref('')
const wcMaxDepth = ref(3)

// Database config
const dbConnectionString = ref('')
const dbQuery = ref('')
const dbIdColumn = ref('id')
const dbContentColumns = ref('')
const dbTimestampColumn = ref('')

// Google Drive config (Issue #9003)
const gdSourceType = ref<'mydrive' | 'shared'>('mydrive')
const gdDriveId = ref('')
const gdFolderId = ref('')
const gdSyncSubfolders = ref(true)
const gdMaxFileSizeMb = ref(100)
// OAuth secret reference captured from the Connect flow (ADR-007 §10).
const gdSecretId = ref<string | null>(null)
const gdOAuthError = ref<string | null>(null)
// Scopes requested for Google Drive read-only access.
const GDRIVE_SCOPES = ['https://www.googleapis.com/auth/drive.readonly']

// OneDrive / SharePoint config (Issue #9004)
const odSourceType = ref<'onedrive' | 'sharepoint'>('onedrive')
const odSiteId = ref('')
const odDriveId = ref('')
const odFolderPath = ref('')
const odSyncSubfolders = ref(true)
const odMaxFileSizeMb = ref(100)
// OAuth secret reference captured from the Microsoft Connect flow (ADR-007 §10).
const odSecretId = ref<string | null>(null)
const odOAuthError = ref<string | null>(null)
// Scopes requested for Microsoft Graph read-only access.
const ONEDRIVE_SCOPES = ['offline_access', 'Files.Read.All', 'Sites.Read.All']

// GitLab config (Issue #9011) — self-hosted, direct personal-access-token auth.
const glUrl = ref('https://gitlab.com')
const glToken = ref('')
const glProjectIds = ref('')
const glSyncIssues = ref(true)
const glSyncMergeRequests = ref(true)
const glSyncFiles = ref(false)

// Gitea / Forgejo config (Issue #9011) — identical API, direct token auth.
const gtUrl = ref('')
const gtToken = ref('')
const gtRepos = ref('')
const gtSyncIssues = ref(true)
const gtSyncMergeRequests = ref(true)
const gtSyncFiles = ref(false)

const isEditing = computed(() => props.editConnector !== null)

const modalTitle = computed(() =>
  isEditing.value ? t('knowledge.connectors.config.editTitle') : t('knowledge.connectors.config.addTitle')
)

// =========================================================================
// Type Definitions for Wizard Cards
// =========================================================================

const typeCards = computed(() => [
  {
    type: 'file_server' as ConnectorType,
    label: t('knowledge.connectors.config.typeFileServer'),
    description: t('knowledge.connectors.config.typeFileServerDesc')
  },
  {
    type: 'web_crawler' as ConnectorType,
    label: t('knowledge.connectors.config.typeWebCrawler'),
    description: t('knowledge.connectors.config.typeWebCrawlerDesc')
  },
  {
    type: 'database' as ConnectorType,
    label: t('knowledge.connectors.config.typeDatabase'),
    description: t('knowledge.connectors.config.typeDatabaseDesc')
  },
  {
    type: 'gdrive' as ConnectorType,
    label: t('knowledge.connectors.config.typeGdrive'),
    description: t('knowledge.connectors.config.typeGdriveDesc')
  },
  {
    type: 'onedrive' as ConnectorType,
    label: t('knowledge.connectors.config.typeOnedrive'),
    description: t('knowledge.connectors.config.typeOnedriveDesc')
  },
  {
    type: 'gitlab' as ConnectorType,
    label: t('knowledge.connectors.config.typeGitlab'),
    description: t('knowledge.connectors.config.typeGitlabDesc')
  },
  {
    type: 'gitea' as ConnectorType,
    label: t('knowledge.connectors.config.typeGitea'),
    description: t('knowledge.connectors.config.typeGiteaDesc')
  },
  {
    type: 'forgejo' as ConnectorType,
    label: t('knowledge.connectors.config.typeForgejo'),
    description: t('knowledge.connectors.config.typeForgejoDesc')
  }
])

const scheduleOptions = computed(() => connectorScheduleOptions(t))

// =========================================================================
// Populate form when editing
// =========================================================================

watch(
  () => props.modelValue,
  (open) => {
    if (!open) return
    resetForm()

    if (props.editConnector) {
      populateFromConfig(props.editConnector)
      // Skip type selection when editing
      currentStep.value = 2
    }
  }
)

function populateFromConfig(cfg: ConnectorConfig) {
  connectorType.value = cfg.connector_type
  connectorName.value = cfg.name
  verificationMode.value = cfg.verification_mode
  enabled.value = cfg.enabled
  scheduleCron.value = cfg.schedule_cron

  // Reverse-map cron to schedule option
  const match = scheduleOptions.value.find(o => o.cron === cfg.schedule_cron)
  scheduleOption.value = match ? match.value : 'manual'

  const c = cfg.config || {}
  switch (cfg.connector_type) {
    case 'file_server':
      fsBasePath.value = c.base_path || ''
      fsIncludePatterns.value = (cfg.include_patterns || []).join(', ')
      fsExcludePatterns.value = (cfg.exclude_patterns || []).join(', ')
      fsMaxFileSizeMb.value = c.max_file_size_mb ?? 50
      break
    case 'web_crawler':
      wcUrls.value = (c.urls || []).join('\n')
      wcMaxDepth.value = c.max_depth ?? 3
      break
    case 'database':
      dbConnectionString.value = '' // a credential is never served back; blank keeps the stored one
      dbQuery.value = c.query || ''
      dbIdColumn.value = c.id_column || 'id'
      dbContentColumns.value = (c.content_columns || []).join(', ')
      dbTimestampColumn.value = c.timestamp_column || ''
      break
    case 'gdrive':
      gdSourceType.value = c.source_type === 'shared' ? 'shared' : 'mydrive'
      gdDriveId.value = c.drive_id || ''
      gdFolderId.value = c.folder_id || ''
      gdSyncSubfolders.value = c.sync_subfolders ?? true
      gdMaxFileSizeMb.value = c.max_file_size_mb ?? 100
      break
    case 'onedrive':
      odSourceType.value = c.source_type === 'sharepoint' ? 'sharepoint' : 'onedrive'
      odSiteId.value = c.site_id || ''
      odDriveId.value = c.drive_id || ''
      odFolderPath.value = c.folder_path || ''
      odSyncSubfolders.value = c.sync_subfolders ?? true
      odMaxFileSizeMb.value = c.max_file_size_mb ?? 100
      break
    case 'gitlab':
      glUrl.value = c.gitlab_url || 'https://gitlab.com'
      glToken.value = '' // a credential is never served back; blank keeps the stored one
      glProjectIds.value = (c.project_ids || []).join(', ')
      glSyncIssues.value = c.sync_issues ?? true
      glSyncMergeRequests.value = c.sync_merge_requests ?? true
      glSyncFiles.value = c.sync_files ?? false
      break
    case 'gitea':
    case 'forgejo':
      gtUrl.value = c.gitea_url || ''
      gtToken.value = ''
      gtRepos.value = (c.repos || []).join(', ')
      gtSyncIssues.value = c.sync_issues ?? true
      gtSyncMergeRequests.value = c.sync_merge_requests ?? true
      gtSyncFiles.value = c.sync_files ?? false
      break
  }
}

function resetForm() {
  currentStep.value = 1
  connectorType.value = 'file_server'
  connectorName.value = ''
  verificationMode.value = 'autonomous'
  scheduleOption.value = 'manual'
  scheduleCron.value = null
  enabled.value = true
  syncNow.value = true
  saving.value = false
  testing.value = false
  testResult.value = null
  saveError.value = null

  fsBasePath.value = ''
  fsIncludePatterns.value = ''
  fsExcludePatterns.value = ''
  fsMaxFileSizeMb.value = 50

  wcUrls.value = ''
  wcMaxDepth.value = 3

  dbConnectionString.value = ''
  dbQuery.value = ''
  dbIdColumn.value = 'id'
  dbContentColumns.value = ''
  dbTimestampColumn.value = ''

  gdSourceType.value = 'mydrive'
  gdDriveId.value = ''
  gdFolderId.value = ''
  gdSyncSubfolders.value = true
  gdMaxFileSizeMb.value = 100
  gdSecretId.value = null
  gdOAuthError.value = null

  odSourceType.value = 'onedrive'
  odSiteId.value = ''
  odDriveId.value = ''
  odFolderPath.value = ''
  odSyncSubfolders.value = true
  odMaxFileSizeMb.value = 100
  odSecretId.value = null
  odOAuthError.value = null

  glUrl.value = 'https://gitlab.com'
  glToken.value = ''
  glProjectIds.value = ''
  glSyncIssues.value = true
  glSyncMergeRequests.value = true
  glSyncFiles.value = false

  gtUrl.value = ''
  gtToken.value = ''
  gtRepos.value = ''
  gtSyncIssues.value = true
  gtSyncMergeRequests.value = true
  gtSyncFiles.value = false
}

// =========================================================================
// Build Config
// =========================================================================

function buildPayload(): Partial<ConnectorConfig> & { sync_now?: boolean; secret_id?: string } {
  const base: Partial<ConnectorConfig> & { sync_now?: boolean; secret_id?: string } = {
    connector_type: connectorType.value,
    name: connectorName.value,
    verification_mode: verificationMode.value,
    schedule_cron: scheduleCron.value,
    enabled: enabled.value,
    ...(isEditing.value ? {} : { sync_now: syncNow.value })
  }

  switch (connectorType.value) {
    case 'file_server':
      base.config = {
        base_path: fsBasePath.value,
        max_file_size_mb: fsMaxFileSizeMb.value
      }
      base.include_patterns = splitTags(fsIncludePatterns.value)
      base.exclude_patterns = splitTags(fsExcludePatterns.value)
      break
    case 'web_crawler':
      base.config = {
        urls: wcUrls.value.split('\n').map(u => u.trim()).filter(Boolean),
        max_depth: wcMaxDepth.value
      }
      break
    case 'database':
      base.config = {
        ...(dbConnectionString.value ? { connection_string: dbConnectionString.value } : {}), // blank = keep (#22629)
        query: dbQuery.value,
        id_column: dbIdColumn.value,
        content_columns: splitTags(dbContentColumns.value),
        timestamp_column: dbTimestampColumn.value || undefined
      }
      break
    case 'gdrive':
      base.config = {
        source_type: gdSourceType.value,
        drive_id: gdSourceType.value === 'shared' ? gdDriveId.value : undefined,
        folder_id: gdFolderId.value || undefined,
        sync_subfolders: gdSyncSubfolders.value,
        max_file_size_mb: gdMaxFileSizeMb.value
      }
      // The token never touches the frontend; attach the OAuth secret by reference.
      if (gdSecretId.value) base.secret_id = gdSecretId.value
      break
    case 'onedrive':
      base.config = {
        source_type: odSourceType.value,
        site_id: odSourceType.value === 'sharepoint' ? odSiteId.value : undefined,
        drive_id: odDriveId.value || undefined,
        folder_path: odFolderPath.value || undefined,
        sync_subfolders: odSyncSubfolders.value,
        max_file_size_mb: odMaxFileSizeMb.value
      }
      // The token never touches the frontend; attach the OAuth secret by reference.
      if (odSecretId.value) base.secret_id = odSecretId.value
      break
    case 'gitlab':
      // Self-hosted token connectors send the PAT as the auth schema's `key`; the backend
      // persists it via the credential store (no secret_id / OAuth flow).
      base.config = {
        gitlab_url: glUrl.value.trim() || 'https://gitlab.com',
        ...(glToken.value ? { key: glToken.value } : {}),
        project_ids: splitTags(glProjectIds.value),
        sync_issues: glSyncIssues.value,
        sync_merge_requests: glSyncMergeRequests.value,
        sync_files: glSyncFiles.value
      }
      break
    case 'gitea':
    case 'forgejo':
      base.config = {
        gitea_url: gtUrl.value.trim(),
        ...(gtToken.value ? { key: gtToken.value } : {}),
        repos: splitTags(gtRepos.value),
        sync_issues: gtSyncIssues.value,
        sync_merge_requests: gtSyncMergeRequests.value,
        sync_files: gtSyncFiles.value
      }
      break
  }

  return base
}

function splitTags(input: string): string[] {
  return input
    .split(',')
    .map(s => s.trim())
    .filter(Boolean)
}

// =========================================================================
// Validation
// =========================================================================

const canProceed = computed(() => {
  switch (currentStep.value) {
    case 1:
      return true // Type is always selected
    case 2:
      return isConfigValid.value
    case 3:
      return true // Schedule always has a default
    case 4:
      return connectorName.value.trim().length > 0
    default:
      return false
  }
})

const isConfigValid = computed(() => {
  switch (connectorType.value) {
    case 'file_server':
      return fsBasePath.value.trim().length > 0
    case 'web_crawler':
      return wcUrls.value.trim().length > 0
    case 'database':
      return (
        (isEditing.value || dbConnectionString.value.trim().length > 0) &&
        dbQuery.value.trim().length > 0
      )
    case 'gdrive':
      // Requires a completed OAuth connect; shared drives also need a drive_id.
      return (
        gdSecretId.value !== null &&
        (gdSourceType.value !== 'shared' || gdDriveId.value.trim().length > 0)
      )
    case 'onedrive':
      // Requires a completed OAuth connect; SharePoint also needs a site_id.
      return (
        odSecretId.value !== null &&
        (odSourceType.value !== 'sharepoint' || odSiteId.value.trim().length > 0)
      )
    case 'gitlab':
      // GitLab has a default URL, so only the token is strictly required.
      return (isEditing.value || glToken.value.trim().length > 0) && glUrl.value.trim().length > 0
    case 'gitea':
    case 'forgejo':
      // Gitea/Forgejo have no default host — require both URL and token.
      return (isEditing.value || gtToken.value.trim().length > 0) && gtUrl.value.trim().length > 0
    default:
      return false
  }
})

// =========================================================================
// Navigation
// =========================================================================

function nextStep() {
  if (currentStep.value < totalSteps) {
    currentStep.value++
  }
}

function prevStep() {
  if (currentStep.value > 1) {
    currentStep.value--
  }
}

function selectType(type: ConnectorType) {
  connectorType.value = type
  nextStep()
}

function onScheduleChange() {
  const opt = scheduleOptions.value.find(o => o.value === scheduleOption.value)
  scheduleCron.value = opt ? opt.cron : null
}

// =========================================================================
// Google Drive OAuth (Issue #9003)
// =========================================================================

function onGdriveConnected(payload: { secretId: string }) {
  gdSecretId.value = payload.secretId
  gdOAuthError.value = null
  logger.info('Google Drive connected via OAuth')
}

function onGdriveOAuthError(message: string) {
  gdOAuthError.value = message
  logger.error('Google Drive OAuth failed: %s', message)
}

// =========================================================================
// OneDrive / SharePoint OAuth (Issue #9004)
// =========================================================================

function onOnedriveConnected(payload: { secretId: string }) {
  odSecretId.value = payload.secretId
  odOAuthError.value = null
  logger.info('OneDrive connected via OAuth')
}

function onOnedriveOAuthError(message: string) {
  odOAuthError.value = message
  logger.error('OneDrive OAuth failed: %s', message)
}

// =========================================================================
// Test & Save
// =========================================================================

async function testConnection() {
  if (!isEditing.value) return
  testing.value = true
  testResult.value = null
  try {
    const result = await knowledgeRepository.testConnector(
      props.editConnector!.connector_id
    )
    testResult.value = result
  } catch (error) {
    testResult.value = {
      success: false,
      message: (error as Error).message || 'Test failed'
    }
  } finally {
    testing.value = false
  }
}

async function handleSave() {
  saving.value = true
  saveError.value = null
  try {
    const payload = buildPayload()
    let result: ConnectorConfig

    if (isEditing.value && props.editConnector) {
      result = await knowledgeRepository.updateConnector(
        props.editConnector.connector_id,
        payload
      )
      logger.info('Connector updated: %s', result.connector_id)
    } else {
      result = await knowledgeRepository.createConnector(payload)
      logger.info('Connector created: %s', result.connector_id)
    }

    emit('saved', result, !isEditing.value && syncNow.value && enabled.value)
    emit('update:modelValue', false)
  } catch (error) {
    saveError.value = (error as Error).message || t('knowledge.connectors.config.saveFailed')
    logger.error('Failed to save connector: %s', error)
  } finally {
    saving.value = false
  }
}

function closeModal() {
  emit('update:modelValue', false)
}
</script>

<template>
  <BaseModal
    :close-label="t('ui.modal.closeDialog')"
    :model-value="modelValue"
    :title="modalTitle"
    size="md"
    @update:model-value="$emit('update:modelValue', $event)"
    @close="closeModal"
  >
    <!-- Step Indicator -->
    <div class="step-indicator">
      <div
        v-for="step in totalSteps"
        :key="step"
        class="step-dot"
        :class="{
          active: step === currentStep,
          completed: step < currentStep
        }"
      >
        {{ step }}
      </div>
    </div>

    <!-- Step 1: Type Selection -->
    <div v-if="currentStep === 1" class="step-content">
      <p class="step-description">
        {{ $t('knowledge.connectors.config.selectTypeDesc') }}
      </p>
      <div class="type-grid">
        <button
          v-for="card in typeCards"
          :key="card.type"
          class="type-card"
          :class="{ selected: connectorType === card.type }"
          @click="selectType(card.type)"
        >
          <!-- Type Icons -->
          <svg
            v-if="card.type === 'file_server'"
            class="type-card-icon"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"
            />
          </svg>
          <svg
            v-else-if="card.type === 'web_crawler'"
            class="type-card-icon"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M21 12a9 9 0 01-9 9m9-9a9 9 0 00-9-9m9 9H3m9 9a9 9 0 01-9-9m9 9c1.657 0 3-4.03 3-9s-1.343-9-3-9m0 18c-1.657 0-3-4.03-3-9s1.343-9 3-9m-9 9a9 9 0 019-9"
            />
          </svg>
          <svg
            v-else-if="card.type === 'database'"
            class="type-card-icon"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M4 7v10c0 2.21 3.582 4 8 4s8-1.79 8-4V7M4 7c0 2.21 3.582 4 8 4s8-1.79 8-4M4 7c0-2.21 3.582-4 8-4s8 1.79 8 4m0 5c0 2.21-3.582 4-8 4s-8-1.79-8-4"
            />
          </svg>
          <svg
            v-else
            class="type-card-icon"
            fill="none"
            stroke="currentColor"
            viewBox="0 0 24 24"
          >
            <path
              stroke-linecap="round"
              stroke-linejoin="round"
              stroke-width="2"
              d="M12 3v12m0 0l-4-4m4 4l4-4M3 17a2 2 0 002 2h14a2 2 0 002-2"
            />
          </svg>
          <span class="type-card-label">{{ card.label }}</span>
          <span class="type-card-desc">{{ card.description }}</span>
        </button>
      </div>
    </div>

    <!-- Step 2: Configuration -->
    <div v-if="currentStep === 2" class="step-content">
      <p class="step-description">
        {{ $t('knowledge.connectors.config.configureDetailsDesc') }}
      </p>

      <!-- File Server Fields -->
      <template v-if="connectorType === 'file_server'">
        <div class="form-group">
          <label class="form-label" for="fs-base-path">
            {{ $t('knowledge.connectors.config.basePath') }}
          </label>
          <input
            id="fs-base-path"
            v-model="fsBasePath"
            type="text"
            class="form-input"
            placeholder="/data/documents"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="fs-include">
            {{ $t('knowledge.connectors.config.includePatterns') }}
          </label>
          <input
            id="fs-include"
            v-model="fsIncludePatterns"
            type="text"
            class="form-input"
            placeholder="*.pdf, *.md, *.txt"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.commaSeparatedGlob') }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label" for="fs-exclude">
            {{ $t('knowledge.connectors.config.excludePatterns') }}
          </label>
          <input
            id="fs-exclude"
            v-model="fsExcludePatterns"
            type="text"
            class="form-input"
            placeholder="*.tmp, .git/*"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.commaSeparatedGlob') }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label" for="fs-max-size">
            {{ $t('knowledge.connectors.config.maxFileSize') }}
          </label>
          <input
            id="fs-max-size"
            v-model.number="fsMaxFileSizeMb"
            type="number"
            class="form-input form-input-narrow"
            min="1"
            max="500"
          />
        </div>
      </template>

      <!-- Web Crawler Fields -->
      <template v-if="connectorType === 'web_crawler'">
        <div class="form-group">
          <label class="form-label" for="wc-urls">{{ $t('knowledge.connectors.config.urls') }}</label>
          <textarea
            id="wc-urls"
            v-model="wcUrls"
            class="form-textarea"
            rows="4"
            placeholder="https://example.com&#10;https://docs.example.com"
          ></textarea>
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.oneUrlPerLine') }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label" for="wc-depth">
            {{ $t('knowledge.connectors.config.maxCrawlDepth') }}
          </label>
          <input
            id="wc-depth"
            v-model.number="wcMaxDepth"
            type="number"
            class="form-input form-input-narrow"
            min="1"
            max="10"
          />
        </div>
      </template>

      <!-- Database Fields -->
      <template v-if="connectorType === 'database'">
        <div class="form-group">
          <label class="form-label" for="db-conn">
            {{ $t('knowledge.connectors.config.connectionString') }}
          </label>
          <input
            id="db-conn"
            v-model="dbConnectionString"
            type="password" class="form-input"
            :placeholder="isEditing ? $t('knowledge.connectors.config.credentialKeepHint')
              : $t('knowledge.connectors.config.dbConnectionStringPlaceholder')"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="db-query">
            {{ $t('knowledge.connectors.config.sqlQuery') }}
          </label>
          <textarea
            id="db-query"
            v-model="dbQuery"
            class="form-textarea"
            rows="3"
            :placeholder="$t('knowledge.connectors.config.sqlQueryPlaceholder')"
          ></textarea>
        </div>
        <div class="form-row">
          <div class="form-group">
            <label class="form-label" for="db-id-col">
              {{ $t('knowledge.connectors.config.idColumn') }}
            </label>
            <input
              id="db-id-col"
              v-model="dbIdColumn"
              type="text"
              class="form-input"
              placeholder="id"
            />
          </div>
          <div class="form-group">
            <label class="form-label" for="db-ts-col">
              {{ $t('knowledge.connectors.config.timestampColumn') }}
            </label>
            <input
              id="db-ts-col"
              v-model="dbTimestampColumn"
              type="text"
              class="form-input"
              placeholder="updated_at"
            />
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="db-content-cols">
            {{ $t('knowledge.connectors.config.contentColumns') }}
          </label>
          <input
            id="db-content-cols"
            v-model="dbContentColumns"
            type="text"
            class="form-input"
            placeholder="title, body, summary"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.commaSeparatedColumns') }}
          </span>
        </div>
      </template>

      <!-- Google Drive Fields (Issue #9003) -->
      <template v-if="connectorType === 'gdrive'">
        <div class="form-group">
          <label class="form-label">
            {{ $t('knowledge.connectors.config.gdriveAccount') }}
          </label>
          <ConnectorOAuthButton
            provider="google"
            :label="$t('knowledge.connectors.config.gdriveLabel')"
            :scopes="GDRIVE_SCOPES"
            @connected="onGdriveConnected"
            @error="onGdriveOAuthError"
          />
          <span v-if="gdSecretId" class="form-hint gdrive-connected">
            {{ $t('knowledge.connectors.config.gdriveConnected') }}
          </span>
          <span v-if="gdOAuthError" class="form-hint gdrive-error">
            {{ gdOAuthError }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label">{{ $t('knowledge.connectors.config.gdriveSourceType') }}</label>
          <div class="mode-toggle">
            <button
              class="mode-btn"
              :class="{ active: gdSourceType === 'mydrive' }"
              type="button"
              @click="gdSourceType = 'mydrive'"
            >
              {{ $t('knowledge.connectors.config.gdriveMyDrive') }}
            </button>
            <button
              class="mode-btn"
              :class="{ active: gdSourceType === 'shared' }"
              type="button"
              @click="gdSourceType = 'shared'"
            >
              {{ $t('knowledge.connectors.config.gdriveShared') }}
            </button>
          </div>
        </div>
        <div v-if="gdSourceType === 'shared'" class="form-group">
          <label class="form-label" for="gd-drive-id">
            {{ $t('knowledge.connectors.config.gdriveDriveId') }}
          </label>
          <input
            id="gd-drive-id"
            v-model="gdDriveId"
            type="text"
            class="form-input"
            placeholder="0AB1cDeFgHiJkLmNoPqR"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="gd-folder-id">
            {{ $t('knowledge.connectors.config.gdriveFolderId') }}
          </label>
          <input
            id="gd-folder-id"
            v-model="gdFolderId"
            type="text"
            class="form-input"
            placeholder="1AbCdEfGhIjKlMnOpQrStUv"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.gdriveFolderHint') }}
          </span>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input
              type="checkbox"
              v-model="gdSyncSubfolders"
              class="toggle-checkbox"
            />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gdriveSyncSubfolders') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="form-label" for="gd-max-size">
            {{ $t('knowledge.connectors.config.maxFileSize') }}
          </label>
          <input
            id="gd-max-size"
            v-model.number="gdMaxFileSizeMb"
            type="number"
            class="form-input form-input-narrow"
            min="1"
            max="500"
          />
        </div>
      </template>

      <!-- OneDrive / SharePoint Fields (Issue #9004) -->
      <template v-if="connectorType === 'onedrive'">
        <div class="form-group">
          <label class="form-label">
            {{ $t('knowledge.connectors.config.onedriveAccount') }}
          </label>
          <ConnectorOAuthButton
            provider="microsoft"
            :label="$t('knowledge.connectors.config.onedriveLabel')"
            :scopes="ONEDRIVE_SCOPES"
            @connected="onOnedriveConnected"
            @error="onOnedriveOAuthError"
          />
          <span v-if="odSecretId" class="form-hint onedrive-connected">
            {{ $t('knowledge.connectors.config.onedriveConnected') }}
          </span>
          <span v-if="odOAuthError" class="form-hint onedrive-error">
            {{ odOAuthError }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label">{{ $t('knowledge.connectors.config.onedriveSourceType') }}</label>
          <div class="mode-toggle">
            <button
              class="mode-btn"
              :class="{ active: odSourceType === 'onedrive' }"
              type="button"
              @click="odSourceType = 'onedrive'"
            >
              {{ $t('knowledge.connectors.config.onedriveOneDrive') }}
            </button>
            <button
              class="mode-btn"
              :class="{ active: odSourceType === 'sharepoint' }"
              type="button"
              @click="odSourceType = 'sharepoint'"
            >
              {{ $t('knowledge.connectors.config.onedriveSharePoint') }}
            </button>
          </div>
        </div>
        <div v-if="odSourceType === 'sharepoint'" class="form-group">
          <label class="form-label" for="od-site-id">
            {{ $t('knowledge.connectors.config.onedriveSiteId') }}
          </label>
          <input
            id="od-site-id"
            v-model="odSiteId"
            type="text"
            class="form-input"
            placeholder="contoso.sharepoint.com,abc123,def456"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="od-drive-id">
            {{ $t('knowledge.connectors.config.onedriveDriveId') }}
          </label>
          <input
            id="od-drive-id"
            v-model="odDriveId"
            type="text"
            class="form-input"
            placeholder="b!aBcDeFgHiJkLmNoPqRsTuVwXyZ"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.onedriveDriveIdHint') }}
          </span>
        </div>
        <div class="form-group">
          <label class="form-label" for="od-folder-path">
            {{ $t('knowledge.connectors.config.onedriveFolderPath') }}
          </label>
          <input
            id="od-folder-path"
            v-model="odFolderPath"
            type="text"
            class="form-input"
            placeholder="/Documents"
          />
          <span class="form-hint">
            {{ $t('knowledge.connectors.config.onedriveFolderHint') }}
          </span>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input
              type="checkbox"
              v-model="odSyncSubfolders"
              class="toggle-checkbox"
            />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.onedriveSyncSubfolders') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="form-label" for="od-max-size">
            {{ $t('knowledge.connectors.config.maxFileSize') }}
          </label>
          <input
            id="od-max-size"
            v-model.number="odMaxFileSizeMb"
            type="number"
            class="form-input form-input-narrow"
            min="1"
            max="500"
          />
        </div>
      </template>

      <!-- GitLab Fields (Issue #9011) -->
      <template v-if="connectorType === 'gitlab'">
        <div class="form-group">
          <label class="form-label" for="gl-url">
            {{ $t('knowledge.connectors.config.gitlabUrl') }}
          </label>
          <input
            id="gl-url"
            v-model="glUrl"
            type="text"
            class="form-input"
            placeholder="https://gitlab.com"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="gl-token">
            {{ $t('knowledge.connectors.config.gitToken') }}
          </label>
          <input
            id="gl-token"
            v-model="glToken"
            type="password"
            class="form-input" autocomplete="off"
            :placeholder="isEditing ? $t('knowledge.connectors.config.credentialKeepHint')
              : $t('knowledge.connectors.config.tokenPlaceholder')"
          />
          <span class="form-hint">{{ $t('knowledge.connectors.config.gitTokenHint') }}</span>
        </div>
        <div class="form-group">
          <label class="form-label" for="gl-projects">
            {{ $t('knowledge.connectors.config.gitlabProjectIds') }}
          </label>
          <input
            id="gl-projects"
            v-model="glProjectIds"
            type="text"
            class="form-input"
            placeholder="42, group/project"
          />
          <span class="form-hint">{{ $t('knowledge.connectors.config.gitlabProjectIdsHint') }}</span>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="glSyncIssues" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncIssues') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="glSyncMergeRequests" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncMergeRequests') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="glSyncFiles" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncFiles') }}</span>
          </label>
        </div>
      </template>

      <!-- Gitea / Forgejo Fields (Issue #9011) -->
      <template v-if="connectorType === 'gitea' || connectorType === 'forgejo'">
        <div class="form-group">
          <label class="form-label" for="gt-url">
            {{ $t('knowledge.connectors.config.giteaUrl') }}
          </label>
          <input
            id="gt-url"
            v-model="gtUrl"
            type="text"
            class="form-input"
            placeholder="https://git.example.com"
          />
        </div>
        <div class="form-group">
          <label class="form-label" for="gt-token">
            {{ $t('knowledge.connectors.config.gitToken') }}
          </label>
          <input
            id="gt-token"
            v-model="gtToken"
            type="password"
            class="form-input" autocomplete="off"
            :placeholder="isEditing ? $t('knowledge.connectors.config.credentialKeepHint')
              : $t('knowledge.connectors.config.tokenPlaceholder')"
          />
          <span class="form-hint">{{ $t('knowledge.connectors.config.gitTokenHint') }}</span>
        </div>
        <div class="form-group">
          <label class="form-label" for="gt-repos">
            {{ $t('knowledge.connectors.config.giteaRepos') }}
          </label>
          <input
            id="gt-repos"
            v-model="gtRepos"
            type="text"
            class="form-input"
            placeholder="owner/repo, org/other"
          />
          <span class="form-hint">{{ $t('knowledge.connectors.config.giteaReposHint') }}</span>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="gtSyncIssues" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncIssues') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="gtSyncMergeRequests" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncMergeRequests') }}</span>
          </label>
        </div>
        <div class="form-group">
          <label class="toggle-row">
            <input type="checkbox" v-model="gtSyncFiles" class="toggle-checkbox" />
            <span class="toggle-label">{{ $t('knowledge.connectors.config.gitSyncFiles') }}</span>
          </label>
        </div>
      </template>
    </div>

    <!-- Step 3: Schedule -->
    <div v-if="currentStep === 3" class="step-content">
      <p class="step-description">
        {{ $t('knowledge.connectors.config.scheduleDesc') }}
      </p>

      <div class="form-group">
        <label class="form-label">{{ $t('knowledge.connectors.config.syncSchedule') }}</label>
        <div class="schedule-options">
          <label
            v-for="opt in scheduleOptions"
            :key="opt.value"
            class="schedule-option"
            :class="{ active: scheduleOption === opt.value }"
          >
            <input
              type="radio"
              v-model="scheduleOption"
              :value="opt.value"
              class="sr-only"
              @change="onScheduleChange"
            />
            <span>{{ opt.label }}</span>
          </label>
        </div>
      </div>

      <div class="form-group">
        <label class="form-label">{{ $t('knowledge.connectors.config.verificationMode') }}</label>
        <div class="mode-toggle">
          <button
            class="mode-btn"
            :class="{ active: verificationMode === 'autonomous' }"
            @click="verificationMode = 'autonomous'"
            type="button"
          >
            {{ $t('knowledge.connectors.config.autonomous') }}
          </button>
          <button
            class="mode-btn"
            :class="{ active: verificationMode === 'collaborative' }"
            @click="verificationMode = 'collaborative'"
            type="button"
          >
            {{ $t('knowledge.connectors.config.collaborative') }}
          </button>
        </div>
        <span class="form-hint">
          {{ $t('knowledge.connectors.config.verificationHint') }}
        </span>
      </div>

      <div class="form-group">
        <label class="toggle-row">
          <input v-model="enabled" type="checkbox" class="toggle-checkbox" />
          <span class="toggle-label">{{ $t('knowledge.connectors.config.enabled') }}</span>
        </label>
        <label v-if="!isEditing" class="toggle-row">
          <input v-model="syncNow" type="checkbox" class="toggle-checkbox" />
          <span class="toggle-label">{{ $t('knowledge.connectors.config.syncNow') }}</span>
        </label>
      </div>
    </div>

    <!-- Step 4: Name & Save -->
    <div v-if="currentStep === 4" class="step-content">
      <p class="step-description">
        {{ $t('knowledge.connectors.config.nameAndSaveDesc') }}
      </p>

      <div class="form-group">
        <label class="form-label" for="connector-name">
          {{ $t('knowledge.connectors.config.connectorName') }}
        </label>
        <input
          id="connector-name"
          v-model="connectorName"
          type="text"
          class="form-input"
          :placeholder="$t('knowledge.connectors.config.connectorNamePlaceholder')"
        />
      </div>

      <!-- Test Connection (edit mode only) -->
      <div v-if="isEditing" class="test-section">
        <BaseButton
          variant="outline"
          size="sm"
          :loading="testing"
          @click="testConnection"
        >
          {{ $t('knowledge.connectors.config.testConnection') }}
        </BaseButton>
        <div v-if="testResult" class="test-result" :class="testResult.success ? 'test-ok' : 'test-fail'">
          {{ testResult.message }}
        </div>
      </div>

      <!-- Save Error -->
      <div v-if="saveError" class="save-error">
        {{ saveError }}
      </div>
    </div>

    <!-- Footer Actions -->
    <template #actions>
      <BaseButton
        v-if="currentStep > 1"
        variant="ghost"
        @click="prevStep"
      >
        {{ $t('knowledge.connectors.config.back') }}
      </BaseButton>
      <div class="actions-spacer"></div>
      <BaseButton variant="ghost" @click="closeModal">
        {{ $t('knowledge.connectors.config.cancel') }}
      </BaseButton>
      <BaseButton
        v-if="currentStep < totalSteps"
        variant="primary"
        :disabled="!canProceed"
        @click="nextStep"
      >
        {{ $t('knowledge.connectors.config.next') }}
      </BaseButton>
      <BaseButton
        v-if="currentStep === totalSteps"
        variant="primary"
        :loading="saving"
        :disabled="!canProceed"
        @click="handleSave"
      >
        {{ isEditing ? $t('knowledge.connectors.config.update') : $t('knowledge.connectors.config.create') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<style scoped>
/* Step Indicator */
.step-indicator {
  display: flex;
  justify-content: center;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-5);
}

.step-dot {
  width: 28px;
  height: 28px;
  border-radius: 50%;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: var(--text-xs);
  font-weight: 600;
  font-family: var(--font-mono);
  border: 1px solid var(--border-default);
  background: var(--bg-secondary);
  color: var(--text-tertiary);
  transition: all var(--duration-150) var(--ease-out);
}

.step-dot.active {
  background: var(--color-info-bg);
  color: var(--color-info);
  border-color: var(--color-info);
}

.step-dot.completed {
  background: var(--color-success-bg);
  color: var(--color-success);
  border-color: var(--color-success);
}

/* Step Content */
.step-content {
  min-height: 200px;
}

.step-description {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin-bottom: var(--spacing-5);
  font-family: var(--font-sans);
}

/* Type Selection Grid */
.type-grid {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: var(--spacing-4);
}

.type-card {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-5);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-default);
  background: var(--bg-secondary);
  cursor: pointer;
  transition: all var(--duration-150) var(--ease-in-out);
  text-align: center;
}

.type-card:hover {
  border-color: var(--color-info);
  background: var(--color-info-bg);
}

.type-card.selected {
  border-color: var(--color-info);
  background: var(--color-info-bg);
  box-shadow: 0 0 0 1px var(--color-info);
}

.type-card-icon {
  width: 32px;
  height: 32px;
  color: var(--color-info);
}

.type-card-label {
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-primary);
  font-family: var(--font-sans);
}

.type-card-desc {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  font-family: var(--font-sans);
  line-height: 1.4;
}

/* Form Elements */
.form-group {
  margin-bottom: var(--spacing-4);
}

.form-label {
  display: block;
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-secondary);
  margin-bottom: var(--spacing-1-5);
  font-family: var(--font-sans);
}

.form-input,
.form-textarea {
  width: 100%;
  padding: var(--spacing-2) var(--spacing-3);
  font-size: var(--text-sm);
  font-family: var(--font-sans);
  color: var(--text-primary);
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  transition: border-color var(--duration-150) var(--ease-out);
}

.form-input:focus,
.form-textarea:focus {
  outline: none;
  border-color: var(--color-info);
  box-shadow: 0 0 0 1px var(--color-info);
}
.form-input:focus-visible,
.form-textarea:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

.form-input-narrow {
  max-width: 120px;
}

.form-textarea {
  resize: vertical;
  min-height: 60px;
  font-family: var(--font-mono);
  font-size: var(--text-sm);
}

.form-hint {
  display: block;
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  margin-top: var(--spacing-1);
  font-family: var(--font-sans);
}

.gdrive-connected,
.onedrive-connected {
  color: var(--color-success);
}

.gdrive-error,
.onedrive-error {
  color: var(--color-error);
}

.form-row {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: var(--spacing-4);
}

/* Schedule Options */
.schedule-options {
  display: flex;
  flex-wrap: wrap;
  gap: var(--spacing-2);
}

.schedule-option {
  padding: var(--spacing-2) var(--spacing-3);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  font-size: var(--text-sm);
  color: var(--text-secondary);
  background: var(--bg-secondary);
  cursor: pointer;
  transition: all var(--duration-150) var(--ease-out);
  font-family: var(--font-sans);
}

.schedule-option:hover {
  border-color: var(--color-info);
  color: var(--text-primary);
}

.schedule-option.active {
  background: var(--color-info-bg);
  color: var(--color-info);
  border-color: var(--color-info);
}

.sr-only {
  position: absolute;
  width: 1px;
  height: 1px;
  padding: var(--spacing-0);
  margin: var(--spacing-neg-px);
  overflow: hidden;
  clip: rect(0, 0, 0, 0);
  border: 0;
}

/* Mode Toggle */
.mode-toggle {
  display: flex;
  gap: var(--spacing-2);
  margin-bottom: var(--spacing-1);
}

.mode-btn {
  padding: var(--spacing-2) var(--spacing-3);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xs);
  background: var(--bg-secondary);
  color: var(--text-secondary);
  font-size: var(--text-sm);
  font-weight: 500;
  font-family: var(--font-sans);
  cursor: pointer;
  transition: all var(--duration-150) var(--ease-out);
}

.mode-btn:hover {
  background: var(--bg-tertiary);
  color: var(--text-primary);
}

.mode-btn.active {
  background: var(--color-info-bg);
  color: var(--color-info);
  border-color: var(--color-info);
}

/* Toggle Row */
.toggle-row {
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  cursor: pointer;
}

.toggle-checkbox {
  width: 16px;
  height: 16px;
}

.toggle-label {
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-primary);
  font-family: var(--font-sans);
}

/* Test Section */
.test-section {
  margin-top: var(--spacing-4);
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  flex-wrap: wrap;
}

.test-result {
  font-size: var(--text-sm);
  font-family: var(--font-sans);
  padding: var(--spacing-1-5) var(--spacing-3);
  border-radius: var(--radius-xs);
}

.test-ok {
  color: var(--color-success-dark);
  background: var(--color-success-bg);
}

.test-fail {
  color: var(--color-error-dark);
  background: var(--color-error-bg);
}

/* Save Error */
.save-error {
  margin-top: var(--spacing-3);
  padding: var(--spacing-2) var(--spacing-3);
  background: var(--color-error-bg);
  color: var(--color-error-dark);
  border-radius: var(--radius-xs);
  font-size: var(--text-sm);
  font-family: var(--font-sans);
}

/* Actions spacer */
.actions-spacer {
  flex: 1;
}

/* Responsive */
@media (max-width: 768px) {
  .type-grid {
    grid-template-columns: 1fr;
  }

  .form-row {
    grid-template-columns: 1fr;
  }

  .schedule-options {
    flex-direction: column;
  }
}
</style>
