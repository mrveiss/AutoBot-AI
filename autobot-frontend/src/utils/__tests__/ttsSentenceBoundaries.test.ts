// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// #23313: golden fixtures for where a spoken sentence ends. Each FIXED case is
// split wrongly by the regex the splitter used before (`(?<=[.!?])\s+`); each
// GUARD case was already right and must stay right. Decimals and URLs are guards:
// the old regex needed whitespace after a terminator, so it never split inside them.

import { describe, it, expect } from 'vitest'
import { MIN_TTS_SENTENCE_CHARS, createTtsStream, extractCompleteSentences, extractOpeningChunk } from '../ttsSentences'
import { findSentenceBoundaries } from '../ttsSentenceBoundaries'

/** Every sentence the splitter finds in `text`, plus the unterminated remainder. */
function split(text: string): string[] {
  const { sentences, consumed } = extractCompleteSentences(text, 1)
  const rest = text.slice(consumed).trim()
  return rest ? [...sentences, rest] : sentences
}

/** The splitter before #23313, kept here only to show which fixtures it got wrong. */
function legacySplit(text: string): string[] {
  return text.split(/(?<=[.!?])\s+/).filter(Boolean)
}

const FIXED: Array<[string, string, string[]]> = [
  ['English title', 'Mr. Smith arrived. He sat down.', ['Mr. Smith arrived.', 'He sat down.']],
  ['English e.g.', 'Use a tool, e.g. this one. Then stop.', ['Use a tool, e.g. this one.', 'Then stop.']],
  ['English approx.', 'It takes approx. 5 minutes. Then done.', ['It takes approx. 5 minutes.', 'Then done.']],
  ['German z.B.', 'Nimm z.B. das Rad. Dann los.', ['Nimm z.B. das Rad.', 'Dann los.']],
  ['Latvian piem.', 'Ņem, piem. Jāni. Tad ej.', ['Ņem, piem. Jāni.', 'Tad ej.']],
  ['ellipsis mid-sentence', 'I think... maybe not. Fine.', ['I think... maybe not.', 'Fine.']],
  ['unicode ellipsis ends a sentence', 'Wait… Then it worked.', ['Wait…', 'Then it worked.']],
  ['Chinese', '你好。我很好！你呢？', ['你好。', '我很好！', '你呢？']],
  ['Japanese with a closing bracket', '「行こう。」と言った。', ['「行こう。」', 'と言った。']],
  ['full-width terminators in Latin text', 'Done！Next？Yes', ['Done！', 'Next？', 'Yes']],
  ['Arabic question mark', 'كيف حالك؟ أنا بخير.', ['كيف حالك؟', 'أنا بخير.']],
  ['Urdu full stop', 'یہ ٹھیک ہے۔ اب چلیں۔', ['یہ ٹھیک ہے۔', 'اب چلیں۔']],
  ['closing quote after the terminator', 'He said "stop." Then left.', ['He said "stop."', 'Then left.']],
]

const GUARDS: Array<[string, string, string[]]> = [
  ['decimal', 'The value is 3.14 today. Next one.', ['The value is 3.14 today.', 'Next one.']],
  ['version number', 'Install v2.5.1 now. Then restart.', ['Install v2.5.1 now.', 'Then restart.']],
  ['URL', 'See https://example.com/a.b?c=1 for more. Thanks.', ['See https://example.com/a.b?c=1 for more.', 'Thanks.']],
  ['domain at a sentence end', 'Visit example.com. Then log in.', ['Visit example.com.', 'Then log in.']],
  ['question and exclamation', 'Really? Yes! Good.', ['Really?', 'Yes!', 'Good.']],
  ['digit after a period', 'Step 1. 5 items remain.', ['Step 1.', '5 items remain.']],
  ['full-width decimal point', 'The value is ３．１４ today. Next one.', ['The value is ３．１４ today.', 'Next one.']],
  ['a unit that ends a sentence', 'It took 5 ms. Then it was done.', ['It took 5 ms.', 'Then it was done.']],
  ['a name suffix that ends a sentence', 'I met John Smith Jr. Then we left.', ['I met John Smith Jr.', 'Then we left.']],
  ['a line break before a lowercase word', 'Run the install.\nnpm then works.', ['Run the install.', 'npm then works.']],
]

describe('sentence boundaries — fixed cases (#23313)', () => {
  it.each(FIXED)('%s', (_name, text, expected) => {
    expect(split(text)).toEqual(expected)
    expect(legacySplit(text)).not.toEqual(expected)
  })
})

describe('sentence boundaries — guards (#23313)', () => {
  it.each(GUARDS)('%s', (_name, text, expected) => {
    expect(split(text)).toEqual(expected)
    expect(legacySplit(text)).toEqual(expected)
  })
})

describe('sentence boundaries — streaming (#23313)', () => {
  it('holds a CJK sentence until a following character shows it is complete', () => {
    expect(extractCompleteSentences('你好。', 1).consumed).toBe(0)
    expect(extractCompleteSentences('你好。我', 1).sentences).toEqual(['你好。'])
  })

  it('never splits after an abbreviation at the end of a slice', () => {
    expect(extractCompleteSentences('Talk to Dr. ', 1).consumed).toBe(0)
  })

  it('commits an Urdu full stop at the end of a slice, as it does a Latin one', () => {
    expect(extractCompleteSentences('یہ ٹھیک ہے۔ ', 1).sentences).toEqual(['یہ ٹھیک ہے۔'])
  })

  it.each(['「行こう。」', '你呢！！', 'I think... '])('holds %j whole at the end of a slice', (text) => {
    expect(extractCompleteSentences(text, 1).consumed).toBe(0)
  })

  it('merges short CJK sentences up to the minimum length (#1485)', () => {
    const s = '今天天气很好。' // 7 characters
    const { sentences } = extractCompleteSentences(s + s + s + '我', MIN_TTS_SENTENCE_CHARS)
    expect(sentences).toEqual([s + s + s])
  })

  it('lets no opening chunk jump ahead of a short CJK sentence held for merging (#13103)', () => {
    expect(createTtsStream().next('你好。我很好')).toEqual({ spans: [], consumed: 0 })
  })
})

describe('sentence boundaries — opening chunk and cost (#23313)', () => {
  it.each([
    'Please contact the highly experienced specialist Dr. ',
    'I have been thinking about this for quite a while... ',
  ])('never cuts an opening right after a held abbreviation or ellipsis: %j', (text) => {
    expect(text.length).toBeGreaterThanOrEqual(48) // long enough for the word fallback
    expect(extractOpeningChunk(text)).toBeNull()
  })

  it.each(['.', '！'])('scans a long unfinished %j run in linear time', (mark) => {
    // Measured, not a test timeout: the scan is synchronous, so a timeout timer could not interrupt it.
    // Linear takes milliseconds; the quadratic rescan took seconds on far shorter runs.
    const started = performance.now()
    expect(findSentenceBoundaries(mark.repeat(50_000))).toEqual([])
    expect(performance.now() - started).toBeLessThan(1000)
  })
})
