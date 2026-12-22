// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import type { ApiResponse, RequestOptions } from '@/types/models'
import { fetchWithAuth } from '@/utils/fetchWithAuth'
import { describeFailedResponse, extractErrorMessage, isRequestTimeout } from '@/utils/errorExtract'
import { getApiBase, getBackendUrl } from '@/config/ssot-config'
import i18n from '@/i18n'

// Note: Window.rum type is defined in @/utils/RumAgent.ts

export interface ApiConfig {
  baseUrl: string
  timeout: number
  headers?: Record<string, string>
}

export interface CacheEntry {
  data: unknown
  expires: number
  endpoint: string
}

export class ApiRepository {
  private baseUrl: string
  private timeout: number
  private defaultHeaders: Record<string, string>
  private cache: Map<string, CacheEntry>
  private cacheConfig: {
    defaultTTL: number
    maxSize: number
    endpoints: Record<string, number>
  }

  constructor(config?: Partial<ApiConfig>) {
    this.baseUrl = config?.baseUrl || this.getDefaultBaseUrl()
    this.timeout = config?.timeout || 30000
    this.defaultHeaders = {
      'Content-Type': 'application/json',
      ...config?.headers
    }

    // Initialize cache
    this.cache = new Map()
    this.cacheConfig = {
      defaultTTL: 5 * 60 * 1000, // 5 minutes
      maxSize: 100,
      endpoints: {
        [`${getApiBase()}/settings/`]: 10 * 60 * 1000, // 10 minutes
        [`${getApiBase()}/system/health`]: 30 * 1000,   // 30 seconds
        [`${getApiBase()}/prompts/`]: 15 * 60 * 1000,   // 15 minutes
        [`${getApiBase()}/chats`]: 2 * 60 * 1000,       // 2 minutes
      }
    }
  }

  private getDefaultBaseUrl(): string {
    // #19821: the one backend-origin rule (ssot-config getBackendUrl): an explicit
    // VITE_API_BASE_URL wins, otherwise same-origin proxy mode. A baked host/port
    // no longer builds an absolute origin here -- that is the CSP-blocked origin #12339 removed.
    return getBackendUrl();
  }

  // Cache management
  private getCacheKey(endpoint: string, params?: Record<string, unknown>): string {
    return `${endpoint}:${JSON.stringify(params || {})}`
  }

  private getCachedData(cacheKey: string): unknown | null {
    const entry = this.cache.get(cacheKey)
    if (!entry) return null

    if (Date.now() > entry.expires) {
      this.cache.delete(cacheKey)
      return null
    }

    return entry.data
  }

  private setCachedData(cacheKey: string, data: unknown, endpoint: string): void {
    const ttl = this.cacheConfig.endpoints[endpoint] || this.cacheConfig.defaultTTL
    const expires = Date.now() + ttl

    // Manage cache size - fix TypeScript error with proper key handling
    if (this.cache.size >= this.cacheConfig.maxSize) {
      const firstEntry = this.cache.keys().next()
      if (firstEntry.value) {
        this.cache.delete(firstEntry.value)
      }
    }

    this.cache.set(cacheKey, { data, expires, endpoint })
  }

  private trackApiCall(method: string, endpoint: string, startTime: number, endTime: number, status: number | string, error?: Error, timedOut = false): void {
    // Fix TypeScript error with proper window.rum type checking
    if (typeof window !== 'undefined' && (window as unknown as Record<string, unknown>).rum && typeof ((window as unknown as Record<string, unknown>).rum as Record<string, unknown>)?.trackApiCall === 'function') {
      ((window as unknown as Record<string, unknown>).rum as { trackApiCall: (...args: unknown[]) => void }).trackApiCall(method, endpoint, startTime, endTime, status, error, timedOut)
    }
  }

