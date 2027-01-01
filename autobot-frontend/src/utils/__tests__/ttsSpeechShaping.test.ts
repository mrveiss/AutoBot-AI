// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Speech shaping (#13102): the page keeps fenced and indented code out of the
 * SPOKEN copy; markdown, URLs and paths are left for the server (#21364).
 */
import { describe, it, expect } from 'vitest'
import { createSpeechShaper, extractCompleteSentences, shapeForSpeech } from '../ttsSentences'
import fixture from './fixtures/speechShaping.json'

// Markdown, URLs and paths are shaped by the server (#21364). The shared fixture holds
// what the page sends for each text and what the engine then gets; the server's
// tests/speech/speech_text_21364_test.py reads the same file.
const shape = (text: string) => shapeForSpeech(text).replace(/\n/g, ' ')

describe('the shared speech shaping cases (#21364)', () => {
  it.each(fixture.cases)('sends the page side of: $name', ({ text, page }) => {
    expect(shapeForSpeech(text)).toBe(page)
  })
})

describe('createSpeechShaper — fenced code (#13102)', () => {
  it('drops a fenced block entirely', () => {
    expect(shape('Before.\n```python\nsecret()\n```\nAfter.')).toBe('Before. After.')
  })

  it('drops the block when the ``` marker splits across two streamed deltas', () => {
    const shaper = createSpeechShaper()
    const spoken = [
      shaper.push('Before\n``'),
      shaper.push('`py\nsecret()\n`'),
      shaper.push('``\nAfter.'),
      shaper.flush(),
    ].filter(Boolean)

    expect(spoken).toEqual(['Before', 'After.'])
  })

  it('keeps fence state across slices: nothing inside an open fence is spoken', () => {
    const shaper = createSpeechShaper()
    expect(shaper.push('Code:\n```')).toBe('Code:')
    expect(shaper.push('rm -rf build. ')).toBe('')
    expect(shaper.flush()).toBe('')
  })

  it('does not treat ``` in the middle of a line as a fence', () => {
    expect(shape('Use ``` to mark code. Then continue.')).toBe('Use ``` to mark code. Then continue.')
  })

  it('keeps a four-backtick block closed against an inner ``` line', () => {
    expect(shape('Intro.\n````md\n```\nsecret()\n```\n````\nAfter.')).toBe('Intro. After.')
  })

  it('drops a ~~~ fence, including when its marker splits across slices', () => {
    expect(shape('Intro.\n~~~\nsecret()\n~~~\nOutro.')).toBe('Intro. Outro.')
    const shaper = createSpeechShaper()
    expect([shaper.push('Intro\n~~'), shaper.push('~\nsecret()\n~~~\nOutro.')]).toEqual(['Intro', 'Outro.'])
  })

  it('does not swallow ~~strikethrough~~ at the start of a slice', () => {
    const shaper = createSpeechShaper()
    expect([shaper.push('Intro\n~~'), shaper.push('old~~ news.')]).toEqual(['Intro', '~~old~~ news.'])
  })

  it('knows a fence is open after being primed with skipped text', () => {
    // ChatInterface primes the shaper with the text voice was enabled after
    const shaper = createSpeechShaper()
    shaper.push('Setup:\n```bash\nmake')
    expect(shaper.push('\nrm -rf build\n```\nDone.')).toBe('Done.')
  })

  it('drops an indented code block that follows a blank line (#17953)', () => {
    expect(shape('Intro:\n\n    secret()\n    more()\n\nOutro.')).toBe('Intro: Outro.')
  })

  it('keeps an indented line that continues a paragraph (#17953)', () => {
    expect(shape('Intro line\n    continues here.')).toBe('Intro line continues here.')
  })

  it('keeps indented list content, nested items included (#17953)', () => {
    expect(shape('- item\n\n    - nested item\n    second para')).toBe('- item - nested item second para')
  })

  it('drops an indented code block inside a list item, past its content column (#17953)', () => {
    expect(shape('- item\n\n        secret()\n\nDone.')).toBe('- item Done.')
    expect(shape('1. step\n\n       secret()\n\n   then this')).toBe('1. step then this')
  })

  it('keeps a list item paragraph indented less than four past its content (#17953)', () => {
    expect(shape('- item\n\n    more about it')).toBe('- item more about it')
  })

  it('drops an indented block that arrives over several streamed slices (#17953)', () => {
    const shaper = createSpeechShaper()
    const spoken = [shaper.push('Example below.\n\n'), shaper.push('    run()\n'), shaper.push('\nDone.')]
    expect(spoken).toEqual(['Example below.', '', 'Done.'])
  })

  it('keeps a paragraph continuation that arrives after a slice ending in a newline (#17953)', () => {
    const shaper = createSpeechShaper()
    expect([shaper.push('Intro.\n'), shaper.push('    continued here.')]).toEqual(['Intro.', 'continued here.'])
  })

  it('classifies a line only once its indent and list marker are complete (#17953)', () => {
    const indent = createSpeechShaper()
    expect([indent.push('Example.\n\n  '), indent.push('  run()\n\nDone.')]).toEqual(['Example.', 'Done.'])
    const marker = createSpeechShaper()
    expect([marker.push('Steps:\n-'), marker.push(' item\n\n    more about it')]).toEqual(['Steps:', '- item\nmore about it'])
  })

  it('leaves a split single backtick for the server', () => {
    const shaper = createSpeechShaper()
    expect(shaper.push('Run `')).toBe('Run `')
    expect(shaper.push('ls` now.')).toBe('ls` now.')
  })

  it('never sends a held partial marker, even when the reply ends on it', () => {
    const shaper = createSpeechShaper()
    expect(shaper.push('odd\n``')).toBe('odd')
    expect(shaper.flush()).toBe('')
  })

  it('takes a leading fence run off a line it keeps, so the server cannot read it as one', () => {
    const shaper = createSpeechShaper()
    expect([shaper.push('Use it. '), shaper.push('``` marks code.')]).toEqual(['Use it.', 'marks code.'])
  })
})

describe('transcript is unaffected by shaping (#13102)', () => {
  it('advances the streaming cursor over the RAW text while only the spoken copy is shaped', () => {
    // Mirrors ChatInterface's watcher: cursor accounting runs on the displayed
    // message content; the shaper only sees the slices handed to TTS.
    const transcript = 'First see [docs](https://a.io/x) now. Then edit src/app/main.py please. '
    const before = transcript
    const shaper = createSpeechShaper()

    const { sentences, spans, consumed } = extractCompleteSentences(transcript, 20)
    const spoken = spans.map((span) => shaper.push(span))

    expect(transcript).toBe(before)
    expect(consumed).toBe(transcript.length)
    expect(sentences.map((s) => s.trim()).join(' ')).toBe(transcript.trim())
    expect(spans.join('')).toBe(transcript.slice(0, consumed))
    expect(spoken).toEqual(['First see [docs](https://a.io/x) now.', 'Then edit src/app/main.py please.'])
  })
})
