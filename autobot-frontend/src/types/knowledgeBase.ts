// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Knowledge Base API Response Types
 * Type definitions for knowledge base API responses and state management
 */

// ============================================================================
// Core Type Definitions (Consolidated from multiple sources)
// ============================================================================

/**
 * Comprehensive Knowledge Base Statistics
 * Consolidates fields from useKnowledgeStore and useKnowledgeBase
 */
export interface KnowledgeStats {
  total_documents?: number
  total_chunks?: number
  total_facts?: number
  total_vectors?: number
  categories?: string[] | Record<string, number>
  db_size?: number
  status?: string
  last_updated?: string | null
  redis_db?: string | null
  index_name?: string | null
  initialized?: boolean
  rag_available?: boolean
  // #15502: served by GET /knowledge_base/stats; the frontend holds no model name.
  embedding_model?: string
  embedding_dimensions?: number
  // #22027: a reader who is not an administrator gets only the first three.
  quality_status?: 'ok' | 'unavailable'
  quality_score?: number | null
  warnings_count?: number | null
  quarantined_count?: number | null
}

// ============================================================================
// Response Interfaces
// ============================================================================

/**
 * @deprecated Use KnowledgeStats instead for consistency
 */
export interface KnowledgeStatsResponse {
  total_facts?: number
  total_vectors?: number
  categories?: Record<string, number> | string[]
}

/**
 * Category item as returned by /api/knowledge_base/categories
 */
export interface KnowledgeCategoryItem {
  name: string
  count: number
  id: string
}

/**
 * Response from /api/knowledge_base/categories endpoint
 */
export interface CategoriesListResponse {
  categories: KnowledgeCategoryItem[]
  total: number
}

export interface CategoryResponse {
  status?: string
  message?: string
  successful?: number
  processed?: number
  current_man_page_files?: number
  total_available_tools?: number
  integration_date?: string
  available_commands?: string[]
  facts?: Array<{
    id: string
    fact: string
    category?: string
    confidence?: number
    source?: string
    created_at: string
    updated_at: string
  }>
}

export interface SearchResponse {
  results?: Array<{
    id: string
    fact: string
    category?: string
    confidence?: number
    source?: string
    similarity_score?: number
  }>
  total_results?: number
  query?: string
  search_time?: number
}

export interface AddFactResponse {
  success: boolean
  message?: string
  fact_id?: string
  fact?: {
    id: string
    fact: string
    category?: string
    confidence?: number
    source?: string
    created_at: string
    updated_at: string
  }
}

export interface UploadResponse {
  success: boolean
  message?: string
  file_path?: string
  facts_added?: number
  error?: string
}

export interface MachineProfileResponse {
  machine_id?: string
  os_type?: string
  distro?: string
  package_manager?: string
  available_tools?: string[]
  architecture?: string
  hostname?: string
  kernel_version?: string
}

export interface ManPagesSummaryResponse {
  status?: string
  message?: string
  successful?: number
  processed?: number
  current_man_page_files?: number
  total_available_tools?: number
  integration_date?: string
  available_commands?: string[]
}

export interface IntegrationResponse {
  status: string
  message: string
  successful?: number
  processed?: number
  errors?: string[]
  machine_id?: string
}

export interface VectorizationStatusResponse {
  status: string
  message?: string
  total_facts?: number
  vectorized_facts?: number
  pending_vectorization?: number
  vectorization_progress?: number
  last_vectorization?: string
}

export interface VectorizationResponse {
  status: string
  message: string
  total_processed?: number
  successful?: number
  failed?: number
  skipped?: number
  batch_size?: number
  processing_time?: number
  errors?: string[]
}

export interface MachineKnowledgeResponse {
  status: string
  message: string
  machine_id?: string
  facts_added?: number
  categories?: string[]
  initialization_time?: number
  errors?: string[]
}

export interface SystemKnowledgeResponse {
  status: string
  message: string
  total_machines?: number
  successful_machines?: number
  failed_machines?: number
  total_facts_updated?: number
  refresh_time?: number
  errors?: string[]
}

export interface ManPagesPopulateResponse {
  status: string
  message: string
  machine_id?: string
  man_pages_added?: number
  processing_time?: number
  errors?: string[]
}

export interface AutoBotDocsResponse {
  status: string
  message: string
  documents_processed?: number
  facts_added?: number
  processing_time?: number
  errors?: string[]
}

export interface BasicStatsResponse {
  total_facts?: number
  total_categories?: number
  total_vectors?: number
  last_updated?: string
}

/**
 * Individual fact item from categorized facts response
 */
export interface CategorizedFact {
  key: string
  title: string
  content: string
  // Issue #12370: full_content removed from the browse list — the full
  // document is lazy-loaded per fact via GET /knowledge_base/fact/{fact_key}.
  category: string
  type: string
  metadata: Record<string, unknown>
}

/**
 * Response from /api/knowledge_base/facts/by_category endpoint
 *
 * Issue #12394: `limit`/`offset` are applied per category. `total_facts` is
 * the count returned in this page (sum across categories); `total_count` is
 * the true sum across all matching categories. `has_more` is true when at
 * least one category has additional facts beyond this page.
 */
export interface CategorizedFactsResponse {
  categories: Record<string, CategorizedFact[]>
  total_facts: number
  total_count?: number
  limit?: number
  offset?: number
  has_more?: boolean
  category_filter?: string | null
}

