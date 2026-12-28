// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * useWebResearch — API calls for the 4-tab Web Research panel (MVA-344).
 *
 * Endpoints:
 *   POST /knowledge/scrape   → ScrapeResponse
 *   POST /knowledge/crawl    → CrawlResponse   (long-running, pair with usePollingJob)
 *   POST /knowledge/site-map → SiteMapResponse (long-running, pair with usePollingJob)
 *   POST /knowledge/extract  → ExtractResponse
 */

import { httpErrorFrom } from '@autobot/ui'
import apiClient from '@/utils/ApiClient'
import { getApiBase } from '@/config/ssot-config'

// ── Scrape ─────────────────────────────────────────────────────────────────

export interface ScrapeRequest {
  url: string
  render?: 'auto' | 'fast' | 'playwright'
  ingest?: boolean
  format?: 'markdown' | 'html' | 'json'
}

export interface ScrapeMetadata {
  title: string
  fetched_at: string
}

export interface ScrapeResponse {
  url: string
  markdown?: string
  html?: string
  metadata: ScrapeMetadata
  indexed: boolean
  /** Why the page was not stored: the server's sentence, read from a response header (#23753). */
  notIndexedReason?: string | null
}

// ── Crawl ──────────────────────────────────────────────────────────────────

export interface CrawlRequest {
  seeds: string[]
  max_depth?: number
  max_pages?: number
  respect_robots?: boolean
  ingest?: boolean
  same_origin?: boolean
  render?: 'auto' | 'fast' | 'playwright'
}

export interface CrawlPageEntry {
  url: string
  markdown: string
  depth: number
  success: boolean
}

export interface CrawlResponse {
  pages: CrawlPageEntry[]
  count: number
  indexed: boolean
}

// ── Site Map ───────────────────────────────────────────────────────────────

export interface SiteMapRequest {
  domain: string
  max_urls?: number
  respect_robots?: boolean
}

export interface SiteMapUrlEntry {
  url: string
  title: string | null
  depth: number
}

export interface SiteMapResponse {
  domain: string
  source: string
  urls: SiteMapUrlEntry[]
  count: number
}

// ── Extract ────────────────────────────────────────────────────────────────

export interface ExtractRequest {
  url: string
  schema: Record<string, unknown>
  render?: 'auto' | 'fast' | 'playwright'
  ingest?: boolean
}

export interface ExtractResponse {
  url: string
  data: Record<string, unknown>
  schema_valid: boolean
}

// ── Composable ─────────────────────────────────────────────────────────────

export function useWebResearch() {
  const base = getApiBase()

  async function scrapePage(req: ScrapeRequest): Promise<ScrapeResponse> {
    // rawRequest, not post: the reason a page was not stored arrives in a header (#23753).
    const res = await apiClient.rawRequest(`${base}/knowledge/scrape`, { method: 'POST', body: req })
    if (!res.ok) throw await httpErrorFrom(res)
    const answer = (await res.json()) as ScrapeResponse
    return { ...answer, notIndexedReason: res.headers.get('X-Not-Indexed-Reason') }
  }

  function crawlSite(req: CrawlRequest): Promise<CrawlResponse> {
    return apiClient.post<CrawlResponse>(`${base}/knowledge/crawl`, req)
  }

  function findPages(req: SiteMapRequest): Promise<SiteMapResponse> {
    return apiClient.post<SiteMapResponse>(`${base}/knowledge/site-map`, req)
  }

  function extractData(req: ExtractRequest): Promise<ExtractResponse> {
    return apiClient.post<ExtractResponse>(`${base}/knowledge/extract`, req)
  }

  return { scrapePage, crawlSite, findPages, extractData }
}
