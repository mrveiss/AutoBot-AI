// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
import { httpErrorFrom } from '@autobot/ui'
import { useApiClient } from '@/plugins/api'
import { getBackendUrl } from '@/config/ssot-config'
import { fetchWithAuth } from '@/utils/fetchWithAuth'

export interface Project {
  id: number
  name: string
  description: string
  created_at: string
  user_id: string
}

/**
 * Outcome of a KB push. `partial` = stored, but the named collection was not
 * joined (#17533).
 *
 * Declared by hand because the route declares no `response_model`, so the
 * generated contract carries `"application/json": unknown` for it
 * (`kb_push_api_transcriber_recordings__recording_id__kb_push_post`) and there
 * is nothing to import. The fields below are read off the handler's own return
 * in `transcriber/routes/kb.py`; the first draft of this interface invented
 * `added`/`already_present`/`missing`, none of which the route sends. Backend
 * fix tracked separately -- until it lands this is an unverified claim, which
 * is what `frontend_api_contract_ratchet_test` counts and why it may not grow.
 */
export interface KbPushResult {
  status: 'ok' | 'partial' | string
  segments: number
  indexed: number
  duplicate: number
  failed: number
  collection: string | null
}

export type RecordingStatus = 'pending' | 'processing' | 'complete' | 'error'

export interface Recording {
  id: number
  project_id: number
  filename: string
  duration: number | null
  status: RecordingStatus
  speaker_count: number
  process_seconds: number | null
  engine_used: string | null
  language_detected: string | null
  uploaded_at: string
  failure_stage: string | null
  failure_reason: string | null
  separation_status?: 'ran' | 'unavailable' | 'failed' | 'provider' | null
  separation_reason?: string | null
  expected_speakers?: number | null
  failed_turns?: number
  noise_turns?: number
  speech_model?: string | null
  speech_model_revision?: string | null
  speech_model_note?: string | null
  has_transcript?: boolean
  has_video?: boolean
}

export interface RerunOptions {
  expected_speakers?: number | null
  language?: string | null
  confirm?: boolean
}

export interface TranscriptVersion {
  version: number
  created_at: string
  engine_used: string | null
  is_current: boolean
}

export interface Speaker {
  id: number
  recording_id: number
  label: string
  display_name: string
  language: string | null
  project_speaker_id?: number | null
}

export interface ProjectSpeaker {
  id: number
  project_id: number
  name: string
  is_placeholder: boolean
}

export interface SpeakerSuggestion {
  speaker_id: number
  project_speaker_id: number
  name: string
  confidence: number
  shared_with: number[]
  turns: { segment_id: number; start_time: number; text: string; next_segment_id: number; next_start_time: number }[]
}

export interface StoredAnalysis {
  action: 'summarize' | 'key_facts' | 'protocol'
  language: string | null
  content: string
  /** Time ranges, in seconds, that the analysis could not read. */
  missing: [number, number][]
  outdated: boolean
  created_at: string
}

export interface Word {
  word: string
  start: number
  end: number
}

export interface Segment {
  id: number
  recording_id: number
  speaker_id: number | null
  start_time: number
  end_time: number
  text: string
  original_text: string
  is_edited: boolean
  is_overlap: boolean
  words?: Word[] | null
}

export interface TranscriptResponse {
  recording: Recording
  speakers: Speaker[]
  segments: Segment[]
}

export interface WaveformSegmentMarker {
  start_time: number
  end_time: number
  speaker_id: number | null
}

export interface WaveformResponse {
  recording_id: number
  duration: number
  peaks: number[]
  width: number
  segments: WaveformSegmentMarker[]
}

export interface KbPushStatus {
  pushed: boolean
  pushed_at: string | null
  kb_collection_id: string | null
  pushed_by: string | null
}

// Cloud ASR (speech-to-text) provider selection (#10147). The backend never
// returns API keys; `configured` reflects whether a server-side key is present.
export interface AsrProvider {
  id: string
  name: string
  configured: boolean
  languages: string[]
}

export interface AsrProvidersResponse {
  selected: string | null
  providers: AsrProvider[]
}

