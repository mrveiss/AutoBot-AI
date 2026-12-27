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

export function silenceLimit(limitMs: number): SilenceLimit {
  const controller = new AbortController()
  let timer: ReturnType<typeof setTimeout> | undefined
  const stop = () => clearTimeout(timer)
  const start = () => {
    stop()
    timer = setTimeout(() => controller.abort(), limitMs)
  }

  function follow(response: Response): Response {
    start()
    if (typeof response.body?.pipeThrough !== 'function') return response // no body to watch
    const watched = response.body.pipeThrough(new TransformStream<Uint8Array, Uint8Array>({
      transform(part, out) {
        start()
        out.enqueue(part)
      },
      flush: stop,
    }))
    const { status, statusText, headers } = response
    return new Response(watched, { status, statusText, headers })
  }

  start()
  return { signal: controller.signal, follow, stop }
}