  // Core request method
  async request<T = unknown>(endpoint: string, options: RequestOptions = {}): Promise<ApiResponse<T>> {
    const url = `${this.baseUrl}${endpoint}`
    const method = options.method || 'GET'
    const startTime = performance.now()

    // Check cache for GET requests
    if (method === 'GET' && !options.skipCache) {
      const cacheKey = this.getCacheKey(endpoint, options.params as Record<string, unknown>)
      const cachedData = this.getCachedData(cacheKey)

      if (cachedData) {
        return {
          data: cachedData,
          ok: true,
          status: 200,
          statusText: 'OK',
          headers: new Headers({ 'x-cache': 'hit' })
        } as ApiResponse<T>
      }
    }

    const config: RequestInit = {
      method,
      headers: {
        ...this.defaultHeaders,
        ...options.headers
      },
      ...options
    }

    const controller = new AbortController()
    const timeoutId = setTimeout(() => controller.abort(), this.timeout)

    try {
      const response = await fetchWithAuth(url, {
        ...config,
        signal: controller.signal
      })

      const endTime = performance.now()

      if (!response.ok) {
        this.trackApiCall(method, endpoint, startTime, endTime, response.status)
        // #17528: read the body before throwing. Every reason the backend computed for
        // the rejection lives there, and this line used to discard all of it -- the
        // knowledge upload endpoint tells a user their PDF is a scan needing OCR, names
        // the 10MB limit and lists the accepted extensions, and none of it ever arrived.
        //
        // The abort timer stays ARMED across that read and is cleared after it. Reading
        // the body is a second trip to the network: a server that sends headers and then
        // stalls would otherwise hang here forever, because clearing the timer first
        // disarms the only thing that bounds it. Aborting mid-read rejects response.text(),
        // which describeFailedResponse catches, so the deadline degrades to the bare
        // status line instead of a hang.
        const message = await describeFailedResponse(response)
        clearTimeout(timeoutId)
        throw new Error(message)
      }

      clearTimeout(timeoutId)

      const contentType = response.headers.get('content-type')

      // CRITICAL FIX: For streaming responses, return raw Response without consuming body
      if (contentType?.includes('text/event-stream')) {
        this.trackApiCall(method, endpoint, startTime, endTime, response.status)
        return {
          data: response as unknown as T, // Return raw response for streaming
          ok: response.ok,
          status: response.status,
          statusText: response.statusText,
          headers: response.headers
        } as ApiResponse<T>
      }

      // Parse response data for non-streaming responses
      let data: T

      if (contentType?.includes('application/json')) {
        data = await response.json()
      } else if (contentType?.includes('text/')) {
        data = await response.text() as T
      } else {
        data = await response.blob() as T
      }

      // Cache successful GET responses
      if (method === 'GET' && !options.skipCache) {
        const cacheKey = this.getCacheKey(endpoint, options.params as Record<string, unknown>)
        this.setCachedData(cacheKey, data, endpoint)
      }

      this.trackApiCall(method, endpoint, startTime, endTime, response.status)

      return {
        data,
        ok: response.ok,
        status: response.status,
        statusText: response.statusText,
        headers: response.headers
      } as ApiResponse<T>

    } catch (error: unknown) {
      const endTime = performance.now()
      clearTimeout(timeoutId)

      if (error instanceof Error && error.name === 'AbortError') {
        const timeoutError = new Error(`Request timeout: ${method} ${endpoint} took longer than ${this.timeout}ms`)
        // The only abort source is this request's own timer, so an abort here is a timeout (#21583).
        this.trackApiCall(method, endpoint, startTime, endTime, 'timeout', timeoutError, true)
        throw timeoutError
      }

      const errMsg = extractErrorMessage(error, i18n.global.t('common.unknownError'))
      if (errMsg === 'Failed to fetch') {
        const networkError = new Error(`Network error: Cannot connect to ${this.baseUrl}`)
        this.trackApiCall(method, endpoint, startTime, endTime, 'network_error', networkError)
        throw networkError
      }

      const errorObj = error instanceof Error ? error : new Error(errMsg)
      this.trackApiCall(method, endpoint, startTime, endTime, 'error', errorObj, isRequestTimeout(error))
      throw error
    }
  }

  // HTTP methods
  async get<T = unknown>(endpoint: string, options: Omit<RequestOptions, 'method'> = {}): Promise<ApiResponse<T>> {
    return this.request<T>(endpoint, { ...options, method: 'GET' })
  }

  async post<T = unknown>(endpoint: string, data?: unknown, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<ApiResponse<T>> {
    const config: RequestOptions = { ...options, method: 'POST' }

    if (data) {
      if (data instanceof FormData) {
        // Remove content-type header for FormData
        const headers = { ...config.headers }
        delete headers['Content-Type']
        config.headers = headers
        config.body = data
      } else {
        config.body = JSON.stringify(data)
      }
    }

    return this.request<T>(endpoint, config)
  }

  async put<T = unknown>(endpoint: string, data?: unknown, options: Omit<RequestOptions, 'method' | 'body'> = {}): Promise<ApiResponse<T>> {
    const config: RequestOptions = { ...options, method: 'PUT' }
    if (data) {
      config.body = JSON.stringify(data)
    }
    return this.request<T>(endpoint, config)
  }

  async delete<T = unknown>(endpoint: string, options: Omit<RequestOptions, 'method'> = {}): Promise<ApiResponse<T>> {
    return this.request<T>(endpoint, { ...options, method: 'DELETE' })
  }

  // Utility methods
  setBaseUrl(url: string): void {
    this.baseUrl = url
  }

  getBaseUrl(): string {
    return this.baseUrl
  }

  setTimeout(timeout: number): void {
    this.timeout = timeout
  }

  clearCache(pattern?: string): void {
    if (pattern) {
      for (const [key] of this.cache.entries()) {
        if (key.includes(pattern)) {
          this.cache.delete(key)
        }
      }
    } else {
      this.cache.clear()
    }
  }

  getCacheStats() {
    return {
      size: this.cache.size,
      maxSize: this.cacheConfig.maxSize,
      entries: Array.from(this.cache.entries()).map(([key, entry]) => ({
        key,
        endpoint: entry.endpoint,
        expiresIn: Math.max(0, entry.expires - Date.now()),
        size: JSON.stringify(entry.data).length
      }))
    }
  }

  async testConnection(): Promise<{ connected: boolean; latency?: number; message: string }> {
    try {
      const start = Date.now()
      await this.get(`${getApiBase()}/system/health`)
      const latency = Date.now() - start

      return {
        connected: true,
        latency,
        message: `Connected (${latency}ms)`
      }
    } catch (error: unknown) {
      return {
        connected: false,
        message: `Connection failed: ${extractErrorMessage(error, i18n.global.t('common.unknownError'))}`
      }
    }
  }
}
