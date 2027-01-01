<template>
  <div class="gui-automation-controls">
    <!-- Header Section -->
    <div class="automation-header">
      <div class="header-info">
        <h3>{{ t('vision.guiAutomation.title') }}</h3>
        <p>{{ t('vision.guiAutomation.subtitle') }}</p>
      </div>
      <div class="header-actions">
        <BaseButton variant="secondary" size="sm" @click="$emit('refresh')" :disabled="loading">
          <Icon name="sync-alt" />
          {{ t('vision.guiAutomation.refresh') }}
        </BaseButton>
      </div>
    </div>

    <!-- Action Error -->
    <BaseAlert
      v-if="actionError || loadFailed"
      variant="error"
      :message="actionError ?? t('vision.guiAutomation.loadFailed')"
      dismissible :dismiss-label="t('ui.alert.dismissAlert')"
      @dismiss="actionError = null"
    />

    <!-- Loading State -->
    <div v-if="loading" class="loading-state">
      <Icon name="spinner" class="animate-spin" />
      <span>{{ t('vision.guiAutomation.analyzingScreen') }}</span>
    </div>

    <!-- Opportunities List -->
    <div v-else-if="opportunities.length > 0" class="opportunities-section">
      <div class="opportunities-grid">
        <div
          v-for="opportunity in opportunities"
          :key="opportunity.element_id"
          class="opportunity-card"
          @click="selectOpportunity(opportunity)"
        >
          <div class="card-header">
            <div class="element-type-badge" :style="{ backgroundColor: getTypeColor(opportunity.element_type) }">
              <Icon :name="getTypeIcon(opportunity.element_type)" />
            </div>
            <div class="card-info">
              <span class="action-name">{{ opportunity.action }}</span>
              <span class="element-type">{{ opportunity.element_type }}</span>
            </div>
            <div class="confidence-badge" :class="getConfidenceClass(opportunity.confidence)">
              {{ (opportunity.confidence * 100).toFixed(0) }}%
            </div>
          </div>
          <div class="card-description">
            {{ opportunity.description }}
          </div>
          <div class="card-actions">
            <BaseButton size="xs" @click.stop="executeAction(opportunity)" :disabled="executing">
              <Icon :name="executing ? 'spinner' : 'play'" :spin="executing" />
              {{ executing ? t('vision.guiAutomation.verifying') : t('vision.guiAutomation.execute') }}
            </BaseButton>
            <BaseButton variant="secondary" size="xs" @click.stop="viewDetails(opportunity)">
              <Icon name="info-circle" />
              {{ t('vision.guiAutomation.details') }}
            </BaseButton>
          </div>
        </div>
      </div>
    </div>

    <!-- Empty State -->
    <div v-else class="empty-state">
      <div class="empty-icon">
        <Icon name="robot" />
      </div>
      <h4>{{ t('vision.guiAutomation.noOpportunities') }}</h4>
      <p>{{ t('vision.guiAutomation.noOpportunitiesHint') }}</p>
    </div>

    <!-- Element Types Reference -->
    <div class="reference-section">
      <div class="reference-header" @click="showElementTypes = !showElementTypes">
        <h4><Icon name="cube" /> {{ t('vision.guiAutomation.elementTypesRef') }}</h4>
        <Icon :name="showElementTypes ? 'chevron-up' : 'chevron-down'" />
      </div>
      <div v-if="showElementTypes" class="reference-content">
        <div class="types-grid">
          <div
            v-for="type in elementTypesList"
            :key="type.value"
            class="type-item"
          >
            <div class="type-icon" :style="{ backgroundColor: getTypeColor(type.value) }">
              <Icon :name="getTypeIcon(type.value)" />
            </div>
            <div class="type-info">
              <span class="type-name">{{ type.name }}</span>
              <span class="type-desc">{{ type.description }}</span>
            </div>
          </div>
        </div>
      </div>
    </div>

    <!-- Interaction Types Reference -->
    <div class="reference-section">
      <div class="reference-header" @click="showInteractionTypes = !showInteractionTypes">
        <h4><Icon name="mouse-pointer" /> {{ t('vision.guiAutomation.interactionTypesRef') }}</h4>
        <Icon :name="showInteractionTypes ? 'chevron-up' : 'chevron-down'" />
      </div>
      <div v-if="showInteractionTypes" class="reference-content">
        <div class="interactions-grid">
          <div
            v-for="interaction in interactionTypesList"
            :key="interaction.value"
            class="interaction-item"
          >
            <Icon :name="getInteractionIcon(interaction.value)" />
            <span class="interaction-name">{{ interaction.name }}</span>
          </div>
        </div>
      </div>
    </div>

    <!-- Detail Modal -->
    <div v-if="selectedOpportunity" class="detail-overlay" @click.self="selectedOpportunity = null">
      <div class="detail-modal">
        <div class="modal-header">
          <h4>{{ t('vision.guiAutomation.automationDetails') }}</h4>
          <button @click="selectedOpportunity = null" class="btn-close">
            <Icon name="times" />
          </button>
        </div>
        <div class="modal-content">
          <div class="detail-section">
            <label>{{ t('vision.guiAutomation.elementId') }}</label>
            <span>{{ selectedOpportunity.element_id }}</span>
          </div>
          <div class="detail-section">
            <label>{{ t('vision.guiAutomation.elementType') }}</label>
            <span>{{ selectedOpportunity.element_type }}</span>
          </div>
          <div class="detail-section">
            <label>{{ t('vision.guiAutomation.action') }}</label>
            <span>{{ selectedOpportunity.action }}</span>
          </div>
          <div class="detail-section">
            <label>{{ t('vision.guiAutomation.confidence') }}</label>
            <span>{{ (selectedOpportunity.confidence * 100).toFixed(1) }}%</span>
          </div>
          <div class="detail-section">
            <label>{{ t('vision.guiAutomation.descriptionLabel') }}</label>
            <span>{{ selectedOpportunity.description }}</span>
          </div>
        </div>
        <div class="modal-actions">
          <BaseButton size="sm" @click="executeAction(selectedOpportunity)" :disabled="executing">
            <Icon :name="executing ? 'spinner' : 'play'" :spin="executing" />
            {{ executing ? t('vision.guiAutomation.verifying') : t('vision.guiAutomation.executeAction') }}
          </BaseButton>
          <BaseButton variant="secondary" size="sm" @click="selectedOpportunity = null">
            {{ t('vision.guiAutomation.close') }}
          </BaseButton>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { BaseAlert, BaseButton, httpErrorText, isHttpError, ownValue } from '@autobot/ui'
