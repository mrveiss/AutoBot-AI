// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * useRealtimeVoice.ts - WebRTC Realtime voice mode (#7345)
 * RTCPeerConnection to OpenAI Realtime via backend SDP proxy.
 * Tool calls round-trip through POST /api/voice/realtime/tools/call.
 */

import { ref } from 'vue'
import { useToast } from '@autobot/ui'
import i18n from '@/i18n'
import appConfig from '@/config/AppConfig.js'
import apiClient from '@/utils/ApiClient'
import { createLogger } from '@/utils/debugUtils'
import { canOpenMic, openMicStream } from '@/composables/micCapture'
import { playRemoteStream, releaseRemoteAudio } from '@/composables/realtimeRemoteAudio'
import {
  refreshRealtimeProvider,
  realtimeProviderLookup,
  shownRealtimeProvider,
} from '@/composables/useRealtimeProvider'
import { realtimePriceNotice } from '@/composables/realtimePriceNotice'

const logger = createLogger('useRealtimeVoice')

// ─── Types ───────────────────────────────────────────────

export interface RealtimeTool {
  name: string
  description: string
  parameters: Record<string, unknown>
}

export type RealtimeConnectionState =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'failed'

// The usage the provider reports on `response.done`, text, audio and cached counts apart (#16326)
interface OaiUsage {
  input_tokens?: number
  output_tokens?: number
  input_token_details?: {
    audio_tokens?: number
    cached_tokens?: number
    cached_tokens_details?: { audio_tokens?: number }
  }
  output_token_details?: { audio_tokens?: number }
}

interface OaiToolCall {
  call_id: string
  name: string
  arguments: string
  response_id?: string
}

// ─── Module-level state (singleton) ─────────────────────

const connectionState = ref<RealtimeConnectionState>('disconnected')
const errorMessage = ref('')
// Issue #7421: surface disconnect reason from cap-breach events
const disconnectReason = ref<string | null>(null)

let _peerConnection: RTCPeerConnection | null = null
let _dataChannel: RTCDataChannel | null = null
let _localStream: MediaStream | null = null
// Issue #7421: session_id from backend header — used to finalise telemetry on disconnect
let _sessionId: string | null = null
// Bumped by every connect() and teardown: an attempt that no longer matches is stale (#23697)
let _attempt = 0
// The session of a call that closed on its own, until the next call or teardown (#24418)
let _closedSessionId: string | null = null
// Per response with tool calls: how many still owe their output, and its final status once known
const _toolTurns = new Map<string, { open: number; status?: string }>()
// In-flight tool calls keyed by call_id — aborted on disconnect
const _pendingToolCalls = new Map<string, AbortController>()

// ─── Helpers ─────────────────────────────────────────────

// Issue #7421: notify backend to finalise telemetry
function _endSession(sessionId: string, reason: string): void {
  void apiClient.callRaw('post', '/api/voice/realtime/session/{session_id}/end', {
    path: { session_id: sessionId },
    body: { reason },
  }).catch((e) => logger.debug('telemetry end call failed:', e))
}

function _cleanup(reason = 'normal'): void {
  _attempt++
  _closedSessionId = null
  releaseRemoteAudio()
  _pendingToolCalls.forEach((ctrl) => ctrl.abort())
  _pendingToolCalls.clear()
  _toolTurns.clear()

  if (_sessionId) {
    const sid = _sessionId
    _sessionId = null
    _endSession(sid, reason)
  }

  if (_dataChannel) {
    _dataChannel.close()
    _dataChannel = null
  }
  if (_peerConnection) {
    _peerConnection.close()
    _peerConnection = null
  }
  if (_localStream) {
    _localStream.getTracks().forEach((t) => t.stop())
    _localStream = null
  }
}

// The call closed and nobody here ended it. It is shown as lost at once, and the server is asked how it
// ended: only its word makes this a reached limit (#24418).
function _callClosed(): void {
  const sid = _sessionId
  errorMessage.value = _connectionFailedText()
  connectionState.value = 'failed'
  _cleanup('error')
  _closedSessionId = sid
  if (sid) void _showHowItEnded(sid, _attempt)
}

