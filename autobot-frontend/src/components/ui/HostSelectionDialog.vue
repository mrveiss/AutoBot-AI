<template>
  <BaseModal
    :model-value="showDialog"
    :title="t('ui.hostSelection.title')"
    size="sm"
    :width="600"
    :locked="isProcessing"
    :close-label="t('ui.hostSelection.close')"
    @close="handleCancel"
  >
    <template #subtitle>{{ purpose || t('ui.hostSelection.defaultPurpose') }}</template>

      <div class="dialog-body">
        <!-- Command Preview -->
        <div v-if="command" class="command-preview">
          <h4>{{ t('ui.hostSelection.commandToExecute') }}:</h4>
          <div class="command-box">
            <code>{{ command }}</code>
          </div>
        </div>

        <!-- Host Selection -->
        <div class="host-selection-section">
          <h4 :id="hostListLabelId">{{ t('ui.hostSelection.availableHosts') }}</h4>

          <!-- Loading State -->
          <div v-if="loading" class="loading-state" role="status" aria-live="polite">
            <LoadingSpinner size="md" />
            <span>{{ t('ui.hostSelection.loadingHosts') }}</span>
          </div>

          <!-- No Hosts State -->
          <div v-else-if="hosts.length === 0" class="empty-state">
            <Icon name="exclamation-circle" size="md" />
            <span>{{ t('ui.hostSelection.noHostsConfigured') }}</span>
            <button v-if="userStore.isAdmin" type="button" @click="openSecretsManager" class="add-host-link">
              <Icon name="plus" size="sm" /> {{ t('ui.hostSelection.addHost') }}
            </button>
          </div>

          <!-- Host List -->
          <div
            v-else
            class="host-list"
            role="radiogroup"
            :aria-labelledby="hostListLabelId"
          >
            <div
              v-for="host in hosts"
              :key="host.id"
              class="host-card"
              :class="{
                selected: selectedHostId === host.id,
                'is-default': host.id === defaultHostId
              }"
              @click="selectHost(host)"
            >
              <div class="host-radio">
                <input
                  type="radio"
                  :id="'host-' + host.id"
                  :value="host.id"
                  v-model="selectedHostId"
                  :disabled="isProcessing"
                  :aria-label="host.name"
                />
              </div>
              <div class="host-icon" aria-hidden="true">
                <Icon :name="getHostIcon(host)" size="sm" />
              </div>
              <div class="host-info">
                <div class="host-name">
                  {{ host.name }}
                  <span v-if="host.id === defaultHostId" class="default-badge">
                    <Icon name="star" size="xs" /> {{ t('ui.hostSelection.default') }}
                  </span>
                </div>
                <div class="host-details">
                  <span class="host-connection">
                    <Icon name="user" size="xs" /> <router-link v-if="!host.username" to="/secrets?type=infrastructure_host"
                      class="host-username-missing">{{
                      t('ui.hostSelection.usernameMissing') }}</router-link><template v-else>{{
                      host.username }}@{{ host.host }}:{{ host.ssh_port || DEFAULT_SSH_PORT }}</template>
                  </span>
                  <span v-if="host.capabilities?.includes('vnc')" class="host-capability">
                    <Icon name="desktop" size="xs" /> VNC
                  </span>
                </div>
                <div v-if="host.purpose" class="host-purpose">
                  {{ host.purpose }}
                </div>
              </div>
              <div class="host-actions">
                <button
                  v-if="host.id !== defaultHostId"
                  type="button"
                  class="set-default-btn"
                  @click.stop="setAsDefault(host)"
                  :aria-label="t('ui.hostSelection.setAsDefault')"
                  :title="t('ui.hostSelection.setAsDefault')"
                  :disabled="isProcessing"
                >
                  <Icon name="star" size="sm" />
                </button>
              </div>
            </div>
          </div>
        </div>

        <!-- Remember Choice Option -->
        <div class="options-section">
          <label class="checkbox-label">
            <input
              type="checkbox"
              v-model="rememberChoice"
              :disabled="isProcessing"
            />
            <span class="checkmark"></span>
            {{ t('ui.hostSelection.rememberChoice') }}
          </label>
        </div>

        <!-- Error Message -->
        <div v-if="error" class="error-message" role="alert" aria-live="assertive">
          <Icon name="exclamation-triangle" size="sm" />
          <span>{{ error }}</span>
        </div>
      </div>

    <template #actions>
      <div class="dialog-footer">
        <div class="button-group">
          <BaseButton variant="secondary"
            type="button"
            @click="handleCancel"
            :disabled="isProcessing"
          >
            <Icon name="times" size="sm" />
            {{ t('ui.hostSelection.cancel') }}
          </BaseButton>
          <BaseButton
            type="button"
            @click="handleConfirm"
            :disabled="!selectedHostId || isProcessing"
            :aria-busy="isProcessing"
          >
            <LoadingSpinner v-if="isProcessing" size="sm" />
            <Icon v-else name="check" size="sm" />
            {{ isProcessing ? t('ui.hostSelection.connecting') : t('ui.hostSelection.connectAndExecute') }}
          </BaseButton>
        </div>

        <div class="security-note">
          <Icon name="lock" size="sm" />
          <span>{{ t('ui.hostSelection.securityNote') }}</span>
        </div>
      </div>
    </template>
  </BaseModal>