import type { IconName } from '@/components/ui/Icon.vue'
import Icon from '@/components/ui/Icon.vue';
import { ref, onMounted } from 'vue';
import { useI18n } from 'vue-i18n';
import { createLogger } from '@/utils/debugUtils';
import { useNotificationBus } from '@/composables/useNotificationBus';
import { detectElements, getElementTypes, getInteractionTypes } from '@/composables/useVisionApi';
import type { AutomationOpportunity, ElementTypeInfo, InteractionTypeInfo } from '@/types/visionMultimodal';

const { t } = useI18n();
const logger = createLogger('GUIAutomationControls');
const { showToast } = useNotificationBus();

// Props
defineProps<{
  opportunities: AutomationOpportunity[];
  loading: boolean; loadFailed?: boolean; // loadFailed: the last refresh failed, which is not "no opportunities"
}>();

// Emits
const emit = defineEmits<{
  (e: 'refresh'): void;
}>();

// State
const selectedOpportunity = ref<AutomationOpportunity | null>(null);
const actionError = ref<string | null>(null);
const showElementTypes = ref(false);
const showInteractionTypes = ref(false);
const elementTypesList = ref<ElementTypeInfo[]>([]);
const interactionTypesList = ref<InteractionTypeInfo[]>([]);

// Methods
const loadReferenceData = async () => {
  try {
    const [elementsRes, interactionsRes] = await Promise.all([
      getElementTypes(),
      getInteractionTypes(),
    ]);

    elementTypesList.value = elementsRes.element_types ?? [];
    interactionTypesList.value = interactionsRes.interaction_types;
  } catch (err) {
    logger.error('Failed to load reference data:', err);
  }
};

const selectOpportunity = (opportunity: AutomationOpportunity) => {
  selectedOpportunity.value = opportunity;
};

const viewDetails = (opportunity: AutomationOpportunity) => {
  selectedOpportunity.value = opportunity;
};

const executing = ref(false);

