// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * A limit on how long a server may stay silent during one request (#23996).
 *
 * A limit that ends with the headers leaves the body unbounded: a server that sends headers and then stalls keeps
 * the caller waiting. A limit on the whole time would cut off a large download that is slow but steady. So the limit
 * starts again with every part of the body that arrives, and ends with the body.
 *
 * The kit's ApiClientBase has its own deadline for a whole exchange (#23071); this is for the code that calls
 * `fetch` itself.
 */
export interface SilenceLimit {
  /** Give it to `fetch`: it aborts when nothing has arrived for the limit. */
  signal: AbortSignal
  /** The same reply, with a body that starts the limit again with every part. Read this one, and at once. */
  follow: (response: Response) => Response
  /** The request is over, or its body is somebody else's to watch. */
  stop: () => void
}

/** *reply* with what only `fetch` can set, taken from *original*: a `Response` made here has none of it. */
function describedAs(original: Response, reply: Response): Response {
  const { url, redirected, type } = original
  const clone = () => describedAs(original, Response.prototype.clone.call(reply))
  return Object.defineProperties(reply, {
    url: { value: url },
    redirected: { value: redirected },
    type: { value: type },
    clone: { value: clone },
  })
}

export function silenceLimit(limitMs: number): SilenceLimit {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout> | undefined
  const stop = () => clearTimeout(timer)
  const start = () => {
    stop()
    timer = setTimeout(() => controller.abort(), limitMs)
  }

  function follow(response: Response): Response {
    if (typeof response.body?.getReader !== 'function') {
      stop() // no body to watch
      return response
    }
    start()
    const reader = response.body.getReader()
    const watched = new ReadableStream<Uint8Array>({
      async pull(out) {
        start() // only while a part is awaited: a caller that takes its time is not a silent server
        try {
          const { done, value } = await reader.read()
          stop()
          if (done) out.close()
          else out.enqueue(value)
        } catch (error) {
          stop()
          out.error(error)
        }
      },
      cancel(reason) {
        stop()
        return reader.cancel(reason)
      },
    }, { highWaterMark: 0 })
    const { status, statusText, headers } = response
    return describedAs(response, new Response(watched, { status, statusText, headers }))
  }

  start()
  return { signal: controller.signal, follow, stop }
}