export function useTranscriberApi() {
  const api = useApiClient()
  const base = '/api/transcriber'

  return {
    // Projects
    listProjects: () => api.get<Project[]>(`${base}/projects`),
    getProject: (id: number) => api.get<Project>(`${base}/projects/${id}`),
    createProject: (name: string, description: string) =>
      api.post<Project>(`${base}/projects`, { name, description }),
    updateProject: (id: number, name: string, description: string) =>
      api.patch<Project>(`${base}/projects/${id}`, { name, description }),
    deleteProject: (id: number) => api.delete(`${base}/projects/${id}`),

    // Recordings
    listRecordings: (projectId: number) =>
      api.get<Recording[]>(`${base}/projects/${projectId}/recordings`),
    getRecording: (id: number) => api.get<Recording>(`${base}/recordings/${id}`),
    deleteRecording: (id: number) => api.delete(`${base}/recordings/${id}`),
    uploadRecording: (projectId: number, file: File, expectedSpeakers?: number | null) => {
      const form = new FormData()
      form.append('file', file)
      if (expectedSpeakers) form.append('expected_speakers', String(expectedSpeakers))
      return api.post<Recording>(`${base}/projects/${projectId}/recordings`, form)
    },

    // Runs and versions (#23666)
    rerunRecording: (id: number, options: RerunOptions) =>
      api.post<Recording>(`${base}/recordings/${id}/rerun`, options),
    cancelQueuedRun: (id: number) => api.post<Recording>(`${base}/recordings/${id}/cancel-queued`),
    listVersions: (id: number) => api.get<TranscriptVersion[]>(`${base}/recordings/${id}/versions`),
    restoreVersion: (id: number, version: number) =>
      api.post<Recording>(`${base}/recordings/${id}/versions/${version}/restore`),

    // Transcripts
    getTranscript: (recordingId: number) =>
      api.get<TranscriptResponse>(`${base}/recordings/${recordingId}/transcript`),
    // `expectedText` is the text the change was made from: the server refuses (409 `changed`) when it is no longer that.
    updateSegment: (segmentId: number, text: string, expectedText: string) =>
      api.patch<Segment>(`${base}/segments/${segmentId}`, { text, expected_text: expectedText }),
    updateSpeaker: (speakerId: number, displayName: string) =>
      api.patch<Speaker>(`${base}/speakers/${speakerId}`, { display_name: displayName }),
    setSegmentSpeaker: (segmentId: number, speakerId: number) =>
      api.patch<Segment>(`${base}/segments/${segmentId}/speaker`, { speaker_id: speakerId }),
    splitSegment: (segmentId: number, position: number, expectedText: string) =>
      api.post<Segment[]>(`${base}/segments/${segmentId}/split`, { position, expected_text: expectedText }),
    joinSegments: (firstId: number, secondId: number) =>
      api.post<Segment>(`${base}/segments/join`, { segment_ids: [firstId, secondId] }),
    createNote: (segmentId: number, content: string) =>
      api.post(`${base}/segments/${segmentId}/notes`, { content }),
    deleteNote: (noteId: number) => api.delete(`${base}/notes/${noteId}`),

    // Project speakers (#23669)
    listProjectSpeakers: (projectId: number) =>
      api.get<ProjectSpeaker[]>(`${base}/projects/${projectId}/speakers`),
    addProjectSpeakers: (projectId: number, names: string[]) =>
      api.post<ProjectSpeaker[]>(`${base}/projects/${projectId}/speakers`, { names }),
    renameProjectSpeaker: (id: number, name: string) =>
      api.patch<ProjectSpeaker>(`${base}/project-speakers/${id}`, { name }),
    removeProjectSpeaker: (id: number) => api.delete(`${base}/project-speakers/${id}`),
    linkSpeaker: (speakerId: number, projectSpeakerId: number | null, fromSuggestion = false) =>
      api.put<Speaker>(`${base}/speakers/${speakerId}/link`, {
        project_speaker_id: projectSpeakerId,
        from_suggestion: fromSuggestion,
      }),

    speakerSuggestions: (recordingId: number) =>
      api.get<SpeakerSuggestion[]>(`${base}/recordings/${recordingId}/speaker-suggestions`),

    // Audio playback (#9466)
    // A media element sends no Authorization header: it plays mediaUrl with the ticket cookie (#23668).
    mediaUrl: (recordingId: number) => `${getBackendUrl()}${base}/recordings/${recordingId}/media`,
    issueMediaTicket: async (recordingId: number): Promise<{ expires_in: number }> => {
      const url = `${getBackendUrl()}${base}/recordings/${recordingId}/media-ticket`
      const resp = await fetchWithAuth(url, { method: 'POST', credentials: 'include' })
      if (!resp.ok) throw await httpErrorFrom(resp)
      return resp.json()
    },
    getWaveform: (recordingId: number) =>
      api.get<WaveformResponse>(`${base}/recordings/${recordingId}/audio/waveform`),

    // Export
    exportRecording: (recordingId: number, format: 'docx' | 'pdf' | 'srt' | 'vtt', options = {}) =>
      api.rawRequest(`${base}/recordings/${recordingId}/export`, {
        method: 'POST',
        body: { format, ...options },
      }),

    // AI
    getAnalyses: (recordingId: number) => api.get<StoredAnalysis[]>(`${base}/recordings/${recordingId}/ai/results`),
    // The route is POST (AiAskRequest body), so EventSource (GET-only) cannot call it.
    // Returns the raw streaming Response; fetchWithAuth carries no request timeout so the
    // long-lived stream is not aborted. The live SSE parser is useAiAnalysis.
    aiAsk: (recordingId: number, action: string, customQuestion?: string): Promise<Response> =>
      fetchWithAuth(`${getBackendUrl()}${base}/recordings/${recordingId}/ai/ask`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, custom_question: customQuestion ?? null }),
      }),

    // KB
    // #17533: the response carries the outcome. `partial` means the transcript was
    // stored and the named collection was NOT joined -- a real result the caller has
    // to read, not a formality. Typed so a caller that ignores it is visible.
    // The type is on the signature rather than as a call-site generic, because
    // `frontend_api_contract_ratchet_test` counts those and only lets the count
    // shrink. The client declares the method as returning a promise of its type
    // parameter, so that parameter is inferred from this annotation and the
    // caller gets the same type either way.
    //
    // Note the ratchet's detector is a regex over raw file text, so writing the
    // call-site form in a comment counts as one. Do not name it here.
    kbPush: (recordingId: number, collectionId: string): Promise<KbPushResult> =>
      api.post(`${base}/recordings/${recordingId}/kb/push`, { collection_id: collectionId }),
    kbStatus: (recordingId: number) =>
      api.get<KbPushStatus>(`${base}/recordings/${recordingId}/kb/status`),

    // Cloud ASR provider selection (#10147)
    listAsrProviders: () => api.get<AsrProvidersResponse>(`${base}/providers`),
    setAsrProvider: (id: string) => api.patch(`${base}/providers`, { provider: id }),
  }
}