const executeAction = async (opportunity: AutomationOpportunity) => {
  if (executing.value) return;
  executing.value = true;
  actionError.value = null;
  try {
    const res = await detectElements({
      element_type: opportunity.element_type,
      min_confidence: opportunity.confidence * 0.8,
    });
    const found = res.elements?.some(
      (el: { element_id: string }) => el.element_id === opportunity.element_id
    );
    if (found) {
      showToast(
        t('vision.guiAutomation.toastElementVerified', { elementId: opportunity.element_id, action: opportunity.action }),
        'success',
      );
    } else {
      showToast(
        t('vision.guiAutomation.toastElementGone', { elementId: opportunity.element_id }),
        'warning',
      );
    }
    emit('refresh');
  } catch (err) {
    logger.error('Execute action failed:', err);
    actionError.value = isHttpError(err)
      ? t('vision.guiAutomation.toastVerifyFailed', { error: httpErrorText(err, t('vision.guiAutomation.toastExecutionFailed')) })
      : t('vision.guiAutomation.toastExecutionFailed');
  } finally {
    executing.value = false;
  }
};

const getTypeColor = (elementType: string): string => {
  const colors: Record<string, string> = {
    button: '#3498db',
    input: '#2ecc71',
    text: '#9b59b6',
    image: '#e74c3c',
    link: '#f39c12',
    checkbox: '#1abc9c',
    dropdown: '#34495e',
    menu: '#e67e22',
    icon: '#95a5a6',
    window: '#2c3e50',
  };
  return ownValue(colors, elementType.toLowerCase(), '#7f8c8d');
};

const getTypeIcon = (elementType: string): IconName => {
  const icons: Record<string, IconName> = {
    button: 'square',
    input: 'i-cursor',
    text: 'font',
    image: 'image',
    link: 'link',
    checkbox: 'check-square',
    dropdown: 'caret-down',
    menu: 'bars',
    // #9724: 'icons' is not an SVG IconName (rendered empty)
    icon: 'th-large',
    window: 'window-maximize',
  };
  return ownValue(icons, elementType.toLowerCase(), 'cube');
};

// #9724: hand-pointer/hand-point-right/arrows-alt-v/arrows-alt/hand-point-up
// are not SVG IconNames (rendered empty) — mapped to registry icons.
const getInteractionIcon = (interactionType: string): IconName => {
  const icons: Record<string, IconName> = {
    click: 'mouse-pointer',
    double_click: 'mouse-pointer',
    right_click: 'mouse-pointer',
    type: 'keyboard',
    scroll: 'sort',
    hover: 'hand-paper',
    drag: 'expand-arrows-alt',
    select: 'check',
  };
  return ownValue(icons, interactionType.toLowerCase(), 'hand-paper');
};

const getConfidenceClass = (confidence: number): string => {
  if (confidence >= 0.8) return 'high';
  if (confidence >= 0.5) return 'medium';
  return 'low';
};

// Lifecycle
onMounted(() => {
  loadReferenceData();
});
</script>

<style scoped>
.gui-automation-controls {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-5);
}

/* Header Section */
.automation-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-5);
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
}

.header-info h3 {
  margin: var(--spacing-0) var(--spacing-0) var(--spacing-1);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
}

.header-info p {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

/* Loading State */
.loading-state {
  display: flex;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-3);
  padding: 60px var(--spacing-5);
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  color: var(--text-tertiary);
}

/* Opportunities Section */
.opportunities-section {
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  padding: var(--spacing-5);
}

.opportunities-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(300px, 1fr));
  gap: var(--spacing-4);
}

.opportunity-card {
  background: var(--bg-tertiary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  padding: var(--spacing-4);
  cursor: pointer;
  transition: all var(--duration-200);
}

.opportunity-card:hover {
  border-color: var(--color-primary);
  box-shadow: var(--shadow-md);
}

.card-header {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  margin-bottom: var(--spacing-3);
}

.element-type-badge {
  width: var(--spacing-10);
  height: var(--spacing-10);
  border-radius: var(--radius-lg);
  display: flex;
  align-items: center;
  justify-content: center;
  color: white;
  font-size: var(--text-base);
}

.card-info {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
}

.action-name {
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-primary);
}

.element-type {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
}

.confidence-badge {
  padding: var(--spacing-1) var(--spacing-2-5);
  border-radius: var(--radius-xl);
  font-size: var(--text-xs);
  font-weight: 500;
}

.confidence-badge.high {
  background: var(--color-success-bg);
  color: var(--ok-fg);
}

