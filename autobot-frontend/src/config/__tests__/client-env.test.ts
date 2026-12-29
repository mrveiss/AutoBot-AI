// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/**
 * The build blanks every variable named like a server address (#16258).
 */
import { describe, it, expect } from 'vitest'
import { addressDefines } from '../../../../libs/autobot-ui/client-env'

const blanked = (env: Record<string, string>, keep: string[] = []) =>
  Object.keys(addressDefines(env, keep)).map((key) => key.replace('import.meta.env.', ''))

describe('addressDefines (#16258)', () => {
  it.each([
    'VITE_BACKEND_HOST',
    'VITE_BACKEND_HOST_DOCKER',
    'VITE_VM0_IP',
    'VITE_PLAYWRIGHT_VNC_URL',
    'VITE_WS_BASE_URL',
    'VITE_SOME_NEW_SERVICE_HOST',
    'VITE_AUTOBOT_PROXY_TARGET',
    'VITE_X_HOSTNAME',
    'VITE_X_IPV4',
    'VITE_X_IPV6',
    'VITE_X_ADDRESSES',
  ])('blanks %s', (name) => {
    expect(addressDefines({ [name]: 'service.example.com' }, [])).toEqual({
      [`import.meta.env.${name}`]: '""',
    })
  })

  it('blanks a secret whatever its value looks like', () => {
    expect(blanked({ VITE_SOME_PASSWORD: '/x', VITE_API_TOKEN: 'x' })).toEqual([
      'VITE_SOME_PASSWORD',
      'VITE_API_TOKEN',
    ])
  })

  it.each([
    'VITE_X_API_KEY',
    'VITE_X_APIKEY',
    'VITE_X_PRIVATE_KEY',
    'VITE_X_CREDENTIALS',
    'VITE_X_PASSWD',
  ])('blanks the secret %s', (name) => {
    expect(blanked({ [name]: 'x' })).toEqual([name])
  })

  it('leaves key bindings, ports and other plain settings', () => {
    const env = {
      VITE_SEARCH_KEY: 'k',
      VITE_SHORTCUT_KEY_BINDING: 'ctrl+k',
      VITE_DESKTOP_VNC_PORT: '6080',
      VITE_VNC_CLIENT_PATH: '/vnc.html',
      VITE_SKILL_APPROVAL_POLL_TIMEOUT_MS: '1000',
      VITE_SLM_INSTALL_METRICS_POLL_MS: '1000',
    }
    expect(blanked(env)).toEqual([])
  })

  it('leaves what names no address', () => {
    const env = {
      VITE_BACKEND_PORT: '8001',
      VITE_FEATURE_X: 'true',
      VITE_HTTP_PROTOCOL: 'http',
      HOST: 'build-box',
    }
    expect(blanked(env)).toEqual([])
  })

  it('blanks VITE_API_BASE_PATH only when it is an absolute URL', () => {
    expect(blanked({ VITE_API_BASE_PATH: 'https://api.example.com/v1' })).toEqual([
      'VITE_API_BASE_PATH',
    ])
    expect(blanked({ VITE_API_BASE_PATH: '//api.example.com' })).toEqual(['VITE_API_BASE_PATH'])
    expect(blanked({ VITE_API_BASE_PATH: '/api' })).toEqual([])
    expect(blanked({ VITE_API_BASE_PATH: 'api' })).toEqual([])
  })

  it('keeps the named variables and same-origin paths', () => {
    const env = {
      VITE_API_BASE_URL: 'https://api.example.com',
      VITE_API_URL: '/slm',
      VITE_WS_URL: '//other.example.com',
    }
    expect(blanked(env, ['VITE_API_BASE_URL'])).toEqual(['VITE_WS_URL'])
  })
})
