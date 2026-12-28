// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Cross-language SSOT port guard.
 * =================================
 *
 * `PORT_DEFAULTS` in `src/config/ssot-config.ts` spreads the ports generated from
 * `autobot_shared/ssot_config.py` (`gen_frontend_types.py`, #22750). The generated VALUES cannot
 * drift: the generator drift gate fails when a Python value changes without regeneration, which
 * replaced the value-for-value tests for ports (#13074), the permission vocabularies (#13073)
 * and `CATEGORY_DEFAULTS` (#14047). What the gate cannot see is a NEW Python port nobody
 * decided about, so this file keeps that decision explicit: every `PortConfig` field is either
 * mirrored or listed below with the reason it is one-sided.
 *
 * Mechanism: this reads the *Python source text* and extracts the declarations with anchored
 * regexes, without executing Python. The frontend unit job checks out the whole repo.
 */

import { existsSync, readFileSync } from 'node:fs'
import { dirname, join, resolve } from 'node:path'
import { describe, it, expect } from 'vitest'

import { PORT_DEFAULTS } from '../ssot-config'

const PYTHON_SSOT_RELATIVE = join('autobot_shared', 'ssot_config.py')

/**
 * Locate the canonical Python config by walking up from the working directory.
 *
 * `import.meta.url` is not usable here: under the jsdom environment it is an
 * `http://` URL, not a `file://` one.  Walking up keeps the lookup independent
 * of whether vitest was invoked from `autobot-frontend/` or the repo root.
 */
function findPythonSsotPath(): string {
  let dir = resolve(process.cwd())
  for (;;) {
    const candidate = join(dir, PYTHON_SSOT_RELATIVE)
    if (existsSync(candidate)) return candidate
    const parent = dirname(dir)
    if (parent === dir) break
    dir = parent
  }
  throw new Error(
    `Could not locate ${PYTHON_SSOT_RELATIVE} above ${process.cwd()} — this parity guard requires a full repo checkout, not a frontend-only one.`,
  )
}

const PYTHON_SSOT_PATH = findPythonSsotPath()

function readPythonSsot(): string {
  const source = readFileSync(PYTHON_SSOT_PATH, 'utf-8')
  if (source.length === 0) {
    throw new Error(`Canonical Python config is empty: ${PYTHON_SSOT_PATH}`)
  }
  return source
}

/**
 * Return the indented body of a top-level `class <name>(...)` or bare
 * `class <name>:` (#14047 — `CategoryDefaults` has no base-class parens,
 * unlike `PermissionMode(str, Enum)`).
 *
 * Throws when the class is gone — a rename must fail loudly rather than let
 * every assertion below pass vacuously against an empty extraction.
 */
function pythonClassBody(source: string, className: string): string {
  const lines = source.split('\n')
  const start = lines.findIndex((line) =>
    new RegExp(`^class ${className}[(:]`).test(line),
  )
  if (start === -1) {
    throw new Error(
      `class ${className} not found in the given Python source — it was renamed or removed; update this parity test alongside it.`,
    )
  }
  const body: string[] = []
  for (let i = start + 1; i < lines.length; i++) {
    if (/^\S/.test(lines[i])) break
    body.push(lines[i])
  }
  return body.join('\n')
}

/** Extract `name: int = Field(default=N, ...)` pairs from `class PortConfig`. */
function pythonPortDefaults(source: string): Record<string, number> {
  const body = pythonClassBody(source, 'PortConfig')
  const defaults: Record<string, number> = {}
  const field = /^ {4}([a-z][a-z0-9_]*)\s*:\s*int\s*=\s*Field\(\s*default=(\d+)/gm
  let match: RegExpExecArray | null
  while ((match = field.exec(body)) !== null) {
    defaults[match[1]] = Number(match[2])
  }
  if (Object.keys(defaults).length === 0) {
    throw new Error(
      'Parsed zero ports out of Python PortConfig — the declaration shape changed; fix this parser rather than trusting an empty comparison.',
    )
  }
  return defaults
}

/**
 * Ports that legitimately exist on one side only.
 *
 * Python-only: backend-internal services the main frontend never addresses
 * directly. TS-only: a frontend-to-frontend link with no Python analog.
 * Anything appearing on one side that is *not* listed here is unmirrored
 * drift and fails below.
 *
 * Each entry carries its reason inline (#14173 review) — a bare list rots:
 * an entry naming a field that was later removed from PortConfig exempts
 * nothing while still looking authoritative, because the "still genuinely
 * one-sided" check below only proves the Python side still HAS the field,
 * never why keeping it one-sided is still correct.
 */
const PYTHON_ONLY_PORTS = [
  // #3094/#3829/#928 (originally cited here) are the ssot_config.py field
  // comments' OWN issue refs for why that port NUMBER was chosen — not for
  // the frontend/backend boundary claim below. Wrong-but-plausible citations
  // are worse than none (#14173 review), so the architectural reason is
  // stated plainly instead of re-attaching an unrelated issue number.
  'chromadb', // ChromaDB vector store — the backend talks to it directly; the frontend only ever goes through backend API routes
  'tts', // TTS worker — backend-to-worker only, no frontend consumer
  'frontend_http', // nginx's plain-HTTP port, read only by the backend's config.frontend_url (#19326) — the browser frontend is served from it and addresses itself by its runtime origin
  'chrome_cdp', // Chrome DevTools Protocol — backend browser-automation only
  // raw VNC protocol port (x11vnc), consumed by the node's own systemd
  // service + the Ansible vnc role. The frontend's desktop viewer only ever
  // talks to the noVNC WEB port ('vnc' above, already mirrored) — no
  // frontend file reads AUTOBOT_VNC_SERVER_PORT. One hardcoded `5901`
  // exists (SecretsManager.vue's `placeholder="5901"` on a per-host VNC
  // port form field), but it is a UI example on user-entered data for an
  // arbitrary external host, not a functional default sourced from any
  // SSOT; the `5901` literals in *.test.ts are a separate, unrelated
  // per-session `vnc_port` API-response mock (AdvancedControlApiClient), a
  // dynamic runtime value with no static SSOT default on either side (#14173)
  'vnc_server',
  // VNC display-to-port base (RFB 5900 + display, #22146): read only by the backend's
  // desktop_streaming_manager to allocate per-session x11vnc ports; the frontend gets
  // the session's port from the API response and addresses only the noVNC web port ('vnc')
  'vnc_base',
  // The Windows NPU worker (#19325): the backend pairs and dials it; the frontend never
  // addresses it, and reads only the Linux worker's port ('npu' above).
  'npu_windows',
] as const
// frontendServed: the port the browser reaches on a nginx host; it has no Python reader (#20058)
const TS_ONLY_PORTS = ['slmAdmin', 'frontendServed'] as const

describe('Python source parser (self-check)', () => {
  it('reads the canonical Python config off disk', () => {
    // Deliberately does NOT pin the base class: #13325 changed every settings
    // class from `BaseSettings` to `RedactedSettings` (a repr-redacting mixin)
    // and broke this self-check, which only exists to prove we read the right
    // file. `pythonClassBody` below is what actually parses the declarations.
    expect(readPythonSsot()).toContain('class PortConfig(')
  })

  it('throws instead of returning nothing when a class is missing', () => {
    expect(() => pythonClassBody(readPythonSsot(), 'NoSuchClass')).toThrow(
      /not found/,
    )
  })

  it('extracts a non-empty result from each declaration it parses', () => {
    const source = readPythonSsot()
    expect(Object.keys(pythonPortDefaults(source)).length).toBeGreaterThan(0)
  })
})

describe('SSOT parity: port defaults (#13074)', () => {
  it('no new Python-only port appears without being mirrored or allow-listed', () => {
    const pythonPorts = pythonPortDefaults(readPythonSsot())
    const unmirrored = Object.keys(pythonPorts).filter(
      (name) =>
        !(name in PORT_DEFAULTS) &&
        !(PYTHON_ONLY_PORTS as readonly string[]).includes(name),
    )
    expect(unmirrored).toEqual([])
  })

  it('no new TS-only port appears without being mirrored or allow-listed', () => {
    const pythonPorts = pythonPortDefaults(readPythonSsot())
    const unmirrored = Object.keys(PORT_DEFAULTS).filter(
      (name) =>
        !(name in pythonPorts) &&
        !(TS_ONLY_PORTS as readonly string[]).includes(name),
    )
    expect(unmirrored).toEqual([])
  })

  it('each allow-listed one-sided port is still genuinely one-sided', () => {
    const pythonPorts = pythonPortDefaults(readPythonSsot())
    for (const name of PYTHON_ONLY_PORTS) {
      expect(pythonPorts).toHaveProperty(name)
      expect(PORT_DEFAULTS).not.toHaveProperty(name)
    }
    for (const name of TS_ONLY_PORTS) {
      expect(PORT_DEFAULTS).toHaveProperty(name)
      expect(pythonPorts).not.toHaveProperty(name)
    }
  })
})
