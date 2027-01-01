// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
//
// Is a transcript the reply heard back through the microphone? (#22987) It is taken for an echo when it has at
// least ECHO_MIN_WORDS words and at least ECHO_MIN_SHARE of them stand together in what was just spoken. Anything
// shorter is never one: "stop" must interrupt a reply that says "stop" too.

export const ECHO_MIN_WORDS = 4
export const ECHO_MIN_SHARE = 0.8
/** Words a stretch of the reply may be longer than the transcript: the recogniser leaves some out. */
const SLACK = 2
const REMEMBERED_SENTENCES = 30

/**
 * A reply's sentences as far as the page can tell what is heard of them: the server prepares the text (#21364), so
 * a link is said as its text, and an address or a path as a few words the page does not know.
 */
const asHeard = (text: string): string =>
  text
    .replace(/!?\[([^\]]*)\]\([^)]*\)/g, '$1')
    .replace(/\b(?:https?:\/\/|www\.)\S+/gi, ' ')
    .replace(/\S*\/\S*\/\S*/g, ' ')

const wordsOf = (text: string): string[] => text.toLowerCase().match(/[\p{L}\p{M}\p{N}]+/gu) ?? []

/** How many of `heard` are in `stretch`, each word of which answers for one. */
function shared(heard: string[], stretch: string[]): number {
  const left = [...stretch]
  return heard.filter((word) => {
    const at = left.indexOf(word)
    if (at >= 0) left.splice(at, 1)
    return at >= 0
  }).length
}

export function isEcho(transcript: string, spoken: readonly string[]): boolean {
  const heard = wordsOf(transcript)
  if (heard.length < ECHO_MIN_WORDS) return false
  const said = wordsOf(asHeard(spoken.join(' ')))
  const needed = heard.length * ECHO_MIN_SHARE
  return said.some((_, from) => shared(heard, said.slice(from, from + heard.length + SLACK)) >= needed)
}

/** The sentences handed to speech lately, of this reply and the one before. */
export function createSpokenMemory() {
  let spoken: string[] = []
  return {
    note(sentence: string): void {
      spoken = [...spoken, sentence].slice(-REMEMBERED_SENTENCES)
    },
    isEcho: (transcript: string): boolean => isEcho(transcript, spoken),
    clear(): void {
      spoken = []
    },
  }
}