</template>

<script setup lang="ts">
import { ref, watch, useId } from 'vue';
import { useI18n } from 'vue-i18n';
import { secretsApiClient } from '@/utils/SecretsApiClient';
import { getBackendUrl } from '@/config/ssot-config';
import { fetchWithAuth } from '@/utils/fetchWithAuth';
import { createLogger } from '@/utils/debugUtils';
import { rememberedHostId } from '@/utils/rememberedHost';
import Icon, { type IconName } from '@/components/ui/Icon.vue';
import LoadingSpinner from '@/components/ui/LoadingSpinner.vue';
import { BaseButton, BaseModal, DEFAULT_SSH_PORT } from '@autobot/ui';
import { useUserStore } from '@/stores/useUserStore';

const logger = createLogger('HostSelectionDialog');
const { t } = useI18n();
const userStore = useUserStore();

// Types
interface InfrastructureHost {
  id: string;
  name: string;
  host: string;
  ssh_port?: number;
  username?: string;
  auth_type?: 'ssh_key' | 'password';
  capabilities?: string[];
  purpose?: string;
  os?: string;
  metadata?: Record<string, unknown>;
  _isLegacyHost?: boolean;
}

// Minimal shapes for raw secrets / legacy hosts returned by the backend APIs,
// mapped into InfrastructureHost in loadHosts().
interface RawSecretMetadata {
  host?: string;
  ssh_port?: number;
  username?: string;
  auth_type?: 'ssh_key' | 'password';
  capabilities?: string[];
  purpose?: string;
  os?: string;
}

interface RawSecret {
  id: string;
  name: string;
  type?: string;
  description?: string;
  metadata?: RawSecretMetadata;
}

interface RawLegacyHost {
  id: string;
  name: string;
  host: string;
  ssh_port?: number;
  username?: string;
  auth_type?: 'ssh_key' | 'password';
  capabilities?: string[];
  purpose?: string;
  description?: string;
  os?: string;
}

// Props
interface Props {
  show: boolean;
  command?: string;
  purpose?: string;
  requestId?: string;
  agentSessionId?: string;
}

const props = withDefaults(defineProps<Props>(), {
  show: false,
  command: '',
  purpose: '',
  requestId: '',
  agentSessionId: ''
});

// Emits
const emit = defineEmits<{
  'selected': [{ host: InfrastructureHost; rememberChoice: boolean }];
  'cancelled': [];
  'close': [];
}>();

// #1721: In-memory session host preference (avoids clear-text sessionStorage)
let _sessionHostChoice: string | null = null;

// Stable IDs for ARIA labeling (Vue 3.5+ useId)
const _uid = useId();
const hostListLabelId = `host-list-label-${_uid}`;

