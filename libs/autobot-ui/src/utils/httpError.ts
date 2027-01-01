// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// HttpError — what both apps' canonical API clients throw for a non-2xx response (#12363).
// They threw a bare `Error('HTTP <status>: <message>')`, so a caller needing the status or
// the backend's `detail` parsed the message or reached for axios. The message text is kept
// for logs and display; read `status` / `detail` instead of parsing it.

/**
 * The text of a response `detail` a user may read: a string as is, or the `error.message` of the standard
 * error envelope (`{ error: { message, code, category, trace_id } }`, what `@with_error_handling` raises).
 * A FastAPI validation list yields its `msg` values. Any other object is null, never its JSON, so callers
 * fall back to their own i18n text (#22965).
 */
export function detailText(raw: unknown): string | null {
  if (typeof raw === 'string') return raw
  if (Array.isArray(raw)) return validationText(raw)
  const message = ((raw as { error?: { message?: unknown } } | null)?.error)?.message
  return typeof message === 'string' && message ? message : null
}

/** FastAPI 422 `detail` list: each `msg`, prefixed by the last `loc` element, joined with '; '; null with no `msg`. */
function validationText(items: unknown[]): string | null {
  const parts: string[] = []
  for (const item of items) {
    const { msg, loc } = (item ?? {}) as { msg?: unknown; loc?: unknown }
    if (typeof msg !== 'string' || !msg) continue
    const field = Array.isArray(loc) ? loc[loc.length - 1] : undefined
    parts.push(typeof field === 'string' || typeof field === 'number' ? `${field}: ${msg}` : msg)
  }
  return parts.length ? parts.join('; ') : null
}

export class HttpError extends Error {
  /** The response status, e.g. 404. */
  readonly status: number
  /** The parsed error body, or null when it was not JSON. */
  readonly details: Record<string, unknown> | null

  constructor(status: number, message?: string, details: Record<string, unknown> | null = null) {
    super(message ? `HTTP ${status}: ${message}` : `HTTP ${status}`)
    this.name = 'HttpError'
    this.status = status
    this.details = details
  }

  /**
   * The error a view throws for a non-2xx response whose body may carry a `detail`: with a
   * detail the message is that text exactly (what the user reads) and `details` is `{ detail }`;
   * without one it is the usual `HTTP <status>[: statusText]`. `status` is kept either way.
   */
  static withDetail(status: number, statusText?: string, detail?: unknown): HttpError {
    if (detail == null) return new HttpError(status, statusText)
    const error = new HttpError(status, statusText, { detail })
    const text = detailText(detail)
    if (text != null) error.message = text
    return error
  }

  /** The backend's own `detail` text when it sent one (FastAPI's error shape), else null. */
  get detail(): string | null {
    return detailText(this.details?.detail)
  }

  /** The backend's stable refusal code, `{"detail": {"code": ...}}`, else null: match on it, never on the text. */
  get code(): string | null {
    const detail = this.details?.detail as { code?: unknown } | null | undefined
    return typeof detail === 'object' && detail !== null && typeof detail.code === 'string' ? detail.code : null
  }
}

/** Narrowing helper for catch blocks: `if (isHttpError(e) && e.status === 404)`. */
export function isHttpError(value: unknown): value is HttpError {
  return value instanceof HttpError
}

/**
 * The text to show a user for a failed call: the backend's own `detail` for an HttpError (never the
 * raw `HTTP <status>` message), the message of any other Error, else the caller's `fallback`.
 */
export function httpErrorText(err: unknown, fallback: string): string {
  if (isHttpError(err)) return err.detail || fallback
  return err instanceof Error && err.message ? err.message : fallback
}

/** A 4xx HttpError: the request itself was wrong, so retrying it cannot succeed. */
export function isHttpClientError(value: unknown): value is HttpError {
  return isHttpError(value) && value.status >= 400 && value.status < 500
}

/** Status, message and parsed body of a failed Response (both apps' clients, #12363). */
export interface ErrorInfo {
  status: number
  message: string
  details: Record<string, unknown> | null
}

/**
 * Read a failed Response: the message is the readable text of the body's `error`, `message` or `detail`
 * (a string, or the standard error envelope, top-level or under `detail`). A body with none of those
 * reads as the status text, never as the body's JSON (#22965).
 */
export async function extractErrorInfo(response: Response): Promise<ErrorInfo> {
  const fallback = response.statusText || 'Unknown error'
  try {
    const errorData = await response.json()
    const candidates = [errorData.error, errorData.message, errorData.detail]
    // A top-level envelope puts `{ message }` straight under `error`; re-wrapping it lets detailText read it.
    const readable = candidates.map((c) => detailText(c) ?? detailText({ error: c })).find((text) => text)
    return { status: response.status, message: readable || fallback, details: errorData }
  } catch {
    return { status: response.status, message: fallback, details: null }
  }
}

/** The HttpError a client throws for a non-2xx Response: `throw await httpErrorFrom(response)`. */
export async function httpErrorFrom(response: Response): Promise<HttpError> {
  const info = await extractErrorInfo(response)
  return new HttpError(response.status, info.message, info.details)
}

/**
 * `response` itself when it is a 2xx, else the client's HttpError with the server's reason. `rawRequest` and
 * `callRaw` do not throw for a refusal, so whoever reads their body as a file asks this first (#24278).
 */
export async function requireOk(response: Response): Promise<Response> {
  if (!response.ok) throw await httpErrorFrom(response)
  return response
}

/** A 2xx body as JSON; a 204 or a non-JSON body reads as `{}`. */
export async function parseJsonBody<T>(response: Response): Promise<T> {
  if (response.status === 204) return {} as T
  const contentType = response.headers.get('content-type')
  if (contentType && contentType.includes('application/json')) return (await response.json()) as T
  return {} as T
}