// Nothing waits for this. `attempt` is the teardown it belongs to: after another call, the answer is dropped.
async function _showHowItEnded(sid: string, attempt: number): Promise<void> {
  try {
    const res = await apiClient.callRaw('get', '/api/voice/realtime/session/{session_id}/end_reason', {
      path: { session_id: sid },
    })
    if (!res.ok) return
    const data = await res.json() as { reason?: string | null }
    if (attempt !== _attempt || data.reason !== 'duration_cap') return
    disconnectReason.value = i18n.global.t('chat.voice.session.sessionLimit')
    errorMessage.value = ''
    connectionState.value = 'disconnected'
  } catch (e) {
    logger.debug('end reason request failed:', e)
  }
}

function _sendDataChannelEvent(event: Record<string, unknown>): void {
  if (_dataChannel?.readyState !== 'open') {
    logger.warn('Data channel not open — dropping event:', event.type)
    return
  }
  _dataChannel.send(JSON.stringify(event))
}

// `[]` means no tools are configured; `null` means the request failed (#17734).
async function _fetchTools(): Promise<RealtimeTool[] | null> {
  try {
    const res = await apiClient.callRaw('get', '/api/voice/realtime/tools')
    if (!res.ok) {
      logger.warn('Failed to fetch realtime tools: %s', res.status)
      return null
    }
    const data = await res.json() as { tools?: RealtimeTool[] }
    return data.tools ?? null
  } catch (e) {
    logger.warn('Tool fetch error:', e)
    return null
  }
}

// One notice per call that its tools cannot be used (#17734).
let _toolsNoticeFor = 0
function _warnToolsUnavailable(): void {
  if (_toolsNoticeFor === _attempt) return
  _toolsNoticeFor = _attempt
  useToast().showToast(i18n.global.t('llc.orgChart.canvasToolsUnavailable'), 'warning')
}

// The server puts the tools into the session at the handshake (#23707); the browser only says when the
// list cannot be had. The call carries on without tools.
async function _checkTools(): Promise<void> {
  const channel = _dataChannel
  const tools = await _fetchTools()
  if (channel !== _dataChannel) return // that call is over; the result is not the new one's
  if (!tools) _warnToolsUnavailable()
}

function _sendToolOutput(callId: string, output: unknown): void {
  _sendDataChannelEvent({
    type: 'conversation.item.create',
    item: { type: 'function_call_output', call_id: callId, output: JSON.stringify(output) },
  })
}

// A response's tool calls are answered by one `response.create`: after its `response.done`,
// after all their outputs, and never when it was cancelled. A cancelled response delivers
// its arguments too (cut short, empty or whole), and only `response.done` says so.
function _openToolCall(responseId?: string): void {
  if (!responseId) return
  const turn = _toolTurns.get(responseId) ?? { open: 0 }
  turn.open++
  _toolTurns.set(responseId, turn)
}

function _continueIfSettled(responseId: string): void {
  const turn = _toolTurns.get(responseId)
  if (!turn || turn.open > 0 || turn.status === undefined) return
  _toolTurns.delete(responseId)
  if (turn.status !== 'cancelled') _sendDataChannelEvent({ type: 'response.create' })
}

function _answerToolCall(call: OaiToolCall, output: unknown): void {
  _sendToolOutput(call.call_id, output)
  if (!call.response_id) {
    _sendDataChannelEvent({ type: 'response.create' })
    return
  }
  const turn = _toolTurns.get(call.response_id)
  if (turn) turn.open--
  _continueIfSettled(call.response_id)
}

function _finishToolTurn(response?: { id?: string; status?: string }): void {
  const turn = response?.id ? _toolTurns.get(response.id) : undefined
  if (!response?.id || !turn) return
  turn.status = response.status ?? 'completed'
  _continueIfSettled(response.id)
}

