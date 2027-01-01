// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * What the browser may keep of a typed slash command (#24482). The server runs commands and stores a `/secrets`
 * one without its value; until its answer brings that text, the chat holds {@link SECRETS_PLACEHOLDER}.
 * The patterns and words follow the server's recognisers (`slash_command_handler.py`, `slash_command_text.py`,
 * `slash_secrets_command.py`); both sides run the table of cases in `chat_command_cases_24482.json`.
 */
// Python's `\s` and this one differ: U+FEFF is not a space there, U+001C-001F and U+0085 are.
const SPACE = '(?:[^\\S\\ufeff]|[\\x1c-\\x1f\\x85])'
const EDGE = '[\\s\\x1c-\\x1f\\x85\\u200b-\\u200f\\u2060]+'
const WORD = '[\\p{L}\\p{N}_]+'
const LEADING = new RegExp(`^${EDGE}`, 'u')
const TRAILING = new RegExp(`${EDGE}$`, 'u')
const CHAT_COMMAND = new RegExp(`^/(${WORD})(?:@${WORD})?(?:${SPACE}+[^\\n]*)?$`, 'u')
const SECRETS_COMMAND = new RegExp(`^/secrets?(?:@${WORD})?(?=$|${SPACE})`, 'iu')

/** The text as commands are read in it: without the unseen characters at its edges. */
const commandText = (text: string): string => text.replace(LEADING, '').replace(TRAILING, '')

export const SECRETS_PLACEHOLDER = '/secrets **********'

/** The words of `parse_command`'s map; a test holds the two together. */
export const COMMAND_WORDS: ReadonlySet<string> = new Set(
  'docs doc documentation help h status st scan nmap security sec assessment secrets secret'.split(' '),
)

export const isSecretsCommand = (text: string): boolean => SECRETS_COMMAND.test(commandText(text))

/** Whether the text is a command AutoBot has; "/tmp is full" is an ordinary message. */
export const isChatCommand = (text: string): boolean =>
  isSecretsCommand(text) || COMMAND_WORDS.has(CHAT_COMMAND.exec(commandText(text))?.[1].toLowerCase() ?? '')

/** The text a user message may be shown and saved with, before the server has said what it kept. */
export const shownText = (typed: string): string => (isSecretsCommand(typed) ? SECRETS_PLACEHOLDER : typed)

interface Turn {
  id: string
  sender: string
  content: string
}

interface TurnStore {
  sessions: { id: string; messages: Turn[] }[]
  updateMessage: (id: string, updates: { content: string }, sessionId?: string) => void
}

/** The answer of a `/secrets` turn says which text the history holds: this send's waiting message takes it over. */
export function takeKeptText(store: TurnStore, kept: string, sessionId: string | undefined, messageId?: string): void {
  const messages = store.sessions.find((s) => s.id === sessionId)?.messages ?? []
  const waiting = messages.find((m) => m.id === messageId && m.content === SECRETS_PLACEHOLDER)
  if (waiting) store.updateMessage(waiting.id, { content: kept }, sessionId)
}

/** Whether the server's echo is of this local message; a waiting one takes over the echo's kept text. */
export function isEchoOf(local: { content: string }, echoed: string): boolean {
  if (local.content === SECRETS_PLACEHOLDER && isSecretsCommand(echoed)) local.content = echoed
  return local.content === echoed
}