// State
const showDialog = ref(false);
const hosts = ref<InfrastructureHost[]>([]);
const selectedHostId = ref<string | null>(null);
const defaultHostId = ref<string | null>(null);
const rememberChoice = ref(false);
const loading = ref(false);
const isProcessing = ref(false);
const error = ref<string | null>(null);

// Load hosts from secrets API
const loadHosts = async () => {
  loading.value = true;
  error.value = null;

  try {
    const backendUrl = getBackendUrl();

    // Fetch both secrets (infrastructure_host type) and legacy hosts
    const [secretsResponse, legacyHostsResponse] = await Promise.all([
      secretsApiClient.getSecrets({}) as Promise<{ secrets?: RawSecret[] }>,
      fetchWithAuth(`${backendUrl}/api/infrastructure/hosts`)
        .then(r => r.ok ? r.json() : { hosts: [] })
        .catch(() => ({ hosts: [] }))
    ]);

    // Filter to infrastructure_host type secrets
    const infraSecrets = (secretsResponse.secrets || [])
      .filter((s: RawSecret) => s.type === 'infrastructure_host')
      .map((s: RawSecret) => ({
        id: s.id,
        name: s.name,
        host: s.metadata?.host || '',
        ssh_port: s.metadata?.ssh_port || DEFAULT_SSH_PORT,
        username: s.metadata?.username || '',
        auth_type: s.metadata?.auth_type || 'password',
        capabilities: s.metadata?.capabilities || [],
        purpose: s.metadata?.purpose || s.description,
        os: s.metadata?.os,
        metadata: s.metadata,
        _isLegacyHost: false
      }));

    // Convert legacy hosts
    const legacyHosts = (legacyHostsResponse.hosts || []).map((h: RawLegacyHost) => ({
      id: h.id,
      name: h.name,
      host: h.host,
      ssh_port: h.ssh_port || DEFAULT_SSH_PORT,
      username: h.username || '',
      auth_type: h.auth_type || 'password',
      capabilities: h.capabilities || [],
      purpose: h.purpose || h.description,
      os: h.os,
      metadata: h,
      _isLegacyHost: true
    }));

    // Combine and deduplicate by host+port
    const hostMap = new Map<string, InfrastructureHost>();
    [...infraSecrets, ...legacyHosts].forEach(h => {
      const key = `${h.host}:${h.ssh_port}`;
      if (!hostMap.has(key)) {
        hostMap.set(key, h);
      }
    });

    hosts.value = Array.from(hostMap.values());

    const savedDefault = rememberedHostId(localStorage, 'autobot_default_ssh_host');
    if (savedDefault && hosts.value.some(h => h.id === savedDefault)) {
      defaultHostId.value = savedDefault;
      selectedHostId.value = savedDefault;
    } else if (hosts.value.length > 0) {
      // Auto-select first host if no default
      selectedHostId.value = hosts.value[0].id;
    }

    logger.info('Loaded infrastructure hosts:', { count: hosts.value.length });
  } catch (err) {
    logger.error('Failed to load hosts:', err);
    error.value = t('ui.hostSelection.failedToLoadHosts');
  } finally {
    loading.value = false;
  }
};

const selectHost = (host: InfrastructureHost) => {
  if (!isProcessing.value) {
    selectedHostId.value = host.id;
  }
};

// Set host as default
const setAsDefault = (host: InfrastructureHost) => {
  defaultHostId.value = host.id;
  // host.id is a non-secret UI preference (selected hostname), not a credential or token
  localStorage.setItem('autobot_default_ssh_host', host.id); // codeql[js/clear-text-storage-of-sensitive-data]
  logger.info('Set default host:', { hostId: host.id, hostName: host.name });
};

// Get host icon based on capabilities
const getHostIcon = (host: InfrastructureHost): IconName => {
  if (host.capabilities?.includes('vnc')) {
    return 'desktop';
  }
  return 'server';
};

