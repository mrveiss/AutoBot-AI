<!-- AutoBot - AI-Powered Automation Platform -->
<!-- Copyright (c) 2025 mrveiss -->
<!-- Author: mrveiss -->
<!-- Issue #9049 - Plugin capability approval dialog -->

<template>
  <BaseModal
    :model-value="open"
    :title="$t('plugins.capabilities.approvalTitle')"
    size="sm"
    :width="600"
    :close-label="$t('common.close')"
    :locked="approving"
    @close="handleCancel"
  >
      <div v-if="loading" class="dialog-loading">
        <BaseSpinner size="md" />
        <span>{{ $t('plugins.capabilities.loading') }}</span>
      </div>

      <div v-else-if="error" class="dialog-error">
        <svg fill="currentColor" viewBox="0 0 20 20">
          <path
            fill-rule="evenodd"
            d="M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7 4a1 1 0 11-2 0 1 1 0 012 0zm-1-9a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1z"
            clip-rule="evenodd"
          />
        </svg>
        <span>{{ error }}</span>
      </div>

      <div v-else class="dialog-body">
        <div class="plugin-info">
          <h3>{{ pluginName }}</h3>
          <span v-if="capabilityInfo" :class="['trust-tier-badge', `tier-${capabilityInfo.trust_tier}`]">
            {{ capabilityInfo.trust_tier }}
          </span>
        </div>

        <p class="approval-description">{{ $t('plugins.capabilities.approvalDescription') }}</p>

        <div v-if="capabilityInfo && capabilityInfo.pending_approval.length > 0" class="capabilities-list">
          <div
            v-for="capability in capabilityInfo.pending_approval"
            :key="capability"
            class="capability-item"
          >
            <label class="capability-label">
              <input
                type="checkbox"
                :value="capability"
                v-model="selectedCapabilities"
                class="capability-checkbox"
              />
              <span class="capability-name">{{ capability }}</span>
            </label>
            <span class="capability-description">{{ getCapabilityDescription(capability) }}</span>
          </div>
        </div>
        <div v-else class="no-pending">
          {{ $t('plugins.capabilities.noPending') }}
        </div>
      </div>

    <template #actions>
      <BaseButton variant="secondary" @click="handleCancel">
        {{ $t('common.cancel') }}
      </BaseButton>
      <BaseButton
        v-if="capabilityInfo && capabilityInfo.pending_approval.length > 0"
        :disabled="selectedCapabilities.length === 0 || approving"
        @click="handleApproveSelected"
      >
        {{ approving ? $t('plugins.capabilities.approving') : $t('plugins.capabilities.approveSelected') }}
      </BaseButton>
      <BaseButton
        v-if="capabilityInfo && capabilityInfo.pending_approval.length > 0"
        :disabled="approving"
        @click="handleApproveAll"
      >
        {{ approving ? $t('plugins.capabilities.approving') : $t('plugins.capabilities.approveAll') }}
      </BaseButton>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { BaseButton, BaseModal, BaseSpinner, ownValue } from '@autobot/ui'
import { ref, watch } from 'vue'
import { usePlugins, type CapabilityInfo } from '@/composables/usePlugins'


const props = defineProps<{
  pluginName: string
  open: boolean
}>()

const emit = defineEmits<{
  approved: []
  close: []
}>()

const { getCapabilities, approveCapabilities } = usePlugins()

const loading = ref(false)
const error = ref<string | null>(null)
const capabilityInfo = ref<CapabilityInfo | null>(null)
const selectedCapabilities = ref<string[]>([])
const approving = ref(false)

