// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// @autobot/ui — shared, theme-agnostic UI component kit.
//
// Consumed by BOTH frontends (autobot-frontend, autobot-slm-frontend) via a
// file: dependency. Components are styled entirely off the semantic token
// contract in ./src/tokens/contract.css — they NEVER hardcode a color. Each
// app supplies its own token values, so the same component renders in each
// app's own color identity (the SLM control plane keeps its distinct scheme).
//
// See README.md for the token contract and authoring rules.

// Shared semantic vocabulary (#10885) — the single presentational colour
// type (neutral|primary|success|warning|error|info) that Badge/Alert/status
// pills across both apps map onto. Domain-status enums keep their own types.
export type { SemanticVariant, SemanticColor } from './src/types/semantic'

// Which module owns each design-system concept (#17571); the canonical-check rules read it.
export { AUTHORITY, designSystemOwner } from './src/authority/designSystemAuthority.mjs'
export type { AuthorityEntry } from './src/authority/designSystemAuthority.mjs'

// Contract-typed GET (#16292): read a GET endpoint's response type from each
// app's own generated `paths`, instead of asserting the shape inline.
export type { GetPath, JsonOf, GetResponse } from './src/types/contract'

export { default as BaseButton } from './src/components/BaseButton.vue'
export type { ButtonVariant, ButtonSize } from './src/components/BaseButton.vue'

export { default as BaseInput } from './src/components/BaseInput.vue'
export type { InputSize, InputType } from './src/components/BaseInput.vue'
// The multi-line input and the checkbox (#22022); label and error text come from BaseFormField.
export { default as BaseTextarea } from './src/components/BaseTextarea.vue'
export type { TextareaSize } from './src/components/BaseTextarea.vue'
export { default as BaseCheckbox } from './src/components/BaseCheckbox.vue'

// The toggle chip (#21995): aria-pressed, controlled, no text.
export { default as BaseChip } from './src/components/BaseChip.vue'
export type { ChipSize } from './src/components/BaseChip.vue'

export { default as BaseBadge } from './src/components/BaseBadge.vue'
export type { BadgeVariant, BadgeSize, BadgeTone } from './src/components/BaseBadge.vue'
// The one risk-tier badge (#13422): RiskTier is the backend's ladder, sent as risk_tier.
export { default as RiskBadge } from './src/components/RiskBadge.vue'
export { RISK_TIERS } from './src/types/riskTier'
export type { RiskTier } from './src/types/riskTier'

// The one inline alert/banner for both apps (#18819).
export { default as BaseAlert } from './src/components/BaseAlert.vue'
export type { AlertVariant, AlertSize, BaseAlertProps } from './src/components/BaseAlert.vue'

export { default as BaseProgress } from './src/components/BaseProgress.vue'
export type { ProgressVariant, ProgressSize } from './src/components/BaseProgress.vue'

export { default as BaseCard } from './src/components/BaseCard.vue'

// The one data table (#14778) -- retires the main app's BaseTable and DataTable forks.
export { default as BaseTable } from './src/components/BaseTable.vue'
export type { BaseTableColumn, TableRow, TableRowKey, TableSize, TableRowVariant, SortOrder } from './src/components/BaseTable.vue'
export { filterRows, pageRows, pageCountOf, clampPage, defaultVisibleKeys } from './src/utils/tableView'
export type { TableFilters } from './src/utils/tableView'

export { default as EmptyState } from './src/components/EmptyState.vue'

// The one toast host for both apps (#19903); the caller supplies the translated labels.
export { default as ToastContainer } from './src/components/ToastContainer.vue'
export type { ToastContainerProps } from './src/components/ToastContainer.vue'

export { default as SkipLink } from './src/components/SkipLink.vue'
// One language picker for both apps (#18354); endonym labels live with it.
export { default as LanguageSwitcher } from './src/components/LanguageSwitcher.vue'
export { LOCALE_ENDONYMS, localeOptions } from './src/utils/locales'
export type { LocaleOption } from './src/utils/locales'

export { default as BaseModal } from './src/components/BaseModal.vue'
export type { ModalSize, ModalRole } from './src/components/BaseModal.vue'

export { default as BaseDrawer } from './src/components/BaseDrawer.vue'

// One choice out of a few, all in view (#22021).
export { default as BaseSegmented } from './src/components/BaseSegmented.vue'
export type { SegmentedOption } from './src/types/segmented'