async function _dispatchToolCall(call: OaiToolCall): Promise<void> {
  _openToolCall(call.response_id)
  let args: Record<string, unknown>
  try {
    // The model sends a JSON string; the route takes an object.
    args = JSON.parse(call.arguments || '{}') as Record<string, unknown>
  } catch {
    logger.warn('Tool call %s has unreadable arguments', call.call_id)
    _answerToolCall(call, { error: 'The tool arguments were not valid JSON' })
    return
  }
  const ctrl = new AbortController()
  _pendingToolCalls.set(call.call_id, ctrl)

  try {
    const res = await apiClient.callRaw('post', '/api/voice/realtime/tools/call', {
      body: {
        call_id: call.call_id,
        name: call.name,
        arguments: args,
        // Attributes the call to this session in the audit record and telemetry (#17736).
        session_id: _sessionId,
      },
      signal: ctrl.signal,
      timeout: appConfig.getTimeout('long'), // a tool may outlast the client's default
    })

    if (!res.ok) {
      logger.warn('Tool call %s failed: %s', call.call_id, res.status)
      _answerToolCall(call, { error: `Backend returned ${res.status}` })
      return
    }

    const result = await res.json() as unknown
    if (ctrl.signal.aborted) return // the client's signal covers the headers only, not this read
    _answerToolCall(call, result)
    logger.debug('Tool call %s dispatched and result sent', call.call_id)
  } catch (e) {
    if (ctrl.signal.aborted) {
      logger.debug('Tool call %s ended with its call:', call.call_id, e)
      return
    }
    logger.error('Tool call dispatch error:', e)
    _answerToolCall(call, { error: 'The tool call could not be made' })
  } finally {
    _pendingToolCalls.delete(call.call_id)
  }
}

// The counts as the server takes them. A split the provider did not send goes as null, never as zero.
function _usageBody(usage: OaiUsage) {
  const cached = usage.input_token_details?.cached_tokens ?? 0
  return {
    input_tokens: usage.input_tokens as number, // not sent: left out of the JSON, so the cost stays unknown
    output_tokens: usage.output_tokens as number,
    cached_input_tokens: cached,
    audio_input_tokens: usage.input_token_details?.audio_tokens ?? null,
    audio_output_tokens: usage.output_token_details?.audio_tokens ?? null,
    cached_audio_tokens: cached === 0 ? 0 : usage.input_token_details?.cached_tokens_details?.audio_tokens ?? null,
    audio_in_s: 0,
    audio_out_s: 0,
  }
}

// ─── oai-events handler ──────────────────────────────────

function _handleDataChannelMessage(raw: string): void {
  let event: { type?: string; [k: string]: unknown }
  try {
    event = JSON.parse(raw) as typeof event
  } catch {
    logger.warn('Non-JSON data channel message — ignoring')
    return
  }

  switch (event.type) {
    case 'session.created':
      logger.debug('Realtime session created')
      break
    case 'response.function_call_arguments.done': {
      const call = event as unknown as {
        type: string; call_id: string; name: string; arguments: string; response_id?: string
      }
      void _dispatchToolCall({
        call_id: call.call_id,
        name: call.name,
        arguments: call.arguments,
        response_id: call.response_id,
      })
      break
    }
    // Issue #7421: forward response.done usage to backend telemetry
    case 'response.done': {
      const response = (event as { response?: { id?: string; status?: string; usage?: OaiUsage } }).response
      _finishToolTurn(response)
      if (_sessionId) {
        // A reply that states no usage is still reported, with how it ended: the server decides what that means
        const usage = response?.usage ?? {}
        const sid = _sessionId
        void apiClient.callRaw('post', '/api/voice/realtime/session/{session_id}/response_done', {
          path: { session_id: sid },
          body: { ..._usageBody(usage), status: response?.status ?? null },
        }).then(async (res) => {
          if (res.ok) {
            const data = await res.json() as { status?: string; reason?: string; message?: string }
            // A late answer about an earlier call must not end the current one. The call this answers may
            // already have closed, as the server hangs up before it answers (#24418).
            if (data.status === 'cap_breach' && (sid === _sessionId || sid === _closedSessionId)) {
              // Backend has ended the session — surface reason to user
              disconnectReason.value = data.reason === 'cost_unknown'
                ? i18n.global.t('chat.voice.session.costUnknown')
                : i18n.global.t('chat.voice.session.sessionLimit')
              _cleanup(data.reason ?? 'cap_breach')
              connectionState.value = 'disconnected'
            }
          }
        }).catch((e) => logger.debug('response_done telemetry failed:', e))
      }
      break
    }
    case 'error':
      logger.error('oai-events error:', event)
      errorMessage.value = i18n.global.t('chat.voice.session.serverError')
      break
    default:
      logger.debug('oai-event:', event.type)
  }
}

