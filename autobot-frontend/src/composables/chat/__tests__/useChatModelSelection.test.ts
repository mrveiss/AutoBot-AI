// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Tests for useChatModelSelection (#11585 — per-request/per-conversation
// model & provider override picker).

import { describe, it, expect, vi, beforeEach } from 'vitest'
import { computed, nextTick, ref } from 'vue'
import type { AvailableModel } from '../../useAvailableModels'

const mockModels = ref<AvailableModel[]>([])
const mockLoading = ref(false)
const mockError = ref<string | null>(null)
const mockFetched = ref(true)

vi.mock('../../useAvailableModels', () => ({
  useAvailableModels: () => ({
    models: mockModels,
    availableModelNames: computed(() => mockModels.value.filter((m) => m.available).map((m) => m.name)),
    isLoading: mockLoading,
    error: mockError,
    hasFetched: mockFetched,
    fetchModels: vi.fn().mockResolvedValue(undefined),
  }),
}))

import { useChatModelSelection } from '../useChatModelSelection'

function makeModel(name: string, provider: string, available = true): AvailableModel {
  return { name, provider, available, context_window: 8192, capabilities: [] }
}

describe('useChatModelSelection', () => {
  beforeEach(() => {
    localStorage.clear()
    mockLoading.value = false
    mockError.value = null
    mockFetched.value = true
    mockModels.value = [makeModel('llama3.2:3b', 'ollama'), makeModel('gpt-4o', 'openai')]
    const { selectedModel } = useChatModelSelection()
    selectedModel.value = ''
  })

  it('sends no override fields when set to auto (empty selection)', () => {
    const { overrideFields } = useChatModelSelection()
    expect(overrideFields.value).toEqual({})
  })

  it('derives provider from live model metadata for the selected model', () => {
    const { selectedModel, selectedProvider, overrideFields } = useChatModelSelection()
    selectedModel.value = 'gpt-4o'
    expect(selectedProvider.value).toBe('openai')
    expect(overrideFields.value).toEqual({ model: 'gpt-4o', provider: 'openai' })
  })

  it('pins the available provider when two providers list the same model name (#22896)', () => {
    mockModels.value = [makeModel('shared-model', 'provider-a', false), makeModel('shared-model', 'provider-b', true)]
    const { selectedModel, selectedProvider, overrideFields } = useChatModelSelection()
    selectedModel.value = 'shared-model'
    expect(selectedProvider.value).toBe('provider-b')
    expect(overrideFields.value).toEqual({ model: 'shared-model', provider: 'provider-b' })
  })

  it('sends no override for a selected model absent from live metadata', () => {
    const { selectedModel, overrideFields } = useChatModelSelection()
    selectedModel.value = 'vanished-model'
    expect(overrideFields.value).toEqual({})
  })

  it('keeps a persisted selection visible in picker options when not in the live list', () => {
    const { selectedModel, pickerModels } = useChatModelSelection()
    selectedModel.value = 'vanished-model'
    expect(pickerModels.value.map((m) => m.name)).toContain('vanished-model')
  })

  it('picker options match the live list when the selection is live', () => {
    const { selectedModel, pickerModels } = useChatModelSelection()
    selectedModel.value = 'llama3.2:3b'
    expect(pickerModels.value).toHaveLength(2)
  })

  it('lists only available models in the picker (#22896)', () => {
    mockModels.value = [makeModel('llama3.2:3b', 'ollama'), makeModel('claude-x', 'bedrock', false)]
    const { pickerModels } = useChatModelSelection()
    expect(pickerModels.value.map((m) => m.name)).toEqual(['llama3.2:3b'])
  })

  it('shows a persisted unavailable choice flagged unavailable but does not send it', () => {
    mockModels.value = [makeModel('llama3.2:3b', 'ollama'), makeModel('claude-x', 'bedrock', false)]
    const { selectedModel, pickerModels, overrideFields } = useChatModelSelection()
    selectedModel.value = 'claude-x'
    const entry = pickerModels.value.find((m) => m.name === 'claude-x')
    expect(entry).toMatchObject({ provider: 'bedrock', available: false })
    expect(overrideFields.value).toEqual({})
  })

  it('sends the override again once the persisted choice becomes available', () => {
    mockModels.value = [makeModel('claude-x', 'bedrock', false)]
    const { selectedModel, overrideFields } = useChatModelSelection()
    selectedModel.value = 'claude-x'
    expect(overrideFields.value).toEqual({})
    mockModels.value = [makeModel('claude-x', 'bedrock', true)]
    expect(overrideFields.value).toEqual({ model: 'claude-x', provider: 'bedrock' })
  })

  it('keeps sending a persisted choice, unlabelled, while the model list is loading', () => {
    mockModels.value = []
    mockLoading.value = true
    const { selectedModel, pickerModels, overrideFields } = useChatModelSelection()
    selectedModel.value = 'gpt-4o'
    expect(overrideFields.value).toEqual({ model: 'gpt-4o' })
    expect(pickerModels.value).toMatchObject([{ name: 'gpt-4o', available: true }])
  })

  it('keeps sending a persisted choice, unlabelled, before the first fetch has started', () => {
    mockModels.value = []
    mockFetched.value = false
    const { selectedModel, pickerModels, overrideFields } = useChatModelSelection()
    selectedModel.value = 'gpt-4o'
    expect(overrideFields.value).toEqual({ model: 'gpt-4o' })
    expect(pickerModels.value).toMatchObject([{ name: 'gpt-4o', available: true }])
  })

  it('sends nothing and flags the choice when the list loaded empty', () => {
    mockModels.value = []
    const { selectedModel, pickerModels, overrideFields } = useChatModelSelection()
    selectedModel.value = 'gpt-4o'
    expect(overrideFields.value).toEqual({})
    expect(pickerModels.value).toMatchObject([{ name: 'gpt-4o', available: false }])
  })

  it('sends nothing and exposes the error when the model fetch failed', () => {
    mockModels.value = []
    mockError.value = 'Network Error'
    const { selectedModel, overrideFields, error } = useChatModelSelection()
    selectedModel.value = 'gpt-4o'
    expect(overrideFields.value).toEqual({})
    expect(error.value).toBe('Network Error')
  })

  it('persists the selection to localStorage and clears it on auto', async () => {
    const { selectedModel } = useChatModelSelection()
    selectedModel.value = 'llama3.2:3b'
    await nextTick() // flush watcher
    expect(localStorage.getItem('autobot-chat-model-override')).toBe('llama3.2:3b')
    selectedModel.value = ''
    await nextTick()
    expect(localStorage.getItem('autobot-chat-model-override')).toBeNull()
  })
})
