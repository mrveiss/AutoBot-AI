// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { http, HttpResponse } from 'msw'
// Issue #156 Fix: Corrected Python-style import to TypeScript syntax
import {  ServiceURLs } from '@/constants/network'
import { canvasHandlers } from './canvas-handlers'
import {
  createMockApiResponse,
  createMockChatMessage,
  createMockWorkflow,
  createMockSettings,
} from '../utils/test-utils'

// Base URL for API endpoints
const API_BASE = process.env.VITE_API_BASE_URL || ServiceURLs.BACKEND_LOCAL

export const handlers = [
  // Canvas API endpoints (MVA-360)
  ...canvasHandlers,
  // Chat API endpoints
  http.post(`${API_BASE}/api/chat`, async ({ request }) => {
    const body = await request.json() as { message?: string; chatId?: string }
    const mockMessage = createMockChatMessage({
      content: `Echo: ${body.message}`,
      sender: 'assistant',
    })

    return HttpResponse.json(
      createMockApiResponse({
        message: mockMessage,
        chatId: body.chatId || 'test-chat-id',
      })
    )
  }),

  // Workflow API endpoints
  http.get(`${API_BASE}/api/workflow-automation/active_workflows`, () => {
    const mockWorkflows = [
      createMockWorkflow({ name: 'Test Workflow 1', status: 'running' }),
      createMockWorkflow({ name: 'Test Workflow 2', status: 'completed' }),
    ]

    return HttpResponse.json(
      createMockApiResponse({ workflows: mockWorkflows })
    )
  }),

  http.get(`${API_BASE}/api/workflow-automation/workflow_status/:id`, ({ params }) => {
    const mockWorkflow = createMockWorkflow({
      id: params.id,
      steps: [
        { id: 1, name: 'Step 1', status: 'completed' },
        { id: 2, name: 'Step 2', status: 'running' },
      ],
    })

    return HttpResponse.json(
      createMockApiResponse({ workflow: mockWorkflow })
    )
  }),

  http.get(`${API_BASE}/api/workflow-automation/workflow_progress/:id`, ({ params }) => {
    return HttpResponse.json(
      createMockApiResponse({
        workflowId: params.id,
        status: 'running',
        currentStep: 2,
        totalSteps: 5,
      })
    )
  }),

  http.post(`${API_BASE}/api/workflow-automation/control_workflow`, async ({ request }) => {
    const body = (await request.json()) as { workflow_id?: string }
    return HttpResponse.json(
      createMockApiResponse({
        workflowId: body.workflow_id,
        approved: true,
      })
    )
  }),

  // Settings API endpoints
  http.get(`${API_BASE}/api/settings`, () => {
    return HttpResponse.json(
      createMockApiResponse({ settings: createMockSettings() })
    )
  }),

  http.post(`${API_BASE}/api/settings`, async ({ request }) => {
    const settings = await request.json()
    return HttpResponse.json(
      createMockApiResponse({ settings, saved: true })
    )
  }),

  // System API endpoints
  http.get(`${API_BASE}/api/system/health`, () => {
    return HttpResponse.json(
      createMockApiResponse({
        status: 'healthy',
        version: '1.0.0',
        uptime: 3600,
        timestamp: Date.now(),
      })
    )
  }),

  http.get(`${API_BASE}/api/system/info`, () => {
    return HttpResponse.json(
      createMockApiResponse({
        version: '1.0.0',
        environment: 'test',
        features: ['chat', 'workflow', 'terminal'],
      })
    )
  }),

  // Terminal API endpoints
  http.post(`${API_BASE}/api/terminal/execute`, async ({ request }) => {
    const body = await request.json() as { command?: string }
    return HttpResponse.json(
      createMockApiResponse({
        command: body.command,
        output: `Executed: ${body.command}`,
        exitCode: 0,
      })
    )
  }),

  // Knowledge Base API endpoints
  http.post(`${API_BASE}/api/knowledge_base/search`, async ({ request }) => {
    const body = await request.json() as { query?: string }
    return HttpResponse.json(
      createMockApiResponse({
        query: body.query,
        results: [
          {
            id: '1',
            content: `Search result for: ${body.query}`,
            score: 0.95,
            metadata: { source: 'test-doc' },
          },
        ],
      })
    )
  }),

  // File system API endpoints
  http.get(`${API_BASE}/api/files`, () => {
    return HttpResponse.json(
      createMockApiResponse({
        files: [
          { name: 'test.txt', type: 'file', size: 1024 },
          { name: 'folder', type: 'directory', size: null },
        ],
      })
    )
  }),

  // Error handlers
  http.get(`${API_BASE}/api/error/500`, () => {
    return new HttpResponse(null, { status: 500 })
  }),

  http.get(`${API_BASE}/api/error/404`, () => {
    return new HttpResponse(null, { status: 404 })
  }),

  http.get(`${API_BASE}/api/error/timeout`, () => {
    return new Promise(() => {
      // Never resolves to simulate timeout
    })
  }),
]
