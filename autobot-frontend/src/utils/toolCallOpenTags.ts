// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * Where a tool call's opening tag ends (#24007). Mirrors `_square_tag_edits` and `_ObjectReader` in
 * `autobot-backend/chat_workflow/tool_call_grammar.py`: params that are a JSON object end where the object does,
 * whatever their strings hold; other params are searched for the end, each tag only up to the next one.
 */

/** A tag whose `[` is already `<`, up to the quote that opens its params. */
const PARAMS_OPEN_RE = /<\s*tool_?\s*call\b[^\]<>]*?params=(["'])/gi
/** That head when it holds attributes and nothing else: what tells a call from prose that mentions one. */
const ATTRIBUTE_HEAD_RE =
  /^<\s*tool_?\s*call\b(?:\s+[\w-]+\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'=]+))*\s*params=["']$/i
/** A call the stream cut before its params: a tool name and at most the start of `params=`, at the very end. */
const CUT_HEAD_RE =
  /[<[]\s*tool_?\s*call\s+name="[\w.:-]*(?:"(?:\s+[\w-]+="[^"<>\]\n]*")*\s*(?:p(?:a(?:r(?:a(?:m(?:s=?)?)?)?)?)?)?)?$/i
const CLOSE_START_RE = /<\/\s*tool_?\s*call\b/gi

type Quote = '"' | "'"
/** Per params quote: what closes the tag right after a JSON object. */
const AFTER_OBJECT: Record<Quote, RegExp> = { '"': /\s*"\s*[\]>]/y, "'": /\s*'\s*[\]>]/y }
/** Per params quote, for other params: the end of the tag after a `}`, else after any quote. */
const TAG_ENDS: Record<Quote, RegExp[]> = {
  '"': [/\}\s*"\s*[\]>]/, /"\s*[\]>]/],
  "'": [/\}\s*'\s*[\]>]/, /'\s*[\]>]/],
}

/** Characters all object reads of one text may look at: a multiple of its length, so hostile text stays linear. */
const READS_PER_CHAR = 8
const READS_FLOOR = 4096

interface Budget {
  left: number
}

/** What JSON may hold outside a string, brackets apart. Anything else and this is not an object. */
const UNQUOTED_RE =
  /[:,\d\seE+-]|(?<=\d)\.(?=\d|$)|true|false|null|(?:t(?:ru?)?|f(?:a(?:ls?)?)?|n(?:ul?)?)$/y
const BLANK_LINE_RE = /\n[^\S\n]*\n/y

/** An object that is still open where the text ends. */
const UNFINISHED = 'unfinished'

interface OpenTag {
  start: number
  head: string
  /** The closing bracket's position, and how far openings written inside the params reach. */
  end: { at: number; past: number } | null
  /** The text stops inside this tag: a reply still streaming, or cut off. */
  cut: boolean
}

function isJson(source: string): boolean {
  try {
    // The backend's parser takes raw newlines inside strings; a blank in their place keeps that
    JSON.parse(source.replace(/\p{Cc}/gu, ' '))
    return true
  } catch {
    return false
  }
}

/**
 * The position after the object at *from* (blanks skipped), or null when there is none. `UNFINISHED` when the text
 * ends inside what still reads as JSON; a blank line outside a string says the reply has moved on.
 */
function endOfObject(text: string, from: number, budget: Budget): number | typeof UNFINISHED | null {
  const opening = /\s*\{(?=\s*(?:["}]|$))/y
  opening.lastIndex = from
  if (!opening.test(text)) return null
  const begin = opening.lastIndex - 1
  let depth = 0
  let inString = false
  let movedOn = false
  let i = begin
  for (; i < text.length && budget.left > 0; i++, budget.left--) {
    const char = text[i]
    if (inString) {
      if (char === '\\') i++
      else if (char === '"') inString = false
    } else if (char === '"') inString = true
    else if (char === '{' || char === '[') depth++
    else if ((char === '}' || char === ']') && --depth === 0) {
      return isJson(text.slice(begin, i + 1)) ? i + 1 : null
    } else {
      movedOn ||= matchesAt(BLANK_LINE_RE, text, i)
      if (!matchesAt(UNQUOTED_RE, text, i)) return null
      i = UNQUOTED_RE.lastIndex - 1
    }
  }
  return i >= text.length && !movedOn ? UNFINISHED : null
}

function matchesAt(pattern: RegExp, text: string, from: number): boolean {
  pattern.lastIndex = from
  return pattern.test(text)
}

/** Where the tag's closing bracket is, for params from *start*. */
function tagEnd(text: string, start: number, next: number, quote: Quote, stop: number | null) {
  if (stop !== null) {
    const after = AFTER_OBJECT[quote]
    if (matchesAt(after, text, stop)) return { at: after.lastIndex - 1, past: after.lastIndex }
  }
  const segment = text.slice(start, next)
  for (const pattern of TAG_ENDS[quote]) {
    const found = pattern.exec(segment)
    if (found) return { at: start + found.index + found[0].length - 1, past: 0 }
  }
  return null
}

/** Every opening tag that has params, in order: the one reading both rewrites below share. */
function openTags(text: string): OpenTag[] {
  const tags = [...text.matchAll(PARAMS_OPEN_RE)]
  const lastClose = [...text.matchAll(CLOSE_START_RE)].pop()?.index ?? -1
  const budget: Budget = { left: READS_PER_CHAR * text.length + READS_FLOOR }
  const found: OpenTag[] = []
  let past = 0
  tags.forEach((tag, i) => {
    if (tag.index < past) return
    const start = tag.index + tag[0].length
    const next = tags[i + 1]?.index ?? text.length
    const read = endOfObject(text, start, budget)
    const stop = typeof read === 'number' ? read : null
    const end = tagEnd(text, start, next, tag[1] as Quote, stop)
    past = Math.max(past, end?.past ?? 0)
    let cut = read === UNFINISHED && lastClose < tag.index
    if (!end && stop !== null) cut = matchesAt(/\s*["']?\s*$/y, text, stop)
    if (!end && read === null) cut = matchesAt(/\s*$/y, text, start)
    found.push({ start: tag.index, head: tag[0], end, cut })
  })
  return found
}

/** The `]` that ends each opening tag, as `>`. */
export function closeSquareTags(text: string): string {
  let written = 0
  let result = ''
  for (const { end } of openTags(text)) {
    if (!end || text[end.at] !== ']') continue
    result += `${text.slice(written, end.at)}>`
    written = end.at + 1
  }
  return result + text.slice(written)
}

/**
 * Each opening tag written as a bare `<TOOL_CALL>`, so no params are left to read or show, whatever lines and
 * brackets they hold. A call the text stops inside is dropped from its start. Prose that only mentions a tag stays.
 */
export function collapseOpenTags(text: string): string {
  let written = 0
  let result = ''
  for (const { start, head, end, cut } of openTags(text)) {
    if (start < written || !ATTRIBUTE_HEAD_RE.test(head)) continue
    if (cut) return result + text.slice(written, start)
    if (!end) continue
    result += `${text.slice(written, start)}<TOOL_CALL>`
    written = end.at + 1
  }
  return (result + text.slice(written)).replace(CUT_HEAD_RE, '')
}