// Open secrets manager to add new host
const openSecretsManager = () => {
  window.location.href = '/secrets?type=infrastructure_host';
};

// Handle confirm selection
const handleConfirm = async () => {
  if (!selectedHostId.value) {
    error.value = t('ui.hostSelection.pleaseSelectHost');
    return;
  }

  const selectedHost = hosts.value.find(h => h.id === selectedHostId.value);
  if (!selectedHost) {
    error.value = t('ui.hostSelection.hostNotFound');
    return;
  }

  isProcessing.value = true;
  error.value = null;

  try {
    // If remember choice is checked, save as session default
    // #1721: Use in-memory storage instead of sessionStorage for host IDs
    if (rememberChoice.value) {
      _sessionHostChoice = selectedHostId.value;
    }

    // Emit selection event with host data
    emit('selected', {
      host: selectedHost,
      rememberChoice: rememberChoice.value
    });

    closeDialog();
  } catch (err) {
    logger.error('Failed to confirm host selection:', err);
    error.value = t('ui.hostSelection.failedToConnect');
  } finally {
    isProcessing.value = false;
  }
};

const handleCancel = () => {
  emit('cancelled');
  closeDialog();
};

const closeDialog = () => {
  showDialog.value = false;
  emit('close');
};

// Watchers — focus save/restore, initial focus and Escape are handled by BaseModal.
watch(() => props.show, (newValue) => {
  showDialog.value = newValue;
  if (newValue) loadHosts();
}, { immediate: true });
</script>

<style scoped>
/* Issue #704: Uses CSS design tokens */

/* Command Preview */
.command-preview {
  margin-bottom: var(--spacing-5);
}

.command-preview h4 {
  margin: 0 0 var(--spacing-2) 0;
  font-size: var(--text-sm);
  font-weight: var(--font-weight-semibold);
  color: var(--text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.command-box {
  background: var(--bg-inverse);
  border-radius: var(--radius-md);
  padding: var(--spacing-3);
  overflow-x: auto;
}

.command-box code {
  color: var(--text-inverse);
  font-family: var(--font-mono);
  font-size: var(--text-sm);
  white-space: pre-wrap;
  word-break: break-all;
}

/* Host Selection Section */
.host-selection-section {
  margin-bottom: var(--spacing-5);
}

.host-selection-section h4 {
  margin: 0 0 var(--spacing-3) 0;
  font-size: var(--text-sm);
  font-weight: var(--font-weight-semibold);
  color: var(--text-secondary);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

/* Loading & Empty States */
.loading-state,
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: var(--spacing-8);
  color: var(--text-tertiary);
  gap: var(--spacing-3);
}

.loading-state > .icon,
.empty-state > .icon {
  width: var(--text-2xl); height: var(--text-2xl);
}

.add-host-link {
  background: none;
  border: 1px solid var(--color-primary);
  color: var(--color-primary);
  padding: var(--spacing-2) var(--spacing-4);
  border-radius: var(--radius-md);
  cursor: pointer;
  font-size: var(--text-sm);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  transition: all var(--duration-150);
}

.add-host-link:hover {
  background: var(--color-primary);
  color: var(--text-on-primary);
}

/* Host List */
.host-list {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-3);
  min-height: 200px; max-height: 50vh;
  overflow-y: auto;
}

.host-card {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-4);
  background: var(--bg-secondary);
  border: 2px solid var(--border-default);
  border-radius: var(--radius-md);
  cursor: pointer;
  transition: all var(--duration-150);
}

.host-card:hover {
  border-color: var(--color-primary);
  background: var(--color-primary-bg);
}

.host-card.selected {
  border-color: var(--color-primary);
  background: var(--color-primary-bg);
}

.host-card.is-default {
  border-color: var(--color-warning);
}

.host-card.selected.is-default {
  border-color: var(--color-primary);
}

.host-radio input {
  width: 18px;
  height: 18px;
  cursor: pointer;
  accent-color: var(--color-primary);
}

