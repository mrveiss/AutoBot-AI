// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { ApiClientBase, httpErrorFrom, requireOk, type RawRequestOptions, type TransportRequestOptions } from '@autobot/ui'
import type { paths } from '@/types/generated/api';
import appConfig from '@/config/AppConfig.js';
import { createLogger } from '@/utils/debugUtils';
import { getApiBase, getBackendUrl } from '@/config/ssot-config';
import { getRequestCompanyId } from '@/utils/orgContext';
import { readStoredAuthToken } from '@/utils/authToken';
import { forgetRejectedSession } from '@/utils/rejectedSession';
import { CircuitBreakerError, runWithCircuitBreaker } from '@/utils/apiCircuitBreaker';
import { monitorApiCall } from '@/utils/apiCallMonitor';
import { readSseJson } from '@/utils/sseReader';

// Create scoped logger for ApiClient
const logger = createLogger('ApiClient');

// Type definitions for API client

export interface ApiRequestOptions extends TransportRequestOptions {
  /** Opt in to fail-fast circuit breaking, keyed by the dependency name (#11682). */
  circuitBreaker?: string;
}

export interface ChatMessageOptions {
  chatId?: string;
  session_id?: string;
  message_type?: string;
  metadata?: Record<string, unknown>;
}

export interface TerminalSessionConfig {
  user_id?: string;
  security_level?: string;
  enable_logging?: boolean;
  enable_workflow_control?: boolean;
  initial_directory?: string;
}

export interface AgentTerminalSessionConfig {
  agent_id?: string;
  agent_role?: string;
  conversation_id?: string;
  host?: string;
  metadata?: Record<string, unknown>;
}

export interface TerminalCommandOptions {
  timeout?: number; // ms; omitted, the backend's own default applies
  cwd?: string;
  env?: Record<string, string>;
}

export interface ChatBrowserSessionConfig {
  conversation_id?: string;
  headless?: boolean;
  initial_url?: string;
}

export interface ChatMessageResponse {
  type: 'streaming' | 'json';
  response?: Response;
  data?: Record<string, unknown>;
}

// Enhanced ApiClient (#810). Which client to use when: docs/developer/FRONTEND_API_CLIENTS.md (#11682)
// Issue #598: All timeouts sourced from AppConfig (SINGLE SOURCE OF TRUTH)
// Convenience methods (get/post/put/delete) return parsed JSON data.
// Use rawRequest() for raw Response access (streaming, blobs).
// Callers keep importing the options type from here under its old name.
export type { ApiRequestOptions as RequestOptions };
type RequestOptions = ApiRequestOptions;

export class ApiClient extends ApiClientBase<RequestOptions, paths> {
  private baseUrl: string;
  private baseUrlPromise: Promise<string> | null;
  private settings: Record<string, unknown>;
  // BUG5: cache the /api/settings/ response for the session so it isn't
  // re-fetched (and re-timed-out) on every route navigation.
  private _apiSettingsCache: Record<string, unknown> | null = null;
  // #18493: the ETag of the settings the cache holds; a save sends it as If-Match, so a save made
  // against settings someone else has since changed is refused (409) instead of overwriting them.
  private _apiSettingsVersion: string | null = null;

  constructor() {
    super(appConfig.getTimeout('default'), logger);
    this.baseUrl = '';
    this.baseUrlPromise = null;
    this.settings = this._loadSettings();
    // Don't call initializeBaseUrl() in constructor to avoid circular dependency
    // It will be called lazily on first API request
  }

  // Public setter for base URL (used by plugin configuration)
  setBaseUrl(url: string): void {
    this.baseUrl = url;
  }

  updateBaseUrl(newBaseUrl: string): void {
    this.baseUrl = newBaseUrl;
  }

  invalidateCache(): void {
    try {
      appConfig.invalidateCache();
    } catch {
      Object.keys(localStorage).forEach(key => {
        if (key.startsWith('autobot_api_') || key.startsWith('autobot_config_')) {
          localStorage.removeItem(key);
        }
      });
    }
  }

  getConfiguration(): Record<string, unknown> {
    return {
      baseUrl: this.baseUrl,
      timeout: this.defaultTimeout,
      proxyMode: !this.baseUrl,
      settings: this.settings,
    };
  }

  // ==================================================================================
  // LOCAL SETTINGS (localStorage-based configuration)
  // ==================================================================================