/**
 * Category filter option for UI components
 */
export interface CategoryFilterOption {
  value: string | null
  label: string
  icon: string
  count: number
}

// ============================================================================
// Source Verification & Provenance Types (Issue #1253)
// ============================================================================

/**
 * Provenance metadata attached to knowledge base entries.
 * Tracks source origin, verification status, and chain of custody.
 */
export interface ProvenanceMetadata {
  source_type: 'manual_upload' | 'url_fetch' | 'web_research' | 'connector'
  verification_status: 'unverified' | 'pending_review' | 'verified' | 'rejected'
  verification_method: 'auto_quality' | 'user_approved' | 'connector_trusted' | null
  verified_by: string | null
  verified_at: string | null
  quality_score: number
  provenance_chain: Array<{
    action: string
    actor: string
    timestamp: string
  }>
  source_connector_id: string | null
}

/**
 * Verification mode configuration.
 * - autonomous: auto-approve sources above quality threshold
 * - collaborative: require user review for all sources
 */
export interface VerificationConfig {
  mode: 'autonomous' | 'collaborative'
  quality_threshold: number
}

/**
 * A source pending verification review.
 */
export interface PendingSource {
  fact_id: string
  content: string
  source_type: string
  quality_score: number
  timestamp: string
  domain: string | null
  title: string | null
  url: string | null
}

// ============================================================================
// Connector Types (Issue #1255)
// ============================================================================

/** Supported connector types for external data sources */
export type ConnectorType =
  | 'file_server'
  | 'web_crawler'
  | 'database'
  | 'gdrive'
  | 'onedrive'
  | 'gitlab'
  | 'gitea'
  | 'forgejo'

/**
 * Connector-specific settings bag. Each connector type populates a subset of
 * these optional fields (see ConnectorConfigModal build/apply logic). Kept as a
 * single flat interface because the backend stores them in one `config` object.
 */
export interface ConnectorSettings {
  // file_server
  base_path?: string
  max_file_size_mb?: number
  // web_crawler
  urls?: string[]
  max_depth?: number
  // database
  connection_string?: string
  query?: string
  id_column?: string
  content_columns?: string[]
  timestamp_column?: string
  // gdrive / onedrive
  source_type?: string
  drive_id?: string
  folder_id?: string
  folder_path?: string
  site_id?: string
  sync_subfolders?: boolean
  // gitlab / gitea / forgejo
  gitlab_url?: string
  gitea_url?: string
  token?: string
  project_ids?: string[]
  repos?: string[]
  sync_issues?: boolean
  sync_merge_requests?: boolean
  sync_files?: boolean
}

/**
 * Connector configuration as stored by the backend.
 * Each connector defines how to ingest data from an external source.
 */
export interface ConnectorConfig {
  connector_id: string
  connector_type: ConnectorType
  name: string
  config: ConnectorSettings
  schedule_cron: string | null
  verification_mode: 'autonomous' | 'collaborative'
  enabled: boolean
  created_at: string
  last_sync_at: string | null
  include_patterns: string[]
  exclude_patterns: string[]
  /**
   * Issue #4421: readiness tier.
   *   0 = Zero-config — works immediately.
   *   1 = Free key / env var needed (e.g. Notion integration token).
   *   2 = Credentials / OAuth / cookie needed (e.g. database, private GitHub).
   */
  tier?: number
  /** Issue #8148: max parallel source fetches. null = use connector class default. */
  max_concurrency?: number | null
}

/**
 * Runtime status of a connector, returned alongside config.
 */
export interface ConnectorStatus {
  connector_id: string
  is_healthy: boolean
  last_sync_at: string | null
  last_sync_status: 'success' | 'failed' | 'running' | 'never'
  documents_indexed: number
  last_error: string | null
}

/**
 * Result of a single sync operation.
 */
export interface SyncResult {
  connector_id: string
  started_at: string
  completed_at: string | null
  status: 'success' | 'failed' | 'partial'
  added: number
  updated: number
  deleted: number
  errors: string[]
}

/**
 * In-flight sync job state written to Redis during execution.
 * Issue #8149: returned by GET /knowledge_base/connectors/{id}/job.
 */
export interface ConnectorJobState {
  connector_id: string
  job_id: string
  started_at: string
  /** 'starting' while the claimed sync detects changes (#20755); then 'running'; then the result. */
  status: 'starting' | 'running' | 'success' | 'failed' | 'partial'
  sources_total: number
  sources_done: number
  sources_failed: number
  worker_id: string
  last_updated: string
}

/**
 * Single enriched history record.
 * Issue #8149: adds duration_seconds, sources_total, sources_done.
 */
export interface ConnectorHistoryEntry {
  connector_id: string
  started_at: string
  completed_at: string | null
  status: string | null
  added: number | null
  updated: number | null
  deleted: number | null
  errors: string[] | number | null
  /** Stored, but worth a look (#24294). Entries written before #24337 have none. */
  warnings?: string[] | null
  duration_seconds: number | null
  sources_total: number | null
  sources_done: number | null
}

/**
 * Response from GET /knowledge_base/connectors/scheduler/leader.
 * Issue #8149.
 */
export interface ConnectorLeaderState {
  leader: string | null
}

/** The other documents that hold the same text as a search hit (#24060). */
export interface SearchCopies {
  also_in?: { id: string; title: string }[]
}