.host-icon {
  width: var(--spacing-10);
  height: var(--spacing-10);
  display: flex;
  align-items: center;
  justify-content: center;
  background: var(--bg-tertiary);
  border-radius: var(--radius-md);
  color: var(--text-secondary);
  font-size: var(--text-lg);
}

.host-card.selected .host-icon {
  background: var(--color-primary);
  color: var(--text-on-primary);
}

.host-info {
  flex: 1;
  min-width: 0;
}

.host-name {
  font-weight: var(--font-weight-semibold);
  color: var(--text-primary);
  font-size: var(--text-base);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
}

.default-badge {
  display: inline-flex;
  align-items: center;
  gap: var(--spacing-1);
  padding: var(--spacing-1) var(--spacing-2);
  background: var(--color-warning-bg);
  color: var(--warn-fg);
  font-size: var(--text-xs);
  font-weight: var(--font-weight-medium);
  border-radius: var(--radius-sm);
}

.default-badge .icon {
  width: var(--text-xs); height: var(--text-xs);
}

.host-details {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  margin-top: var(--spacing-1);
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

.host-connection,
.host-capability {
  display: flex;
  align-items: center;
  gap: var(--spacing-1);
}

.host-capability {
  color: var(--info-fg);
}

.host-purpose {
  margin-top: var(--spacing-1);
  font-size: var(--text-xs);
  color: var(--text-muted);
  font-style: italic;
}

.host-actions {
  display: flex;
  align-items: center;
}

.set-default-btn {
  background: transparent;
  border: 1px solid var(--border-secondary);
  color: var(--text-muted);
  min-width: 44px;
  min-height: 44px;
  border-radius: var(--radius-sm);
  cursor: pointer;
  display: flex;
  align-items: center;
  justify-content: center;
  transition: all var(--duration-150);
}

.set-default-btn:hover {
  border-color: var(--color-warning);
  color: var(--warn-fg);
  background: var(--color-warning-bg);
}

.set-default-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.set-default-btn:focus-visible {
  outline: 2px solid var(--color-primary);
  outline-offset: 2px;
}

/* Options Section */
.options-section {
  margin-bottom: var(--spacing-4);
  padding-top: var(--spacing-4);
  border-top: 1px solid var(--border-default);
}

.checkbox-label {
  display: flex;
  align-items: center;
  cursor: pointer;
  color: var(--text-secondary);
  font-size: var(--text-sm);
}

.checkbox-label input[type="checkbox"] {
  display: none;
}

.checkmark {
  width: var(--spacing-5);
  height: var(--spacing-5);
  border: 2px solid var(--border-secondary);
  border-radius: var(--radius-sm);
  margin-right: var(--spacing-2);
  position: relative;
  transition: all var(--duration-200);
}

.checkbox-label input[type="checkbox"]:checked + .checkmark {
  background: var(--color-primary);
  border-color: var(--color-primary);
}

.checkbox-label input[type="checkbox"]:checked + .checkmark::after {
  content: '\2713';
  position: absolute;
  top: var(--spacing-neg-2px);
  left: 3px;
  color: var(--text-on-primary);
  font-size: var(--text-sm);
  font-weight: var(--font-weight-bold);
}

/* Error Message */
.error-message {
  background: var(--color-error-bg);
  border: 1px solid var(--color-error-light);
  border-radius: var(--radius-md);
  padding: var(--spacing-3);
  display: flex;
  align-items: center;
  gap: var(--spacing-2);
  color: var(--alert-text);
  font-size: var(--text-sm);
}

/* Footer */
.dialog-footer {
  width: 100%;
}

.button-group {
  display: flex;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-3);
}

.button-group :deep(.aui-btn) {
  flex: 1;
}

.security-note {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-2);
  color: var(--text-muted);
  font-size: var(--text-xs);
}

/* Responsive */
@media (max-width: 640px) {
  .host-list {
    max-height: 250px;
  }

  .button-group {
    flex-direction: column;
  }

  .host-details {
    flex-direction: column;
    align-items: flex-start;
    gap: var(--spacing-1);
  }
}
</style>