export { default as BaseSwitch } from './src/components/BaseSwitch.vue'
export type { SwitchSize } from './src/components/BaseSwitch.vue'

export { default as BaseAvatar } from './src/components/BaseAvatar.vue'
export type { AvatarSize, AvatarVariant, AvatarStatus } from './src/components/BaseAvatar.vue'
export { initialsOf } from './src/utils/initials'

export { default as BasePagination } from './src/components/BasePagination.vue'
export type { PaginationLabels } from './src/components/BasePagination.vue'

export { default as BaseTree } from './src/components/BaseTree.vue'
export type { TreeItem, TreeNodeScope, TreeContext } from './src/components/BaseTreeItem.vue'

export { default as BaseTimeline } from './src/components/BaseTimeline.vue'
export type { TimelineItem, TimelineStatus, TimelineLabels } from './src/components/BaseTimeline.vue'

export { default as BaseFormField } from './src/components/BaseFormField.vue'

// The one place to drop or pick files (#22365); it checks and emits, the caller uploads.
export { default as BaseDropZone } from './src/components/BaseDropZone.vue'
export type { DropZoneVariant } from './src/components/BaseDropZone.vue'
export { useFileDrop, matchesAccept } from './src/composables/useFileDrop'
export type { FileRefusal, FileRefusalReason, UseFileDropOptions } from './src/composables/useFileDrop'

// Page title row and trail (#17563).
export { default as PageHeader } from './src/components/PageHeader.vue'
export { default as Breadcrumb } from './src/components/Breadcrumb.vue'
export type { BreadcrumbItem } from './src/components/Breadcrumb.vue'

// The section sub-navigation (the Refined UI `.sub` sidebar, #18241); Knowledge is its first consumer.
export { default as SectionNav } from './src/components/SectionNav.vue'
export type { SectionNavItem, SectionNavSection } from './src/components/SectionNav.vue'
export { default as SectionShell } from './src/components/SectionShell.vue'

export { default as BrandMark } from './src/components/BrandMark.vue'

export { default as BaseTooltip } from './src/components/BaseTooltip.vue'
export type { TooltipPlacement } from './src/components/BaseTooltip.vue'

// Screen-reader announcer (#18240) — promoted from the SLM useAccessibility.
export { useAnnounce, LIVE_REGION_ID } from './src/composables/useAnnounce'
export type { AnnouncePriority } from './src/composables/useAnnounce'

// Theme names, storage and `data-theme` application shared by both apps (#18239).
export {
  EFFECTIVE_THEMES, THEMES, THEME_STORAGE_KEY, colorSchemeFor, resolveTheme,
  applyThemeToDocument, readStoredTheme, writeStoredTheme,
} from './src/composables/themeScheme'
export type { EffectiveTheme, Theme } from './src/composables/themeScheme'

// Layout density names, storage and `data-layout-density` shared by both apps (#22008).
export {
  DEFAULT_LAYOUT_DENSITY, LAYOUT_DENSITIES, PREFERENCES_STORAGE_KEY,
  applyLayoutDensity, normaliseLayoutDensity, readStoredLayoutDensity, writeStoredLayoutDensity,
} from './src/composables/layoutDensity'
export type { LayoutDensity } from './src/composables/layoutDensity'

// Dialog-a11y composables — the focus-trap / scroll-lock / focus-restore /
// initial-focus primitives shared by every dialog and modal consumer.
export { useFocusTrap, isTabbable, FOCUSABLE_SELECTOR } from './src/composables/useFocusTrap'
export type { UseFocusTrapOptions, UseFocusTrapReturn } from './src/composables/useFocusTrap'

export { useFocusRestore } from './src/composables/useFocusRestore'

export { useInitialFocus } from './src/composables/useInitialFocus'
export type { UseInitialFocusReturn } from './src/composables/useInitialFocus'

export { useBodyScrollLock, __resetLockStateForTests } from './src/composables/useBodyScrollLock'

// Data composables — pagination + form-validation primitives promoted from
// the main app (#10885) so both frontends import them from one canonical
// home instead of re-deriving them per view.
export { usePagination, useSimplePagination, useShowAllToggle, useShowMore } from './src/composables/usePagination'
export type { PaginationOptions, UsePaginationReturn } from './src/composables/usePagination'