// Capability descriptions map
const capabilityDescriptions: Record<string, string> = {
  'kb:read': 'Read from Knowledge Base',
  'kb:write': 'Write to Knowledge Base',
  'kb:admin': 'Admin operations on KB',
  'llm:call': 'Call LLM providers',
  'llm:embedding': 'Generate embeddings',
  'llm:fine_tune': 'Fine-tune models',
  'filesystem:read': 'Read files from disk',
  'filesystem:write': 'Write files to disk',
  'filesystem:delete': 'Delete files from disk',
  'network:outbound': 'Make outbound HTTP requests',
  'network:inbound': 'Accept inbound HTTP requests',
  'database:read': 'Read from AutoBot database',
  'database:write': 'Write to AutoBot database',
  'database:admin': 'Database admin operations',
  'agent:read': 'Read agent metadata',
  'agent:execute': 'Execute agent tasks',
  'agent:admin': 'Create/delete agents',
  'system:env': 'Access environment variables',
  'system:process': 'Spawn processes',
  'system:admin': 'System-level admin operations',
  'redis:read': 'Read from Redis',
  'redis:write': 'Write to Redis',
  'workflow:read': 'Read workflow definitions',
  'workflow:execute': 'Execute workflows',
}

function getCapabilityDescription(capability: string): string {
  return ownValue(capabilityDescriptions, capability, 'Unknown capability')
}

async function fetchCapabilities() {
  loading.value = true
  error.value = null
  try {
    const data = await getCapabilities(props.pluginName)
    if (data) {
      capabilityInfo.value = data
      selectedCapabilities.value = []
    } else {
      error.value = 'Failed to fetch capabilities'
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to fetch capabilities'
  } finally {
    loading.value = false
  }
}

async function handleApproveSelected() {
  if (selectedCapabilities.value.length === 0) return

  approving.value = true
  try {
    const success = await approveCapabilities(props.pluginName, selectedCapabilities.value)
    if (success) {
      emit('approved')
      emit('close')
    } else {
      error.value = 'Failed to approve capabilities'
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to approve capabilities'
  } finally {
    approving.value = false
  }
}

async function handleApproveAll() {
  if (!capabilityInfo.value) return

  approving.value = true
  try {
    const success = await approveCapabilities(
      props.pluginName,
      capabilityInfo.value.pending_approval
    )
    if (success) {
      emit('approved')
      emit('close')
    } else {
      error.value = 'Failed to approve capabilities'
    }
  } catch (err) {
    error.value = err instanceof Error ? err.message : 'Failed to approve capabilities'
  } finally {
    approving.value = false
  }
}

function handleCancel() {
  emit('close')
}

watch(() => props.open, (isOpen) => {
  if (isOpen) {
    fetchCapabilities()
  }
})
</script>

<style scoped>
.dialog-loading,
.dialog-error {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: 0.75rem;
  padding: 2rem;
  color: var(--text-secondary);
}

.dialog-error {
  color: var(--alert-text);
}

.plugin-info {
  display: flex;
  align-items: center;
  gap: 0.75rem;
  margin-bottom: 1rem;
}

.plugin-info h3 {
  margin: 0;
  font-size: var(--text-lg);
  font-weight: 600;
  color: var(--text-primary);
}

.trust-tier-badge {
  padding: 0.25rem 0.75rem;
  border-radius: 12px;
  font-size: var(--text-xs);
  font-weight: 600;
  text-transform: uppercase;
}

.tier-official {
  background-color: var(--color-success);
  color: white;
}

.tier-verified {
  background-color: var(--color-info);
  color: white;
}

.tier-community {
  background-color: var(--color-warning);
  color: white;
}

.tier-unverified {
  background-color: var(--color-error-solid);
  color: var(--text-on-error);
}

.approval-description {
  margin-bottom: 1.5rem;
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.capabilities-list {
  display: flex;
  flex-direction: column;
  gap: 0.75rem;
}

.capability-item {
  border: 1px solid var(--border-default);
  border-radius: 6px;
  padding: 0.75rem;
  transition: background-color 0.2s;
}

.capability-item:hover {
  background-color: var(--color-background-hover);
}

.capability-label {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  cursor: pointer;
  margin-bottom: 0.25rem;
}

.capability-checkbox {
  width: 18px;
  height: 18px;
  cursor: pointer;
}

.capability-name {
  font-weight: 600;
  color: var(--text-primary);
  font-family: monospace;
}

.capability-description {
  display: block;
  margin-left: 1.65rem;
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.no-pending {
  text-align: center;
  padding: 2rem;
  color: var(--text-secondary);
}
</style>
