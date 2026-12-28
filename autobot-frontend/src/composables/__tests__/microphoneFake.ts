// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** A page that can open a microphone and record, for the voice tests (#20094). */
import { vi } from 'vitest'

export class FakeRecorder {
  static last: FakeRecorder | null = null
  static isTypeSupported = (type: string): boolean => type === 'audio/webm'
  state: 'inactive' | 'recording' = 'inactive'
  mimeType: string
  ondataavailable: ((event: { data: Blob }) => void) | null = null
  onstop: (() => void) | null = null

  constructor(_stream: unknown, options?: { mimeType?: string }) {
    this.mimeType = options?.mimeType ?? ''
    FakeRecorder.last = this
  }

  start(): void { this.state = 'recording' }

  stop(): void {
    this.state = 'inactive'
    this.ondataavailable?.({ data: new Blob(['sound'], { type: this.mimeType }) })
    this.onstop?.()
  }
}

const defineSecure = (value: boolean) =>
  Object.defineProperty(window, 'isSecureContext', { value, configurable: true })

/** The microphone opens, or is refused with *refusal*. Returns its track. */
export function installMicrophone(refusal?: Error) {
  const track = { stop: vi.fn() }
  const getUserMedia = async () => {
    if (refusal) throw refusal
    return { getTracks: () => [track] }
  }
  FakeRecorder.last = null
  defineSecure(true)
  Object.defineProperty(navigator, 'mediaDevices', { value: { getUserMedia }, configurable: true })
  vi.stubGlobal('MediaRecorder', FakeRecorder)
  return track
}

export function removeMicrophone(): void {
  defineSecure(false)
  Object.defineProperty(navigator, 'mediaDevices', { value: undefined, configurable: true })
  vi.unstubAllGlobals()
}