export { useFormValidation, quickValidate, validators } from './src/composables/useFormValidation'
export type {
  ValidationRule,
  ValidationRuleConfig,
  FieldConfig,
  UseFormValidationReturn,
} from './src/composables/useFormValidation'

// Toast notification composable (#14907) — canonical implementation, the
// union of both prior app-local copies (see the file's own doc comment for
// the capability diff). Both apps re-export from here.
export {
  useToast,
  provideToast,
  MAX_TOASTS,
  TOAST_DURATIONS,
  TOAST_INJECT_KEY,
} from './src/composables/useToast'
export type { ToastType, Toast, UseToastReturn } from './src/composables/useToast'

// Shared Prometheus/monitoring metric shapes (#14907) — the eight type names
// both apps' metrics composables declared identically-named (#14907). Domain
// logic and domain-only types stay per-app; see the file's own doc comment.
export type {
  GPUMetrics,
  NPUMetrics,
  ServiceHealth,
  ServicesSummary,
  PerformanceAlert,
  AlertsSummary,
  OptimizationRecommendation,
  UsePrometheusMetricsOptions,
} from './src/types/prometheus-metrics'
// The headline monitoring numbers both apps derive from those shapes (#18225).
export { useMetricsSummary } from './src/composables/useMetricsSummary'
export type {
  SystemHealth,
  MetricsSummary,
  MetricsSummarySources,
  MetricsSummaryDashboard,
} from './src/composables/useMetricsSummary'

// Shared duration, uptime and byte formatting (#14908).
export type { DurationStyle } from './src/utils/duration'
export { formatDuration, formatUptime, formatFileSize, formatBytes } from './src/utils/format'
export type { DurationUnitLabels, FormatDurationOptions, FormatUptimeOptions, FormatBytesOptions } from './src/utils/format'
export {
  formatDate,
  formatTime,
  formatDateTime,
  formatISOString,
  formatRelativeTime,
  createRecencyFormatter,
  createDateFormatter,
  formatLocalTime,
  isoDateStamp,
  isoTimestampStamp,
  toDateTimeLocalValue,
  DEFAULT_DATE_TIME_INTL
} from './src/utils/format'
export type { DateInput, DateFormatterOptions, FormatRelativeTimeOptions, RecencyFormatterOptions } from './src/utils/format'
// The installed-theme descriptor both apps read from /api/themes (#14908).
export type { InstalledTheme } from './src/types/theme'
// Saving a file from the browser, the one implementation (#20770).
export { saveBlob, saveTextFile, saveUrl } from './src/utils/saveFile'

// Scoped console logger (#14908) — canonical LogLevel/log/createLogger. The SLM
// imports them from the kit; the user app's utils/debugUtils.ts re-exports them.
export { log, createLogger } from './src/utils/logger'
// Credential-shaped URL/error redaction for log lines -- the one copy (#18550).
export { redactUrlForLogging, redactErrorForLogging } from './src/utils/redactUrlForLogging'
// Managed polling with scoped disposal and a consecutive-error stop (#19482).
export { usePollingJob } from './src/composables/usePollingJob'
export type { UsePollingJobOptions, UsePollingJobReturn } from './src/composables/usePollingJob'
// Latest-request ownership: only the newest request of a kind writes shared state (#21159, #14778).
export { useLatestRequest } from './src/composables/useLatestRequest'
// The one "updates have stopped" notice for a poller paused on errors (#19482).
export { default as PollingPausedAlert } from './src/components/PollingPausedAlert.vue'

// One DOMPurify-backed sanitiser for every v-html binding in both apps (#2847, #19118).
export { sanitizeChatHtml, sanitizeKnowledgeHtml, sanitizeHtml, escapeHtml } from './src/utils/sanitize'
export type { SanitizePreset } from './src/utils/sanitize'
export type { LogLevel } from './src/utils/logger'

// A lookup in a plain table by a key from outside: `constructor` gives the fallback (#24005).
export { ownValue } from './src/utils/ownValue'

// The one exponential-backoff formula for reconnects and retries (#15402).
export { backoffDelay, RETRY_BACKOFF } from './src/utils/backoff'
export type { BackoffOptions } from './src/utils/backoff'

