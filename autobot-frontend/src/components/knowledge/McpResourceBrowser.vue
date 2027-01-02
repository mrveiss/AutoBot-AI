<template>
  <div class="mcp-resource-browser">
    <div class="browser-header">
      <h2>MCP Resources</h2>
      <p class="description">Browse resources from connected MCP servers</p>
    </div>

    <div v-if="loading" class="loading-state">
      <Icon name="spinner" spin />
      <span>Loading resources...</span>
    </div>

    <div v-else-if="error" class="error-state">
      <Icon name="exclamation-triangle" />
      <p>{{ error }}</p>
      <BaseButton @click="loadResources" variant="primary" size="sm">
        Retry
      </BaseButton>
    </div>

    <div v-else class="resources-container">
      <!-- Bridge Tabs -->
      <div class="bridge-tabs">
        <button
          v-for="bridge in bridges"
          :key="bridge"
          class="bridge-tab"
          :class="{ active: activeBridge === bridge }"
          @click="activeBridge = bridge"
        >
          <Icon :name="getBridgeIcon(bridge)" />
          {{ bridge }}
        </button>
      </div>

      <!-- Resources List -->
      <div v-if="currentResources.length === 0" class="empty-state">
        <Icon name="folder-open" />
        <p>No resources available from {{ activeBridge }} bridge</p>
      </div>

      <div v-else class="resources-list">
        <div
          v-for="resource in currentResources"
          :key="resource.uri"
          class="resource-item"
          @click="viewResource(resource)"
        >
          <div class="resource-icon">
            <Icon :name="getMimeTypeIcon(resource.mime_type)" />
          </div>
          <div class="resource-info">
            <div class="resource-name">{{ resource.name }}</div>
            <div class="resource-uri">{{ resource.uri }}</div>
            <div v-if="resource.description" class="resource-description">
              {{ resource.description }}
            </div>
          </div>
          <div class="resource-meta">
            <span class="mime-badge">{{ resource.mime_type || t('common.unknown') }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Resource Viewer Modal -->
    <BaseModal
      :close-label="t('ui.modal.closeDialog')"
      v-if="viewingResource"
      :model-value="!!viewingResource"
      :title="viewingResource.name"
      @update:model-value="closeViewer"
      @close="closeViewer"
      size="lg"
    >
      <template #header>
        <h3>{{ viewingResource.name }}</h3>
      </template>

      <div
        v-if="changed"
        class="mb-4 flex items-center justify-between gap-4 rounded border border-autobot-border px-4 py-3"
        role="status"
        data-testid="resource-changed"
      >
        <span>{{ t('knowledge.mcpResources.changed') }}</span>
        <BaseButton size="sm" variant="primary" data-testid="resource-reload" @click="reloadResource">
          {{ t('knowledge.mcpResources.reload') }}
        </BaseButton>
      </div>

      <div v-if="resourceContent.loading" class="loading-content">
        <Icon name="spinner" spin />
        <span>Loading content...</span>
      </div>

      <div v-else-if="resourceContent.error" class="error-content">
        <Icon name="exclamation-triangle" />
        <p>{{ resourceContent.error }}</p>
      </div>

      <div v-else class="resource-content">
        <div class="content-meta">
          <span><strong>URI:</strong> {{ viewingResource.uri }}</span>
          <span><strong>{{ t('common.type') }}:</strong> {{ viewingResource.mime_type }}</span>
        </div>
        <pre class="content-text">{{ resourceContent.text }}</pre>
      </div>

      <template #footer>
        <BaseButton @click="closeViewer" variant="ghost">
          Close
        </BaseButton>
      </template>
    </BaseModal>
  </div>
</template>

<script setup lang="ts">
import type { IconName } from '@/components/ui/Icon.vue'
import { ref, computed, onMounted } from 'vue'
import { useApiClient } from '@/plugins/api'
import { BaseModal, BaseButton } from '@autobot/ui'
import { useI18n } from 'vue-i18n'
import Icon from '@/components/ui/Icon.vue'
import { createLogger } from '@/utils/debugUtils'
import { useMcpResourceWatch } from '@/composables/useMcpResourceWatch'
import type { components } from '@/types/generated/api'
const { t } = useI18n()

const logger = createLogger('McpResourceBrowser')
const api = useApiClient()
const { changed, watchResource, unwatch } = useMcpResourceWatch()

type McpResource = components['schemas']['MCPResource']
/** The three bridges reply alike; only the filesystem route declares it. A refusal may be `success: false`. */
type ResourceReadReply = Partial<components['schemas']['FilesystemResourceReadResponse']>

const bridges = ['filesystem', 'git', 'knowledge'] as const
type Bridge = typeof bridges[number]

const activeBridge = ref<Bridge>('git')
const loading = ref(false)
const error = ref<string | null>(null)
const resourcesByBridge = ref<Record<Bridge, McpResource[]>>({
  filesystem: [],
  git: [],
  knowledge: []
})

const viewingResource = ref<McpResource | null>(null)
const resourceContent = ref<{
  loading: boolean
  error: string | null
  text: string | null
}>({
  loading: false,
  error: null,
  text: null
})

const currentResources = computed(() => resourcesByBridge.value[activeBridge.value])

async function loadResources() {
  loading.value = true
  error.value = null

  try {
    await Promise.all(
      bridges.map(async (bridge) => {
        try {
          const response = await api.get<{ resources: McpResource[] }>(
            `/api/${bridge}/mcp/resources`
          )
          resourcesByBridge.value[bridge] = response.resources || []
        } catch (err) {
          logger.error(`Failed to load ${bridge} resources:`, err)
          resourcesByBridge.value[bridge] = []
        }
      })
    )
  } catch (err) {
    logger.error('Failed to load resources:', err)
    error.value = 'Failed to load MCP resources. Please try again.'
  } finally {
    loading.value = false
  }
}

let readNumber = 0

function viewResource(resource: McpResource) {
  viewingResource.value = resource
  void watchResource(getBridgeFromUri(resource.uri), resource.uri)
  return readContent(resource)
}

function closeViewer() {
  viewingResource.value = null
  unwatch()
}

function reloadResource() {
  if (!viewingResource.value) return
  changed.value = false
  void readContent(viewingResource.value)
}

async function readContent(resource: McpResource) {
  const mine = ++readNumber
  resourceContent.value = { loading: true, error: null, text: null }

  try {
    const bridge = getBridgeFromUri(resource.uri)
    const response = await api.post<ResourceReadReply>(
      `/api/${bridge}/mcp/resources/read`,
      { uri: resource.uri }
    )

    if (mine !== readNumber) return // a newer read took the viewer (#24551)

    if (response.success === false) {
      logger.error('Resource read refused by bridge:', bridge)
      resourceContent.value.error = t('knowledge.mcpResources.readFailed')
      return
    }
    resourceContent.value.text = response.content || t('knowledge.mcpResources.noContent')
  } catch (err) {
    logger.error('Failed to load resource content:', err)
    if (mine === readNumber) resourceContent.value.error = t('knowledge.mcpResources.readFailed')
  } finally {
    if (mine === readNumber) resourceContent.value.loading = false
  }
}

function getBridgeFromUri(uri: string): Bridge {
  if (uri.startsWith('git://')) return 'git'
  if (uri.startsWith('kb://')) return 'knowledge'
  if (uri.startsWith('file://')) return 'filesystem'
  return 'filesystem'
}

function getBridgeIcon(bridge: Bridge): IconName {
  const icons: Record<Bridge, IconName> = {
    git: 'code-branch',
    filesystem: 'folder',
    knowledge: 'brain'
  }
  return icons[bridge]
}

function getMimeTypeIcon(mimeType: string | null | undefined): IconName {
  if (!mimeType) return 'file'
  if (mimeType.startsWith('text/')) return 'file-alt'
  if (mimeType.includes('json')) return 'brackets-curly'
  if (mimeType.includes('image')) return 'image'
  return 'file'
}

onMounted(() => {
  loadResources()
})
</script>

<style scoped>
.mcp-resource-browser {
  padding: 1.5rem;
  height: 100%;
  overflow-y: auto;
}

.browser-header {
  margin-bottom: 2rem;
}

.browser-header h2 {
  font-size: var(--text-2xl);
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 0.5rem;
}

.description {
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.loading-state,
.error-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 3rem;
  gap: 1rem;
}

.loading-state span,
.error-state p {
  color: var(--text-secondary);
}

.bridge-tabs {
  display: flex;
  gap: 0.5rem;
  margin-bottom: 1.5rem;
  border-bottom: 2px solid var(--border-default);
}

.bridge-tab {
  padding: 0.75rem 1.5rem;
  background: none;
  border: none;
  border-bottom: 2px solid transparent;
  color: var(--text-secondary);
  cursor: pointer;
  font-weight: 500;
  display: flex;
  align-items: center;
  gap: 0.5rem;
  transition: all 0.2s;
  margin-bottom: -2px;
}

.bridge-tab:hover {
  color: var(--text-primary);
}

.bridge-tab.active {
  color: var(--color-primary);
  border-bottom-color: var(--color-primary);
}

.resources-list {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.resource-item {
  display: flex;
  align-items: flex-start;
  gap: 1rem;
  padding: 1rem;
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: 0.5rem;
  cursor: pointer;
  transition: all 0.2s;
}

.resource-item:hover {
  border-color: var(--color-primary);
  box-shadow: 0 2px 8px rgba(0, 0, 0, 0.1);
}

.resource-icon {
  flex-shrink: 0;
  width: 2.5rem;
  height: 2.5rem;
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-primary);
  border-radius: 0.375rem;
  color: var(--color-primary);
}

.resource-info {
  flex: 1;
  min-width: 0;
}

.resource-name {
  font-weight: 600;
  color: var(--text-primary);
  margin-bottom: 0.25rem;
}

.resource-uri {
  font-size: var(--text-xs);
  color: var(--text-secondary);
  font-family: 'Monaco', 'Courier New', monospace;
  word-break: break-all;
}

.resource-description {
  margin-top: 0.5rem;
  font-size: var(--text-sm);
  color: var(--text-secondary);
}

.resource-meta {
  flex-shrink: 0;
}

.mime-badge {
  display: inline-block;
  padding: 0.25rem 0.75rem;
  background: var(--bg-tertiary);
  border-radius: 0.25rem;
  font-size: var(--text-xs);
  color: var(--text-secondary);
  font-family: 'Monaco', 'Courier New', monospace;
}

.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 3rem;
  gap: 1rem;
  color: var(--text-secondary);
}

.loading-content,
.error-content {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 2rem;
  gap: 1rem;
}

.resource-content {
  max-height: 60vh;
  overflow: auto;
}

.content-meta {
  padding: 1rem;
  background: var(--bg-secondary);
  border-radius: 0.375rem;
  margin-bottom: 1rem;
  display: flex;
  flex-direction: column;
  gap: 0.5rem;
  font-size: var(--text-sm);
}

.content-text {
  padding: 1rem;
  background: var(--bg-tertiary);
  border-radius: 0.375rem;
  font-family: 'Monaco', 'Courier New', monospace;
  font-size: var(--text-sm);
  white-space: pre-wrap;
  word-break: break-word;
  color: var(--text-primary);
}
</style>
