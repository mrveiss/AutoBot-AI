// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/** The transcriber's pages, a child of the Knowledge route. */
import type { RouteRecordRaw } from 'vue-router'

export const transcriberRoute: RouteRecordRaw = {
  // TASK 1b (#9044): Transcriber migrated under Knowledge sidebar.
  // Legacy /transcriber/* redirects here (see below). Child route names
  // are preserved so name-based navigation keeps working.
  path: 'transcriber',
  name: 'knowledge-transcriber',
  component: () => import('@/views/transcriber/TranscriberLayout.vue'),
  meta: {
    title: 'Transcriber',
    parent: 'knowledge'
  },
  children: [
    {
      path: '',
      name: 'transcriber-projects',
      component: () => import('@/views/transcriber/ProjectsView.vue'),
      meta: { title: 'Projects', parent: 'knowledge' }
    },
    {
      path: 'projects/:projectId',
      name: 'transcriber-project-detail',
      component: () => import('@/views/transcriber/ProjectDetailView.vue'),
      meta: { title: 'Project', parent: 'knowledge' }
    },
    {
      path: 'projects/:projectId/recordings/:recordingId',
      name: 'transcriber-transcript',
      component: () => import('@/views/transcriber/TranscriptView.vue'),
      meta: { title: 'Transcript', parent: 'knowledge' }
    },
    {
      // #23731: an audio route that queues a recording names it by id alone.
      path: 'recordings/:recordingId',
      name: 'transcriber-recording',
      component: () => import('@/views/transcriber/TranscriptView.vue'),
      meta: { title: 'Transcript', parent: 'knowledge' }
    }
  ]
}