// What a canonical API client throws for a non-2xx response: status and details kept (#12363).
export { HttpError, detailText, isHttpError, isHttpClientError, httpErrorText, extractErrorInfo, httpErrorFrom, requireOk, parseJsonBody, type ErrorInfo } from './src/utils/httpError'

export { default as SchedulePicker } from './src/components/SchedulePicker.vue'
export * from './src/schedule'

// Agent-ledger answers and their section states (#18391) — one reading of the
// shared response shapes for the Company OS and SLM ledger views.
export {
  loadingLedgerSection,
  ledgerSectionFrom,
  readLedgerSection,
  ledgerAskOutcomeFrom,
  sendLedgerAsk,
} from './src/utils/ledger'
export type { LedgerSection, LedgerSectionStatus, LedgerAskOutcome } from './src/utils/ledger'
export { default as LedgerSectionState } from './src/components/LedgerSectionState.vue'
export type { LedgerStateLabels } from './src/components/LedgerSectionState.vue'
// One tab-keyboard handler, one ask-state machine, one label builder for both ledger views (#18681).
export { useRovingTabs, readableCount } from './src/composables/useRovingTabs'
export type { RovingTab } from './src/composables/useRovingTabs'
export { useLedgerAsk, ledgerAskKey } from './src/composables/useLedgerAsk'
export type { LedgerAskState } from './src/composables/useLedgerAsk'
export { buildLedgerStateLabels } from './src/composables/ledgerStateLabels'

// The one HTTP transport under both apps' ApiClients; each app subclasses it for auth (#14908).
export { ApiClientBase, AbsoluteEndpointError, RequestTimeoutError, fillPathParams, withQuery, parseRetryAfterMs, SERVICE_UNAVAILABLE_STATUS } from './src/utils/ApiClientBase'
export type { TransportRequestOptions, RawRequestOptions, TransportLogger, HttpMethod, MethodsOf, JsonMethodsOf, CallInit, CallResponse } from './src/utils/ApiClientBase'
export type { UploadProgressEvent } from './src/utils/uploadTransport'

// The one spinner and the one skeleton for every loading state (#19906).
export { default as BaseSpinner } from './src/components/BaseSpinner.vue'
export type { SpinnerSize } from './src/components/BaseSpinner.vue'
export { default as BaseSkeleton } from './src/components/BaseSkeleton.vue'
export type { SkeletonShape } from './src/components/BaseSkeleton.vue'

// The agent-ledger row shapes both consoles read, declared once (#19910).
export type {
  ActivityRow,
  ClaimRow,
  ConflictRow,
  IdleSubscriberRow,
  PeerMessageRow,
  PresenceRow,
  PresenceTaskRow,
} from './src/types/ledger'

// A tool permission rule as the backend serves it, declared once (#19910).
export type { PermissionRule } from './src/types/permission'

// The one numeric env reader both apps use (#20135).
export { getEnvPositiveInt, getEnvRootPath } from './src/utils/env'
export type { EnvSource } from './src/utils/env'

// Headless-library interaction primitives (#14779) -- behaviour from Reka UI, styling from the kit
// tokens, copy supplied by the app. `BaseTooltip` above stays hand-written.
export { default as BaseTabs } from './src/components/BaseTabs.vue'
export type { TabsVariant, TabsSize, TabItem } from './src/components/BaseTabs.vue'
export type { KitDirection } from './src/utils/direction'

export { default as BaseDropdownMenu } from './src/components/BaseDropdownMenu.vue'
export type { MenuSize, MenuItemVariant, MenuItem } from './src/components/BaseDropdownMenu.vue'

export { default as BasePopover } from './src/components/BasePopover.vue'
export type { PopoverSize } from './src/components/BasePopover.vue'

export { default as BaseAccordion } from './src/components/BaseAccordion.vue'
export type {
  AccordionVariant,
  AccordionSize,
  AccordionValue,
  AccordionItemSpec,
} from './src/components/BaseAccordion.vue'

export { default as BaseSelectMenu } from './src/components/BaseSelectMenu.vue'
export type {
  SelectMenuSize,
  SelectMenuVariant,
  SelectMenuOption,
} from './src/components/BaseSelectMenu.vue'
export type { AuditQueryResponse } from './src/types/audit'

// The default SSH port, once for both GUIs (#22391).
export { DEFAULT_SSH_PORT } from './src/utils/sshPort'