  private _loadSettings(): Record<string, unknown> {
    try {
      const stored = localStorage.getItem('autobot_backend_settings');
      return stored ? JSON.parse(stored) : {};
    } catch (error) {
      logger.warn('Failed to load settings:', error);
      return {};
    }
  }

  saveLocalSettings(settings: Record<string, unknown>): void {
    try {
      localStorage.setItem('autobot_backend_settings', JSON.stringify(settings));
      this.settings = settings;
    } catch (error) {
      logger.error('Failed to save settings:', error);
    }
  }

  loadLocalSettings(): Record<string, unknown> {
    this.settings = this._loadSettings();
    return this.settings;
  }

  // ==================================================================================
  // BASE URL INITIALIZATION
  // ==================================================================================

  private async initializeBaseUrl(): Promise<void> {
    try {
      this.baseUrl = await appConfig.getApiUrl('');
    } catch {
      logger.warn('AppConfig initialization failed, using proxy mode fallback');
      this.baseUrl = this._detectBaseUrl();
    }
  }

  private _detectBaseUrl(): string {
    // Proxy mode: Vite dev server uses empty baseUrl for proxy
    const isViteDevServer = typeof window !== 'undefined' && window.location.port === '5173';
    if (isViteDevServer && import.meta.env.DEV) {
      return '';
    }

    // #19821: the one backend-origin rule (ssot-config getBackendUrl): an explicit
    // VITE_API_BASE_URL, otherwise proxy mode (empty = relative URLs via nginx, #919, #12339).
    return getBackendUrl();
  }

  private async ensureBaseUrl(): Promise<string> {
    if (this.baseUrl) {
      return this.baseUrl;
    }
    if (!this.baseUrlPromise) {
      this.baseUrlPromise = this.initializeBaseUrl().then(() => this.baseUrl);
    }
    return await this.baseUrlPromise;
  }

  // ==================================================================================
  // AUTH, 401 POLICY AND REQUEST HEADERS — the app-specific parts of the kit transport
  // ==================================================================================

  /**
   * `VITE_API_BASE_PATH` may be an absolute URL (see getApiBase), and callers build endpoints as
   * `${getApiBase()}/x`. Trust exactly that: same origin and the base's own path (or beneath it), by
   * parsed URL; never a string prefix, and never an endpoint carrying userinfo or backslash/whitespace.
   */
  protected isTrustedAbsoluteEndpoint(endpoint: string): boolean {
    // eslint-disable-next-line no-control-regex
    if (/[\\\u0000-\u0020]/.test(endpoint)) return false;
    try {
      const base = new URL(getApiBase());
      const target = new URL(endpoint);
      if (base.protocol !== 'http:' && base.protocol !== 'https:') return false;
      if (target.username || target.password || base.username || base.password) return false;
      if (target.origin !== base.origin) return false;
      const basePath = base.pathname.replace(/\/+$/, '');
      return target.pathname === basePath || target.pathname.startsWith(`${basePath}/`);
    } catch {
      return false; // getApiBase() is relative, or the endpoint is unparseable
    }
  }

  protected resolveBaseUrl(): Promise<string> {
    return this.ensureBaseUrl();
  }

  // JWT from localStorage (#827)
  protected getAuthToken(): string | null {
    return readStoredAuthToken();
  }

  // Contract keys carry the literal `/api` prefix; `VITE_API_BASE_PATH` may relocate it (a path or an absolute URL).
  // Apply the configured base to `call`/`callRaw` so they reach the route hand-built `${getApiBase()}/x` callers
  // do, and so `isAuthEndpoint` sees the same prefix (#12363). Keys outside `/api` (`/v1/...`) are sent as written.
  protected contractPath(path: string): string {
    const base = getApiBase();
    return path.startsWith('/api/') && base !== '/api' ? `${base}${path.slice('/api'.length)}` : path;
  }

  protected isAuthEndpoint(endpoint: string): boolean {
    return endpoint.includes(`${getApiBase()}/auth/`);
  }

  // Handle 401 — clear stored auth and redirect to login (#827).
  // Only destructive when the request carried a bearer token (#10750 A12):
  // a 401 on a token-less background call is not a session rejection.
  protected handleUnauthorized(endpoint: string, tokenWasAttached: boolean): void {
    if (!tokenWasAttached) {
      logger.debug(
        '401 on token-less request — not clearing session (no session to invalidate):',
        endpoint
      );
      return;
    }
    logger.warn('401 Unauthorized, clearing auth:', endpoint);
    forgetRejectedSession();
    if (
      typeof window !== 'undefined' &&
      !window.location.pathname.includes('/login')
    ) {
      const redirect = encodeURIComponent(
        window.location.pathname
      );
      window.location.href = `/login?redirect=${redirect}`;
    }
  }

