// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Shared error extraction utilities for converting unknown caught errors
 * into user-friendly messages. Used across composables and services.
 * Issue #2861: Replaces `catch (err: any)` patterns with type-safe extraction.
 */

import { detailText, httpErrorText, isHttpError, RequestTimeoutError } from '@autobot/ui'
import i18n from '@/i18n'

interface AxiosLikeError {
  response?: {
    data?: {
      detail?: string | { message?: string; error?: { message?: string } }
      message?: string
    }
  }
  message?: string
}

function isAxiosLikeError(err: unknown): err is AxiosLikeError {
  return (
    typeof err === 'object' &&
    err !== null &&
    'response' in err
  )
}

/**
 * What a user reads for a failed call. An HttpError's `message` is log text (`HTTP 500: ...`), so it shows its
 * backend `detail` or the caller's translated `fallback` instead (#23023, the `httpErrorText` contract).
 */
export function extractApiErrorMessage(err: unknown, fallback: string): string {
  if (isHttpError(err)) return httpErrorText(err, fallback)
  if (isAxiosLikeError(err)) {
    const detail = err.response?.data?.detail
    if (typeof detail === 'string' && detail) return detail
    // A structured detail ({code, message, ...}) is read as its message, never returned as the object.
    if (detail && typeof detail === 'object' && detail.message) return detail.message
    // The standard error envelope ({error: {message, ...}}) is read as its message (#22965).
    const enveloped = detailText(detail)
    if (enveloped) return enveloped
    const message = err.response?.data?.message
    if (message) return message
  }
  if (err instanceof Error) return err.message
  if (typeof err === 'string') return err
  return fallback
}

/** As `extractApiErrorMessage` without the axios shapes; an HttpError shows its `detail` or `fallback` (#23023). */
export function extractErrorMessage(err: unknown, fallback: string): string {
  if (isHttpError(err)) return httpErrorText(err, fallback)
  if (err instanceof Error) return err.message
  if (typeof err === 'string') return err
  return fallback
}

/** True for the API client's typed timeout and for a fetch aborted by AbortSignal.timeout(). Never reads message text. */
export function isRequestTimeout(error: unknown): boolean {
  if (error instanceof RequestTimeoutError) return true
  return typeof error === 'object' && error !== null && (error as { name?: unknown }).name === 'TimeoutError'
}

// ==================== Failed-response bodies (#17528) ====================

/** Pull a human-readable string out of one of the backend's error shapes. */
function detailFromPayload(payload: unknown): string {
  if (typeof payload === 'string') return payload.trim()
  if (!payload || typeof payload !== 'object') return ''

  // FastAPI's request-validation 422: detail is a list of per-field errors.
  if (Array.isArray(payload)) {
    return payload
      .map(item => {
        if (typeof item === 'string') return item
        const msg = (item as Record<string, unknown>)?.msg
        return typeof msg === 'string' ? msg : ''
      })
      .filter(Boolean)
      .join('; ')
  }

  const obj = payload as Record<string, unknown>

  // `_raise_or_return_error` wraps APIErrorResponse.to_dict(), so the sentence
  // sits at error.message rather than at the top level.
  const nested = obj.error
  if (nested && typeof nested === 'object') {
    // `details.reason` is the client-safe sentence (#21999); `message` is the generic one.
    const nestedObj = nested as Record<string, unknown>
    const details = nestedObj.details
    const reason = details && typeof details === 'object' ? (details as Record<string, unknown>).reason : undefined
    if (typeof reason === 'string' && reason.trim()) return reason.trim()
    const message = nestedObj.message
    if (typeof message === 'string' && message.trim()) return message.trim()
  }

  for (const key of ['detail', 'error', 'message'] as const) {
    const value = obj[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
    if (value && typeof value === 'object') {
      const inner = detailFromPayload(value)
      if (inner) return inner
    }
  }
  return ''
}

/**
 * What the server said about a failed response, or `''` when it said nothing usable.
 *
 * `ApiRepository` used to throw ``HTTP ${status}: ${statusText}`` without ever reading
 * the body, so every explanation the backend computed was discarded one layer above the
 * UI (#17528). The knowledge upload endpoint is where that cost most: it distinguishes
 * "scanned PDF, needs OCR" from "empty file" (#13884), names the 10MB limit and lists the
 * accepted extensions — and a user saw "HTTP 400: Bad Request" for all three.
 *
 * Reads the body as text exactly once, then parses. Only JSON contributes a detail: a
 * non-JSON body is a proxy page (#12311), an upstream's opaque text or a stack trace,
 * never a sentence the backend composed, and any of those can carry internal detail that
 * must not reach a toast.
 *
 * Returns `''` rather than throwing on every failure path: this runs while an error is
 * already being constructed, and a throw here would replace a diagnosable failure with an
 * undiagnosable one.
 */
export async function extractResponseErrorDetail(response: Response): Promise<string> {
  let body: string
  try {
    body = await response.text()
  } catch {
    return ''
  }
  const trimmed = body.trim()
  if (!trimmed) return ''

  // A body that parses as JSON is answered from its own shape and never falls through:
  // `{"ok":false}` carries no sentence, and returning its source text would put raw JSON
  // in front of a user instead of an explanation.
  let parsed: unknown
  try {
    parsed = JSON.parse(trimmed)
  } catch {
    // Not JSON -- nothing is added, and the caller keeps the bare status line.
    //
    // A non-JSON body is not a sentence the backend composed for this user. It is a
    // proxy's diagnostic page (#12311), an upstream's opaque text, or a stack trace,
    // and any of those can carry an internal hostname or path -- which must not reach
    // a toast. The backend's own errors are JSON, so dropping this branch loses no
    // explanation the API actually wrote.
    return ''
  }
  return detailFromPayload(parsed)
}

/**
 * The message to throw for a failed response: the status line, then the reason.
 *
 * The status line stays FIRST and verbatim: it is the message users and logs see, and the kit
 * client's `HttpError` formats the same `HTTP <status>: <reason>` line. Appending the reason keeps
 * that line intact; no caller decides on its text, they read the typed `status`.
 */
export async function describeFailedResponse(response: Response): Promise<string> {
  const statusLine = `HTTP ${response.status}: ${response.statusText}`
  const detail = await extractResponseErrorDetail(response)
  return detail ? `${statusLine} — ${detail}` : statusLine
}

interface StreamedText {
  content?: string
  message?: string
  metadata?: {
    i18n_key?: string
    i18n_params?: Record<string, unknown>
    i18n_param_keys?: Record<string, string> // params whose values are themselves i18n keys
  }
}

/** The text for the key a streamed event names (#16845); null when it names none, or one this page does not have. */
function namedText(data: StreamedText): string | null {
  const key = data.metadata?.i18n_key
  if (!key) return null
  const params: Record<string, unknown> = { ...data.metadata?.i18n_params }
  for (const [name, paramKey] of Object.entries(data.metadata?.i18n_param_keys ?? {})) {
    params[name] = i18n.global.t(paramKey)
  }
  const text = i18n.global.t(key, params) as string
  return text === key ? null : text
}

/** A streamed `error` event's chat text: its own translation when it names one, else the server's text. */
export function streamErrorText(data: StreamedText): string {
  return namedText(data) ?? `Error: ${data.content || data.message || 'Unknown error'}`
}

/** A streamed frame with its text translated where it names a key; else the frame as the server sent it (#16805). */
export function translatedFrame<T extends StreamedText>(data: T): T {
  const text = namedText(data)
  return text === null ? data : { ...data, content: text }
}