// The existing voice error text for a handshake that was refused or lost (#23697).
// #9025: realtime sends audio to a cloud provider, so no other mode is started in its place; the user chooses
function _connectionFailedText(): string {
  return i18n.global.t('chat.voice.realtimeUnavailable')
}

// Why the mic could not be opened, in the voice UI's existing words.
function _micFailedText(): string {
  const mode = i18n.global.t('chat.voice.realtimeWebrtc')
  if (canOpenMic()) return i18n.global.t('chat.voice.micRequired', { mode })
  return i18n.global.t('chat.voice.micUnavailable', { mode, origin: window.location.origin })
}

/** A handshake not made, or refused, with the text the user is to read. */
class HandshakeNotice extends Error {}

// #23708: audio goes only to a provider the user was shown. The list is loaded again, the one chosen now is
// named, and the next click is the knowing choice.
async function _refuseNaming(key: string): Promise<never> {
  await refreshRealtimeProvider()
  const { shown, unusable, failed } = realtimeProviderLookup()
  if (shown) throw new HandshakeNotice(i18n.global.t(key, { name: shown }))
  // why none is named: no list, a chosen one that cannot be used, or nothing chosen
  if (failed) throw new HandshakeNotice(i18n.global.t('chat.voice.realtimeListUnavailable'))
  if (unusable) throw new HandshakeNotice(i18n.global.t('chat.voice.realtimeUnavailableFor', { name: unusable }))
  throw new HandshakeNotice(i18n.global.t('chat.voice.realtimeNotShown'))
}

// #16326: the server opens no call for a model whose price it does not know
function _refusePrice(): never {
  realtimePriceNotice.value = i18n.global.t('chat.voice.realtimePriceUnknown')
  throw new HandshakeNotice(realtimePriceNotice.value)
}

// A 503 with this code: the price list itself could not be read, so trying again may work
async function _refuseWithoutPriceList(res: Response): Promise<void> {
  const body = (await res.json().catch(() => null)) as { detail?: { code?: string } } | null
  if (body?.detail?.code !== 'price_list_unavailable') return
  throw new HandshakeNotice(i18n.global.t('chat.voice.realtimePriceListUnavailable'))
}

// Offer and answer through the backend proxy: form fields out, the provider's SDP text back.
// `stale` is asked after every await; a stale attempt neither posts nor touches the current call.
async function _negotiate(peer: RTCPeerConnection, shown: string, stale: () => boolean): Promise<void> {
  if (!shown) await _refuseNaming('chat.voice.realtimeProviderNamed') // nothing is sent
  const offer = await peer.createOffer()
  if (stale()) return
  await peer.setLocalDescription(offer)
  if (stale()) return

  const form = new FormData()
  form.append('sdp', offer.sdp ?? '')
  form.append('provider', shown) // the one on screen when the call was started; the server refuses another
  const res = await apiClient.callRaw('post', '/api/voice/realtime/session', {
    body: form,
    timeout: appConfig.getTimeout('long'), // the default is no longer than the backend's own wait for the provider
  })
  const sessionId = res.headers.get('X-Realtime-Session-Id')
  if (stale()) {
    if (sessionId) _endSession(sessionId, 'normal') // the server opened it for a call that is gone
    return
  }
  if (!res.ok) {
    if (res.status === 424) _refusePrice()
    if (res.status === 503) await _refuseWithoutPriceList(res)
    if (res.status === 409) await _refuseNaming('chat.voice.realtimeProviderChanged')
    throw new Error(`SDP proxy returned ${res.status}`)
  }

  // Issue #7421: capture session_id for telemetry
  _sessionId = sessionId
  if (res.headers.get('X-Realtime-Tools') === 'unavailable') _warnToolsUnavailable()
  const sdp = await res.text()
  if (stale()) return
  await peer.setRemoteDescription(new RTCSessionDescription({ type: 'answer', sdp }))
  logger.debug('WebRTC Realtime connection established session_id=%s', sessionId)
}

