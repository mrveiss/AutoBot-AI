// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
//
// The one `fetch`-shaped send over XHR, for a request whose sender watches the upload (#24279): `fetch` cannot
// report how much of a body was sent. It answers with a real `Response`, so `ApiClientBase` treats the reply the
// same way as `fetch`'s: 401 policy, HttpError with the server's reason, typed body.

/** How much of a request body has been sent; `total` is absent when the browser cannot tell. */
export interface UploadProgressEvent {
  loaded: number
  total?: number
  lengthComputable?: boolean
}

/** Statuses whose `Response` may not carry a body. */
const BODYLESS_STATUSES: readonly number[] = [204, 205, 304]

function headersOf(xhr: XMLHttpRequest): Headers {
  const headers = new Headers()
  for (const line of xhr.getAllResponseHeaders().split(/[\r\n]+/)) {
    const colon = line.indexOf(':')
    if (colon > 0) headers.append(line.slice(0, colon).trim(), line.slice(colon + 1).trim())
  }
  return headers
}

function responseOf(xhr: XMLHttpRequest): Response {
  const body = BODYLESS_STATUSES.includes(xhr.status) ? null : (xhr.response as Blob | null)
  return new Response(body, { status: xhr.status, statusText: xhr.statusText, headers: headersOf(xhr) })
}

function openRequest(url: string, init: RequestInit, onProgress: (event: UploadProgressEvent) => void): XMLHttpRequest {
  const xhr = new XMLHttpRequest()
  xhr.open(init.method ?? 'POST', url)
  for (const [name, value] of Object.entries((init.headers ?? {}) as Record<string, string>)) {
    xhr.setRequestHeader(name, value)
  }
  xhr.withCredentials = init.credentials === 'include'
  xhr.responseType = 'blob'
  xhr.upload.onprogress = ({ loaded, total, lengthComputable }) => {
    onProgress({ loaded, total: lengthComputable ? total : undefined, lengthComputable })
  }
  return xhr
}

/**
 * Send `init` to `url` and report the upload. It rejects as `fetch` does: a `TypeError` when the network fails,
 * the signal's reason when the signal aborts. It sets no time limit of its own; the signal carries the deadline.
 */
export function xhrFetch(
  url: string,
  init: RequestInit,
  onProgress: (event: UploadProgressEvent) => void
): Promise<Response> {
  const signal = init.signal
  const aborted = (): unknown => signal?.reason ?? new DOMException('The operation was aborted.', 'AbortError')
  if (signal?.aborted) return Promise.reject(aborted())
  return new Promise<Response>((resolve, reject) => {
    const xhr = openRequest(url, init, onProgress)
    const abort = () => xhr.abort()
    const settle = (finish: () => void) => {
      signal?.removeEventListener('abort', abort)
      finish()
    }
    const failed = () => reject(new TypeError('Network request failed'))
    // A status outside 200-599 (0 included) is no HTTP answer and `Response` refuses it: fail, never hang.
    xhr.onload = () => settle(() => {
      try {
        resolve(responseOf(xhr))
      } catch {
        failed()
      }
    })
    xhr.onerror = () => settle(failed)
    xhr.onabort = () => settle(() => reject(aborted()))
    signal?.addEventListener('abort', abort, { once: true })
    xhr.send(init.body as XMLHttpRequestBodyInit)
  })
}