  // Inject the selected company as org/tenant context (#10750 A5), only where orgContext.isCompanySurface says
  // so (never the personal /chat, #23167). Omitted when no company applies, so other requests are unaffected.
  protected decorateHeaders(headers: Record<string, string>): void {
    const orgId = getRequestCompanyId();
    if (orgId && !headers['X-Organization-Id']) {
      headers['X-Organization-Id'] = orgId;
    }
  }

  // Never retry a GET the circuit breaker refused, as well as 4xx.
  protected isNonRetryable(error: Error): boolean {
    return super.isNonRetryable(error) || error instanceof CircuitBreakerError;
  }

  protected uploadTimeout(): number {
    return appConfig.getTimeout('upload');
  }

  // Uploads go through XHR, which has no shared header path. The routes the main app uploads to
  // (e.g. /conversation-files/.../upload, gated by ownership in _authorize_file_operation, #20133) accept only an
  // Authorization bearer, X-Session-ID or the internal key, never a cookie, so send the bearer (#19983).
  protected authorizeUpload(xhr: XMLHttpRequest): void {
    const token = this.getAuthToken();
    if (token) xhr.setRequestHeader('Authorization', `Bearer ${token}`);
  }

  // Raw Response access (streaming, blobs); `circuitBreaker` opts in to fail-fast (#11682).
  async rawRequest(endpoint: string, options: RawRequestOptions<RequestOptions> = {}): Promise<Response> {
    const key = options.circuitBreaker;
    const send = () => (key
      ? runWithCircuitBreaker(key, () => super.rawRequest(endpoint, options))
      : super.rawRequest(endpoint, options));
    // Every kit-client fetch verb funnels through here, so this is the one place a call is timed for RUM (#21583).
    // XHR uploads (uploadFile/wireUpload) and direct fetch users bypass it.
    return monitorApiCall(options.method ?? 'GET', endpoint, send);
  }

  // ==================================================================================
  // CHAT API METHODS — corrected endpoints from #552
  // ==================================================================================

  async sendChatMessage(message: string, options: ChatMessageOptions = {}): Promise<ChatMessageResponse> {
    const response = await this.rawRequest(`${getApiBase()}/chat`, {
      method: 'POST',
      body: {
        content: message,
        role: 'user',
        session_id: options.chatId || options.session_id || null,
        message_type: options.message_type || 'text',
        metadata: options.metadata || {},
      },
    });

    if (!response.ok) {
      throw await httpErrorFrom(response);
    }

    const contentType = response.headers.get('content-type');
    if (contentType && contentType.includes('text/event-stream')) {
      return { type: 'streaming', response };
    }
    const data = await response.json();
    return { type: 'json', data };
  }

  async createNewChat(): Promise<Record<string, unknown>> {
    return await this.post(`${getApiBase()}/chat/sessions`, {});
  }

  async getChatList(options: RequestOptions = {}): Promise<Record<string, unknown>> {
    const timeout = options.timeout || appConfig.getTimeout('short');
    return await this.get(`${getApiBase()}/chat/sessions`, { ...options, timeout });
  }