// ─── Main composable ─────────────────────────────────────

export function useRealtimeVoice() {
  /**
   * Connect to OpenAI Realtime via backend SDP proxy.
   * 1. getUserMedia
   * 2. create RTCPeerConnection + oai-events data channel
   * 3. createOffer → POST /api/voice/realtime/session (form) → setRemoteDescription (SDP text)
   * The server configures the session, tools included; nothing here sends `session.update` (#23707).
   */
  async function connect(): Promise<void> {
    if (_peerConnection) {
      logger.warn('Already connected — ignoring connect() call')
      return
    }

    connectionState.value = 'connecting'
    errorMessage.value = ''
    disconnectReason.value = null
    const attempt = ++_attempt
    _closedSessionId = null // a late answer about the call before must not end this one (#24418)
    const shown = shownRealtimeProvider() // before anything is awaited (#23708)
    const stale = (): boolean => attempt !== _attempt

    try {
      // Step 1: mic
      if (!canOpenMic()) {
        throw new Error('Microphone unavailable: HTTPS with a trusted cert is required.')
      }
      const stream = await openMicStream()
      if (stale()) {
        stream.getTracks().forEach((t) => t.stop())
        return
      }
      _localStream = stream

      // Step 2: peer + data channel
      _peerConnection = new RTCPeerConnection()
      const peer = _peerConnection
      peer.ontrack = (ev) => {
        if (!stale()) playRemoteStream(ev.streams[0] ?? new MediaStream([ev.track]))
      }

      _localStream.getTracks().forEach((track) => {
        _peerConnection!.addTrack(track, _localStream!)
      })

      _dataChannel = _peerConnection.createDataChannel('oai-events')
      _dataChannel.onopen = () => {
        logger.debug('oai-events data channel open')
        void _checkTools()
      }
      _dataChannel.onmessage = (ev) => _handleDataChannelMessage(ev.data as string)
      _dataChannel.onclose = () => {
        logger.debug('oai-events data channel closed')
        if (!stale()) _callClosed()
      }

      _peerConnection.onconnectionstatechange = () => {
        if (stale()) return
        const s = _peerConnection?.connectionState
        logger.debug('PeerConnection state:', s)
        if (s === 'connected') {
          connectionState.value = 'connected'
        } else if (s === 'failed' || s === 'closed') {
          _callClosed()
        }
      }

      // Step 3: SDP exchange
      await _negotiate(peer, shown, stale)
    } catch (e) {
      if (stale()) return // torn down or replaced while connecting; nothing to report
      const err = e instanceof Error ? e : new Error(String(e))
      logger.error('Realtime connect failed:', err)
      const failed = _localStream ? _connectionFailedText() : _micFailedText()
      errorMessage.value = e instanceof HandshakeNotice ? e.message : failed
      connectionState.value = 'failed'
      _cleanup('error')
    }
  }

  /** The microphone button: one new call when none is open or opening. `opening` runs before anything else. */
  function connectIfClosed(opening: () => void): void {
    if (connectionState.value === 'connecting' || connectionState.value === 'connected') return
    opening()
    void connect()
  }

  function disconnect(reason = 'normal'): void {
    _cleanup(reason)
    connectionState.value = 'disconnected'
    errorMessage.value = ''
    logger.debug('Realtime voice disconnected reason=%s', reason)
  }

  return {
    connectionState,
    errorMessage,
    // Issue #7421: expose disconnect reason (cap breach message) to UI
    disconnectReason,
    connect,
    connectIfClosed,
    disconnect,
  }
}