.confidence-badge.medium {
  background: var(--color-warning-bg);
  color: var(--warn-fg);
}

.confidence-badge.low {
  background: var(--color-error-bg);
  color: var(--alert-text);
}

.card-description {
  font-size: var(--text-sm);
  color: var(--text-secondary);
  margin-bottom: var(--spacing-3);
  line-height: 1.4;
}

.card-actions {
  display: flex;
  gap: var(--spacing-2);
}

.card-actions :deep(.aui-btn) {
  flex: 1;
}

/* Empty State */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: var(--spacing-4);
  padding: 60px var(--spacing-5);
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
}

.empty-icon {
  width: var(--spacing-20);
  height: var(--spacing-20);
  border-radius: 50%;
  background: var(--bg-tertiary);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 32px;
  color: var(--text-muted);
}

.empty-state h4 {
  margin: var(--spacing-0);
  font-size: var(--text-base);
  color: var(--text-primary);
}

.empty-state p {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  color: var(--text-tertiary);
}

/* Reference Sections */
.reference-section {
  background: var(--bg-secondary);
  border: 1px solid var(--border-default);
  border-radius: var(--radius-xl);
  overflow: hidden;
}

.reference-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-4) var(--spacing-5);
  cursor: pointer;
  transition: background var(--duration-200);
}

.reference-header:hover {
  background: var(--bg-tertiary);
}

.reference-header h4 {
  margin: var(--spacing-0);
  font-size: var(--text-sm);
  font-weight: 600;
  color: var(--text-secondary);
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
}

.reference-header .icon:last-child {
  color: var(--text-tertiary);
}

.reference-content {
  padding: var(--spacing-0) var(--spacing-5) var(--spacing-5);
}

.types-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
  gap: var(--spacing-3);
}

.type-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-3);
  padding: var(--spacing-2-5) var(--spacing-3);
  background: var(--bg-tertiary);
  border-radius: var(--radius-lg);
}

.type-icon {
  width: var(--spacing-8);
  height: var(--spacing-8);
  border-radius: var(--radius-md);
  display: flex;
  align-items: center;
  justify-content: center;
  color: white;
  font-size: var(--text-sm);
}

.type-info {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: var(--spacing-0-5);
}

.type-name {
  font-size: var(--text-sm);
  font-weight: 500;
  color: var(--text-primary);
}

.type-desc {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
}

.interactions-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(140px, 1fr));
  gap: var(--spacing-2-5);
}

.interaction-item {
  display: flex;
  align-items: center;
  gap: var(--spacing-2-5);
  padding: var(--spacing-2-5) var(--spacing-3);
  background: var(--bg-tertiary);
  border-radius: var(--radius-lg);
}

.interaction-item .icon {
  color: var(--color-primary);
}

.interaction-name {
  font-size: var(--text-sm);
  color: var(--text-primary);
}

/* Detail Modal */
.detail-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: var(--z-modal);
}

.detail-modal {
  background: var(--bg-secondary);
  border-radius: var(--radius-xl);
  width: 90%;
  max-width: 480px;
  overflow: hidden;
}

.modal-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  padding: var(--spacing-4) var(--spacing-5);
  border-bottom: 1px solid var(--border-default);
}

.modal-header h4 {
  margin: var(--spacing-0);
  font-size: var(--text-base);
  font-weight: 600;
  color: var(--text-primary);
}

.btn-close {
  padding: var(--spacing-2);
  background: none;
  border: none;
  color: var(--text-tertiary);
  cursor: pointer;
}

.btn-close:hover {
  color: var(--text-primary);
}

.modal-content {
  padding: var(--spacing-5);
  display: flex;
  flex-direction: column;
  gap: var(--spacing-4);
}

.detail-section {
  display: flex;
  flex-direction: column;
  gap: var(--spacing-1);
}

.detail-section label {
  font-size: var(--text-xs);
  color: var(--text-tertiary);
  text-transform: uppercase;
  letter-spacing: 0.5px;
}

.detail-section span {
  font-size: var(--text-sm);
  color: var(--text-primary);
}

.modal-actions {
  display: flex;
  gap: var(--spacing-3);
  padding: var(--spacing-4) var(--spacing-5);
  border-top: 1px solid var(--border-default);
}

.modal-actions :deep(.aui-btn--primary) {
  flex: 1;
}

</style>