  async getChatMessages(chatId: string): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/chat/sessions/${chatId}`);
  }

  async saveChatMessages(chatId: string, messages: Record<string, unknown>[]): Promise<Record<string, unknown>> {
    return await this.post(`${getApiBase()}/chats/${chatId}/save`, {
      data: { messages, name: '' },
    });
  }

  async deleteChat(chatId: string): Promise<Record<string, unknown>> {
    return await this.delete(`${getApiBase()}/chat/sessions/${chatId}`);
  }

  async updateChatSession(chatId: string, updates: Record<string, unknown>): Promise<Record<string, unknown>> {
    return await this.put(`${getApiBase()}/chat/sessions/${chatId}`, updates);
  }

  /** Assign an Unassigned chat to a company (#21997); owner only, audited, refused (409) once it has one. */
  async assignChatCompany(chatId: string, companyId: string) {
    return await this.call('post', '/api/chat/sessions/{session_id}/company', {
      path: { session_id: chatId },
      body: { company_id: companyId },
    });
  }

  // ==================================================================================
  // STREAMING METHODS
  // ==================================================================================

  // #22388: the one streaming send. The body is the route's generated ChatMessage; `onChunk` gets each SSE frame.
  async sendStreamingMessage<T = unknown>(
    message: string,
    sessionId: string,
    onChunk?: (chunk: T) => void,
    options: Pick<ChatMessageOptions, 'message_type' | 'metadata'> = {}
  ): Promise<void> {
    const response = await this.callRaw('post', '/api/chat/stream', {
      body: {
        content: message,
        role: 'user',
        session_id: sessionId,
        message_type: options.message_type || 'text',
        metadata: options.metadata || {},
        // The route's own defaults; the generated type lists these fields as required.
        use_ai_stack: true,
        use_knowledge_base: true,
        response_style: 'conversational',
        include_sources: true,
      },
    });
    const { body } = await requireOk(response);
    if (!body) throw new Error('Streaming response has no readable body');
    await readSseJson<T>(body, onChunk, (error) => logger.warn('Failed to parse streaming chunk:', error));
  }

  async exportChatSession(sessionId: string, format: string = 'json'): Promise<Blob> {
    const response = await this.rawRequest(
      `${getApiBase()}/chat/sessions/${sessionId}/export?format=${format}`,
      { method: 'GET' }
    );
    return (await requireOk(response)).blob();
  }

  async getChatStats(): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/chat/stats`);
  }

  // ==================================================================================
  // SETTINGS & HEALTH API METHODS
  // ==================================================================================

  async getSettings(options: RequestOptions = {}): Promise<Record<string, unknown>> {
    // BUG5: serve from the per-session cache so navigating between routes does
    // not re-fetch /api/settings/ (which was timing out and spamming WARNs).
    if (this._apiSettingsCache) return this._apiSettingsCache;

    const timeout = options.timeout || appConfig.getTimeout('short');
    try {
      // One attempt only, and no console noise — failure falls back to built-in
      // defaults that are cached for the rest of the session.
      const response = await this.callRaw('get', '/api/settings/', { ...options, timeout });
      if (!response.ok) throw await httpErrorFrom(response);
      this._apiSettingsCache = (await response.json()) as Record<string, unknown>;
      this._apiSettingsVersion = response.headers.get('ETag');
      return this._apiSettingsCache;
    } catch {
      logger.debug('Settings unavailable on startup — using defaults for this session');
      this._apiSettingsCache = {};
      this._apiSettingsVersion = null;
      return this._apiSettingsCache;
    }
  }

  /** Drop the cached settings and read them again: what a user does after a save was refused as stale (#18493). */
  async reloadSettings(options: RequestOptions = {}): Promise<Record<string, unknown>> {
    this._apiSettingsCache = null;
    this._apiSettingsVersion = null;
    return this.getSettings(options);
  }

  /**
   * Save settings. When the cache holds a version, the save is conditional on it: if someone else
   * changed the settings since, this throws an HttpError with status 409 and nothing is written (#18493).
   */
  async saveSettings(settings: Record<string, unknown>): Promise<Record<string, unknown>> {
    const headers = this._apiSettingsVersion ? { 'If-Match': this._apiSettingsVersion } : undefined;
    const response = await this.callRaw('post', '/api/settings/', { body: settings, headers });
    if (!response.ok) throw await httpErrorFrom(response);
    const saved = (await response.json()) as Record<string, unknown>;
    // Keep the session cache in sync with what we just persisted.
    this._apiSettingsCache = saved ?? settings;
    this._apiSettingsVersion = response.headers.get('ETag');
    return saved;
  }

  async getSystemHealth(): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/system/health`, {
      timeout: appConfig.getTimeout('health'),
    });
  }

  async getServiceHealth(): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/monitoring/services/health`, {
      timeout: appConfig.getTimeout('health'),
    });
  }

  async checkHealth(): Promise<boolean> {
    try {
      const health = await this.get<Record<string, unknown>>(`${getApiBase()}/health`, {
        timeout: appConfig.getTimeout('health'),
      });
      return health?.status === 'healthy';
    } catch (error) {
      logger.warn('Health check failed:', error);
      return false;
    }
  }

  async checkChatHealth(): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/chat/health`, {
      timeout: appConfig.getTimeout('health'),
    });
  }

  async validateConnection(): Promise<boolean> {
    try {
      return await appConfig.validateConnection();
    } catch {
      return await this.checkHealth();
    }
  }

  // ==================================================================================
  // TERMINAL API METHODS — corrected endpoints from #73, #552
  // ==================================================================================

  async createTerminalSession(config: TerminalSessionConfig = {}): Promise<Record<string, unknown>> {
    const payload = {
      user_id: config.user_id || 'default',
      security_level: config.security_level || 'standard',
      enable_logging: config.enable_logging !== undefined ? config.enable_logging : false,
      enable_workflow_control: config.enable_workflow_control !== undefined
        ? config.enable_workflow_control : true,
      initial_directory: config.initial_directory || null,
    };
    return await this.post(`${getApiBase()}/terminal/sessions`, payload);
  }

  async createAgentTerminalSession(config: AgentTerminalSessionConfig = {}): Promise<Record<string, unknown>> {
    const payload = {
      agent_id: config.agent_id || `agent_${Date.now()}`,
      agent_role: config.agent_role || 'chat_agent',
      conversation_id: config.conversation_id || null,
      host: config.host || 'main',
      metadata: config.metadata || null,
    };
    return await this.post(`${getApiBase()}/agent-terminal/sessions`, payload);
  }

  async getTerminalSessions(): Promise<Record<string, unknown>[]> {
    const response = await this.get<Record<string, unknown>>(`${getApiBase()}/terminal/sessions`);
    return (response.sessions || []) as Record<string, unknown>[];
  }

  async getAgentTerminalSessions(filters: {
    agent_id?: string;
    conversation_id?: string;
  } = {}): Promise<Record<string, unknown>[]> {
    const params = new URLSearchParams();
    if (filters.agent_id) params.append('agent_id', filters.agent_id);
    if (filters.conversation_id) params.append('conversation_id', filters.conversation_id);
    const query = params.toString() ? `?${params.toString()}` : '';
    const response = await this.get<Record<string, unknown>>(`${getApiBase()}/agent-terminal/sessions${query}`);
    return (response.sessions || []) as Record<string, unknown>[];
  }

  async getTerminalSessionInfo(sessionId: string): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/terminal/sessions/${sessionId}`);
  }

  async getAgentTerminalSessionInfo(sessionId: string): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/agent-terminal/sessions/${sessionId}`);
  }

  async deleteTerminalSession(sessionId: string): Promise<Record<string, unknown>> {
    return await this.delete(`${getApiBase()}/terminal/sessions/${sessionId}`);
  }

  async deleteAgentTerminalSession(sessionId: string): Promise<Record<string, unknown>> {
    return await this.delete(`${getApiBase()}/agent-terminal/sessions/${sessionId}`);
  }

  async executeTerminalCommand(command: string, options: TerminalCommandOptions = {}): Promise<Record<string, unknown>> {
    return await this.post(`${getApiBase()}/terminal/command`, {
      command,
      timeout: options.timeout != null ? options.timeout / 1000 : undefined, // CommandRequest: seconds (#17856)
      working_directory: options.cwd ?? null,
      environment: options.env ?? null,
    });
  }

  // ==================================================================================
  // BROWSER SESSION API METHODS — from Issue #73
  // ==================================================================================

  async getOrCreateChatBrowserSession(config: ChatBrowserSessionConfig = {}): Promise<Record<string, unknown>> {
    return await this.post(`${getApiBase()}/research-browser/chat-session`, {
      conversation_id: config.conversation_id,
      headless: config.headless || false,
      initial_url: config.initial_url || null,
    });
  }

  async getChatBrowserSession(conversationId: string): Promise<Record<string, unknown>> {
    return await this.get(`${getApiBase()}/research-browser/chat-session/${conversationId}`);
  }

  async deleteChatBrowserSession(conversationId: string): Promise<Record<string, unknown>> {
    return await this.delete(`${getApiBase()}/research-browser/chat-session/${conversationId}`);
  }
}

// Lazy singleton to avoid circular dependency during module initialization
let apiClientInstance: ApiClient | null = null;

function getApiClient(): ApiClient {
  if (!apiClientInstance) {
    apiClientInstance = new ApiClient();
    // Initialize base URL asynchronously after instance creation
    apiClientInstance['initializeBaseUrl']();
  }
  return apiClientInstance;
}

// Export getter as default for backwards compatibility
export default new Proxy({} as ApiClient, {
  get(target, prop) {
    return getApiClient()[prop as keyof ApiClient];
  },
  apply(_target, _thisArg, _args) {
    return getApiClient();
  }
});
