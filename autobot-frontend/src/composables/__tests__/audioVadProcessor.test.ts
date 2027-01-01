// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// The worklet's PCM output (#22986). The file is read and run here with the three globals of a worklet scope.

import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

const source = readFileSync(resolve(__dirname, '../../../public/audio-vad-processor.js'), 'utf-8')

type Posted = { type: string; buffer?: ArrayBuffer; speaking?: boolean }
interface Processor {
  port: { onmessage: ((event: { data: unknown }) => void) | null; postMessage: (message: Posted) => void }
  process: (inputs: Float32Array[][]) => boolean
}

/** A processor in a context of *rate*, and what it has posted. */
function processor(rate: number) {
  const posted: Posted[] = []
  let made: new (options?: unknown) => Processor = null as never
  class Base {
    port = { onmessage: null, postMessage: (message: Posted) => void posted.push(message) }
  }
  new Function('AudioWorkletProcessor', 'registerProcessor', 'sampleRate', source)(
    Base,
    (_name: string, ctor: new () => Processor) => { made = ctor },
    rate,
  )
  return { node: new made(), posted }
}

/** *count* samples of *value*, in render blocks of 128. */
function feed(node: Processor, count: number, value: number): void {
  for (let done = 0; done < count; done += 128) {
    node.process([[new Float32Array(Math.min(128, count - done)).fill(value)]])
  }
}

const pcm = (posted: Posted[]) => posted.filter((m) => m.type === 'pcm').map((m) => new Int16Array(m.buffer!))
const ask = (node: Processor, on: boolean) =>
  node.port.onmessage!({ data: { type: 'pcm', on, frameSamples: 1600 } })

describe('audio-vad-processor PCM (#22986)', () => {
  it.each([48000, 44100])('gives one second at %i Hz as ten frames of 16 kHz', (rate) => {
    const { node, posted } = processor(rate)
    ask(node, true)

    feed(node, rate, 0.5)

    const frames = pcm(posted)
    expect(frames).toHaveLength(10)
    expect(frames.every((frame) => frame.length === 1600)).toBe(true)
    expect(Math.abs(frames[9][1599] - 16384)).toBeLessThanOrEqual(1)
  })

  it.each([
    [1000, 0.45, 0.55],
    [12000, 0, 0.01], // above half of 16 kHz: it would fold into speech
  ])('passes a %i Hz tone at between %f and %f of full scale', (hertz, least, most) => {
    const { node, posted } = processor(48000)
    ask(node, true)

    for (let done = 0; done < 9600; done += 128) {
      const block = Float32Array.from({ length: 128 }, (_, i) => 0.5 * Math.sin((2 * Math.PI * hertz * (done + i)) / 48000))
      node.process([[block]])
    }

    const peak = Math.max(...pcm(posted)[1].map(Math.abs)) / 32767
    expect(peak).toBeGreaterThanOrEqual(least)
    expect(peak).toBeLessThanOrEqual(most)
  })

  it('clips what is outside the range', () => {
    const { node, posted } = processor(48000)
    ask(node, true)

    feed(node, 4800, -2)

    expect(pcm(posted)[0][1599]).toBe(-32767)
  })

  it('posts no audio unless asked, and stops when told to', () => {
    const { node, posted } = processor(48000)
    feed(node, 48000, 0.5)
    expect(pcm(posted)).toHaveLength(0)
    expect(posted.some((m) => m.type === 'vad' && m.speaking)).toBe(true)

    ask(node, true)
    ask(node, false)
    feed(node, 48000, 0.5)

    expect(pcm(posted)).toHaveLength(0)
  })
})
