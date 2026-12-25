// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * AutoBot - AI-Powered Automation Platform
 * Author: mrveiss
 *
 * Unit tests for useInlineEdit composable (#9205).
 */

import { describe, it, expect, beforeEach, vi } from 'vitest'
import { useInlineEdit } from '../useInlineEdit'

const { mockLoggerError } = vi.hoisted(() => ({ mockLoggerError: vi.fn() }))

// Plain function (not vi.fn) so a global mockReset cannot wipe the factory.
vi.mock('@/utils/debugUtils', () => ({
  createLogger: () => ({
    error: mockLoggerError,
    warn: vi.fn(),
    info: vi.fn(),
    debug: vi.fn(),
    log: vi.fn(),
  }),
}))

interface Item {
  id: number
  text: string
}

describe('useInlineEdit', () => {
  let save: ReturnType<typeof vi.fn>

  beforeEach(() => {
    mockLoggerError.mockReset()
    save = vi.fn().mockResolvedValue(undefined)
  })

  function setup() {
    return useInlineEdit<Item>((item) => item.text, save as (item: Item, value: string, base: string) => Promise<void>)
  }

  it('initialises with no item being edited', () => {
    const { editingId, editText } = setup()
    expect(editingId.value).toBeNull()
    expect(editText.value).toBe('')
  })

  it('startEdit sets editingId and seeds editText from getValue', () => {
    const { editingId, editText, startEdit } = setup()
    startEdit({ id: 7, text: 'hello' })
    expect(editingId.value).toBe(7)
    expect(editText.value).toBe('hello')
  })

  it('saveEdit skips save when value is unchanged and resets editingId', async () => {
    const { editingId, startEdit, saveEdit } = setup()
    const item = { id: 1, text: 'same' }
    startEdit(item)
    await saveEdit(item)
    expect(save).not.toHaveBeenCalled()
    expect(editingId.value).toBeNull()
  })

  it('saveEdit calls save with item and new value, then resets editingId', async () => {
    const { editingId, editText, startEdit, saveEdit } = setup()
    const item = { id: 2, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    await saveEdit(item)
    expect(save).toHaveBeenCalledExactlyOnceWith(item, 'new', 'old')
    expect(editingId.value).toBeNull()
  })

  it('keeps editingId set while save is pending', async () => {
    let resolveSave!: () => void
    save.mockImplementation(() => new Promise<void>((resolve) => { resolveSave = resolve }))
    const { editingId, editText, startEdit, saveEdit } = setup()
    const item = { id: 3, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    const pending = saveEdit(item)
    expect(editingId.value).toBe(3)
    resolveSave()
    await pending
    expect(editingId.value).toBeNull()
  })

  it('keeps the editor open with the typed text when the save fails', async () => {
    const failure = new Error('boom')
    save.mockRejectedValue(failure)
    const { editingId, editText, startEdit, saveEdit } = setup()
    const item = { id: 4, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    await expect(saveEdit(item)).resolves.toBeUndefined()
    expect(mockLoggerError).toHaveBeenCalledWith('Failed to save inline edit', failure)
    expect(editingId.value).toBe(4)
    expect(editText.value).toBe('new')
  })

  it('leaves an editor opened during a save alone and gives failed text back later', async () => {
    let rejectSave!: (reason: Error) => void
    save.mockImplementation(() => new Promise<void>((_resolve, reject) => { rejectSave = reject }))
    const { editingId, editText, unsaved, startEdit, saveEdit } = setup()
    const first = { id: 6, text: 'old' }
    startEdit(first)
    editText.value = 'typed'
    const pending = saveEdit(first)
    startEdit({ id: 7, text: 'other' })
    rejectSave(new Error('busy'))
    await pending
    expect(editingId.value).toBe(7)
    expect(unsaved.value[6]).toBe('typed')
    startEdit(first)
    expect(editText.value).toBe('typed')
  })

  it('saves once for Enter and the blur after it, and never after a cancel', async () => {
    const { editText, startEdit, saveEdit, cancelEdit } = setup()
    const item = { id: 8, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    await Promise.all([saveEdit(item), saveEdit(item)])
    expect(save).toHaveBeenCalledTimes(1)
    startEdit(item)
    editText.value = 'unwanted'
    cancelEdit()
    await saveEdit(item)
    expect(save).toHaveBeenCalledTimes(1)
  })

  it('shows the text being saved when its item is opened again before the answer', async () => {
    let resolveSave!: () => void
    save.mockImplementation(() => new Promise<void>((resolve) => { resolveSave = resolve }))
    const { editText, startEdit, saveEdit } = setup()
    const first = { id: 9, text: 'old' }
    startEdit(first)
    editText.value = 'typed'
    const pending = saveEdit(first)
    startEdit({ id: 10, text: 'other' })
    startEdit(first)
    expect(editText.value).toBe('typed')
    resolveSave()
    await pending
  })

  it('saves text typed during a save once that one is answered, also when another item is open by then', async () => {
    const answers: Array<() => void> = []
    save.mockImplementation(() => new Promise<void>((resolve) => { answers.push(resolve) }))
    const { editingId, editText, startEdit, saveEdit } = setup()
    const item = { id: 11, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    const pending = saveEdit(item)
    editText.value = 'newer'
    await saveEdit(item)
    startEdit({ id: 12, text: 'other' })
    answers[0]()
    await vi.waitFor(() => expect(answers).toHaveLength(2))
    answers[1]()
    await pending
    // The second save is made from the text the first one stored.
    expect(save.mock.calls.map((call) => call.slice(1))).toEqual([['new', 'old'], ['newer', 'new']])
    expect(editingId.value).toBe(12)
    expect(editText.value).toBe('other')
  })

  it('saves from the text the edit began with, and after a rebase from the text its item has now', async () => {
    save.mockRejectedValueOnce(new Error('changed'))
    const { editText, startEdit, saveEdit, rebase } = setup()
    const item = { id: 13, text: 'old' }
    startEdit(item)
    editText.value = 'mine'
    item.text = 'theirs'
    await saveEdit(item)
    expect(save).toHaveBeenLastCalledWith(item, 'mine', 'old')
    rebase(item.id)
    await saveEdit(item)
    expect(save).toHaveBeenLastCalledWith(item, 'mine', 'theirs')
  })

  it('counts typed text as a draft until it is saved, set aside included, and drops it only on discard', async () => {
    const { editingId, editText, drafts, startEdit, setAside, discard } = setup()
    const item = { id: 14, text: 'old' }
    startEdit(item)
    expect(drafts.value).toEqual([])
    editText.value = 'typed'
    expect(drafts.value).toEqual([{ id: 14, text: 'typed' }])
    setAside()
    expect(editingId.value).toBeNull()
    expect(drafts.value).toEqual([{ id: 14, text: 'typed' }])
    expect(save).not.toHaveBeenCalled()
    discard(14)
    expect(drafts.value).toEqual([])
  })

  it('keeps text that was set aside during a save and is newer than what the save stored', async () => {
    let resolveSave!: () => void
    save.mockImplementation(() => new Promise<void>((resolve) => { resolveSave = resolve }))
    const { editText, drafts, startEdit, saveEdit, setAside } = setup()
    const item = { id: 16, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    const pending = saveEdit(item)
    editText.value = 'newer'
    setAside()
    expect(drafts.value).toEqual([{ id: 16, text: 'newer' }])
    resolveSave()
    await pending
    expect(drafts.value).toEqual([{ id: 16, text: 'newer' }])
  })

  it('tries a failed save again from the same text, whatever its item has become', async () => {
    save.mockRejectedValue(new Error('offline'))
    const { editText, startEdit, saveEdit, rebase } = setup()
    const item = { id: 17, text: 'theirs' }
    startEdit(item)
    editText.value = 'mine'
    rebase(item.id)
    await saveEdit(item)
    item.text = 'a third text'
    await saveEdit(item)
    expect(save.mock.calls.map((call) => call[2])).toEqual(['theirs', 'theirs'])
  })

  it('settles only when the saves under way have been answered', async () => {
    let resolveSave!: () => void
    save.mockImplementation(() => new Promise<void>((resolve) => { resolveSave = resolve }))
    const { editText, drafts, startEdit, saveEdit, settle } = setup()
    const item = { id: 15, text: 'old' }
    startEdit(item)
    editText.value = 'new'
    void saveEdit(item)
    const settled = settle()
    expect(drafts.value).toEqual([{ id: 15, text: 'new' }])
    resolveSave()
    await settled
    expect(drafts.value).toEqual([])
  })

  it('allows cancelling by resetting editingId externally (escape key pattern)', () => {
    const { editingId, startEdit } = setup()
    startEdit({ id: 5, text: 'x' })
    editingId.value = null
    expect(editingId.value).toBeNull()
  })
})
