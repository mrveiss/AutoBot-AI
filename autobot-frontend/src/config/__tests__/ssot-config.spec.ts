// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
/**
 * Unit Tests for SSOT Configuration Loader (TypeScript)
 * =======================================================
 *
 * Tests the Single Source of Truth configuration system to ensure:
 * 1. Configuration loads from Vite environment variables correctly
 * 2. Default values are used when env values are missing
 * 3. Computed properties (URLs) are generated correctly
 * 4. Type safety is maintained
 * 5. Singleton pattern works correctly
 *
 * Issue: #601 - SSOT Phase 1: Foundation
 * Related: #599 - SSOT Configuration System Epic
 *
 * AutoBot - AI-Powered Automation Platform
 * Copyright (c) 2025 mrveiss
 * Author: mrveiss
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { getEnvPositiveInt } from '@autobot/ui';
import {
  reloadConfig,
  runtimeHttpProto,
  getBackendUrl,
  getConfig,
  getServiceUrl,
  getVmIp,
  PORT_DEFAULTS,
} from '../ssot-config';
import { VNC_CLIENT_PATH } from '../vnc-client-path';

/**
 * Give each test a config built from no VITE_* variable, on a page it names.
 * `page()` moves to another protocol and rebuilds.
 */
function useCleanConfig() {
  const env = import.meta.env as Record<string, unknown>
  const realLocation = window.location
  let saved: Record<string, unknown> = {}

  const page = (protocol: 'http:' | 'https:') => {
    Object.defineProperty(window, 'location', {
      value: { protocol, hostname: 'page.example', host: 'page.example' },
      writable: true,
      configurable: true,
    })
    return reloadConfig()
  }

  beforeEach(() => {
    saved = {}
    for (const key of Object.keys(env).filter((k) => k.startsWith('VITE_'))) {
      saved[key] = env[key]
      delete env[key]
    }
    page('http:')
  })

  afterEach(() => {
    for (const key of Object.keys(env).filter((k) => k.startsWith('VITE_'))) delete env[key]
    Object.assign(env, saved)
    Object.defineProperty(window, 'location', { value: realLocation, writable: true, configurable: true })
    reloadConfig()
  })

  /** Rebuild the config with these variables set. */
  const withEnv = (values: Record<string, string>) => {
    Object.assign(env, values)
    return reloadConfig()
  }

  return { page, withEnv }
}

describe('SSOT Config sections', () => {
  const { page, withEnv } = useCleanConfig()

  it('puts every service host on the host the page came from, with no SLM host (#16258)', () => {
    expect(getConfig().vm).toEqual({
      main: 'page.example',
      frontend: 'page.example',
      npu: 'page.example',
      redis: 'page.example',
      aistack: 'page.example',
      browser: 'page.example',
      ollama: 'page.example',
      slm: '',
    })
  })

  it('takes each port from its default and lets the build variable replace it', () => {
    expect(getConfig().port).toEqual({ ...PORT_DEFAULTS })
    expect(withEnv({ VITE_BACKEND_PORT: '9000', VITE_FRONTEND_PORT: '9001' }).port).toMatchObject({
      backend: 9000,
      frontend: 9001,
      frontendServed: 9001,
      redis: PORT_DEFAULTS.redis,
    })
  })

  it('has every timeout in milliseconds, replaceable by the build', () => {
    expect(getConfig().timeout).toEqual({
      api: 60000,
      knowledge: 300000,
      retryAttempts: 3,
      retryDelay: 1000,
      websocket: 30000,
      circuitFailureThreshold: 3,
      circuitRecoveryMs: 30000,
    })
    expect(withEnv({ VITE_API_TIMEOUT: '5000' }).timeout.api).toBe(5000)
  })

  it('has desktop, terminal and playwright VNC targets with no password (#16299)', () => {
    const target = { host: 'page.example', port: PORT_DEFAULTS.vnc }
    expect(getConfig().vnc).toEqual({ desktop: target, terminal: target, playwright: target })
  })

  it('has the feature flags, off by default except RUM', () => {
    expect(getConfig().feature).toEqual({ debug: false, rum: true, cacheDisabled: false })
  })

  it('computes the VNC URL from the page host, the VNC port and the client path', () => {
    expect(getConfig().vncUrl).toBe(`http://page.example:${PORT_DEFAULTS.vnc}${VNC_CLIENT_PATH}`)
    expect(page('https:').vncUrl).toMatch(/^https:\/\/page\.example:/)
  })

  it('leaves the backend URL relative and builds the socket URL from the page', () => {
    expect(getConfig().backendUrl).toBe('')
    expect(getConfig().websocketUrl).toBe('ws://page.example/api/ws')
    expect(page('https:').websocketUrl).toBe('wss://page.example/api/ws')
  })
})

describe('SSOT Config Helper Functions', () => {
  const { withEnv } = useCleanConfig()

  describe('string env reading', () => {
    it('should return the default value when the variable is undefined or empty', () => {
      expect(getConfig().deploymentMode).toBe('distributed')
      expect(withEnv({ VITE_DEPLOYMENT_MODE: '' }).deploymentMode).toBe('distributed')
    })

    it('should return the env value when present', () => {
      expect(withEnv({ VITE_DEPLOYMENT_MODE: 'single' }).deploymentMode).toBe('single')
    })
  })

  describe('numeric env reading (#20135)', () => {
    it('should return default value when env is undefined', () => {
      expect(getEnvPositiveInt({}, 'VITE_MISSING_PORT', 8001)).toBe(8001);
    });

    it('should parse numeric string correctly', () => {
      expect(getEnvPositiveInt({ VITE_BACKEND_PORT: '9000' }, 'VITE_BACKEND_PORT', 8001)).toBe(9000);
    });

    it('should return default for invalid number', () => {
      expect(getEnvPositiveInt({ VITE_INVALID_PORT: 'not-a-number' }, 'VITE_INVALID_PORT', 8001)).toBe(8001);
    });

    it('should return default for a zero or negative port', () => {
      expect(getEnvPositiveInt({ VITE_BACKEND_PORT: '0' }, 'VITE_BACKEND_PORT', 8001)).toBe(8001);
      expect(getEnvPositiveInt({ VITE_BACKEND_PORT: '-1' }, 'VITE_BACKEND_PORT', 8001)).toBe(8001);
    });
  });

  describe('boolean env reading', () => {
    it('should return the default value when the variable is undefined', () => {
      expect(getConfig().feature.rum).toBe(true)
      expect(getConfig().feature.debug).toBe(false)
    })

    it.each(['true', '1', 'yes', 'TRUE'])('should read "%s" as true', (value) => {
      expect(withEnv({ VITE_ENABLE_DEBUG: value }).feature.debug).toBe(true)
    })

    it('should read "false" as false', () => {
      expect(withEnv({ VITE_ENABLE_RUM: 'false' }).feature.rum).toBe(false)
    })
  })
})

// =============================================================================
// Issue #6837: runtimeHttpProto() protocol detection tests
// =============================================================================

describe('SSOT Config runtimeHttpProto() — protocol detection', () => {
  // Getters read window.location.protocol on every access, so we override it
  // before reloadConfig() forces a fresh buildConfig() call.
  let originalLocation: Location;

  beforeEach(() => {
    originalLocation = window.location;
  });

  afterEach(() => {
    // Restore original location so other tests are not affected
    Object.defineProperty(window, 'location', {
      value: originalLocation,
      writable: true,
      configurable: true,
    });
  });

  const setProtocol = (protocol: 'https:' | 'http:') => {
    Object.defineProperty(window, 'location', {
      value: { ...window.location, protocol, hostname: 'test-host.example.com', host: 'test-host.example.com' },
      writable: true,
      configurable: true,
    });
  };

  describe('when window.location.protocol === "https:"', () => {
    it('backendUrl is same-origin (proxy mode), never an absolute host:port (#19821)', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.backendUrl).toBe(''); // no VITE_API_BASE_URL here: same-origin, nothing absolute
    });

    it('frontendUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.frontendUrl).toMatch(/^https:\/\//);
    });

    it('ollamaUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.ollamaUrl).toMatch(/^https:\/\//);
    });

    it('aistackUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.aistackUrl).toMatch(/^https:\/\//);
    });

    it('npuWorkerUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.npuWorkerUrl).toMatch(/^https:\/\//);
    });

    it('browserServiceUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.browserServiceUrl).toMatch(/^https:\/\//);
    });

    it('vncUrl starts with https://', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect(cfg.vncUrl).toMatch(/^https:\/\//);
    });

    it('slm URLs are the same-origin /slm path, whatever host a build names (#16258)', () => {
      setProtocol('https:');
      const originalEnv = import.meta.env.VITE_SLM_HOST;
      import.meta.env.VITE_SLM_HOST = 'slm.example.com';
      const cfg = reloadConfig();
      import.meta.env.VITE_SLM_HOST = originalEnv;
      expect([cfg.slmUrl, cfg.slmAdminUrl, cfg.vm.main]).toEqual(['/slm', '/slm', 'test-host.example.com']);
    });

    it('builds no Redis URL: a browser never dials Redis (#19232)', () => {
      setProtocol('https:');
      const cfg = reloadConfig();
      expect('redisUrl' in cfg).toBe(false);
      expect(getServiceUrl('redis')).toBeUndefined();
    });
  });

  describe('when window.location.protocol === "http:"', () => {
    it('websocketUrl follows the page protocol and host (#19821)', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.websocketUrl).toBe('ws://test-host.example.com/api/ws');
    });

    it('frontendUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.frontendUrl).toMatch(/^http:\/\//);
    });

    it('ollamaUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.ollamaUrl).toMatch(/^http:\/\//);
    });

    it('aistackUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.aistackUrl).toMatch(/^http:\/\//);
    });

    it('npuWorkerUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.npuWorkerUrl).toMatch(/^http:\/\//);
    });

    it('browserServiceUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.browserServiceUrl).toMatch(/^http:\/\//);
    });

    it('vncUrl starts with http://', () => {
      setProtocol('http:');
      const cfg = reloadConfig();
      expect(cfg.vncUrl).toMatch(/^http:\/\//);
    });
  });
});

// =============================================================================
// Issue #6809: runtimeHttpProto() direct unit tests
// =============================================================================

describe('runtimeHttpProto', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('returns "https" when window.location.protocol is "https:"', () => {
    vi.stubGlobal('window', { location: { protocol: 'https:', host: 'example.com' } });
    expect(runtimeHttpProto()).toBe('https');
  });

  it('returns "http" when window.location.protocol is "http:"', () => {
    vi.stubGlobal('window', { location: { protocol: 'http:', host: 'example.com' } });
    expect(runtimeHttpProto()).toBe('http');
  });

  it('falls back to VITE_HTTP_PROTOCOL env var in SSR (no window)', () => {
    vi.stubGlobal('window', undefined);
    expect(runtimeHttpProto()).toBe('http'); // default from getEnv fallback
  });
});

describe('SSOT Config Service Lookup', () => {
  useCleanConfig()

  it('should look up service URLs by name, whatever the case', () => {
    expect(getServiceUrl('ollama')).toBe(`http://page.example:${PORT_DEFAULTS.ollama}`)
    expect(getServiceUrl('OLLAMA')).toBe(getServiceUrl('ollama'))
    expect(getServiceUrl('slm')).toBe('/slm')
    expect(getServiceUrl('unknown')).toBeUndefined()
  })

  it('should look up VM hosts by name', () => {
    expect(getVmIp('main')).toBe('page.example')
    expect(getVmIp('Redis')).toBe('page.example')
    expect(getVmIp('unknown')).toBeUndefined()
  })
})


// =============================================================================
// Issue #12339: getBackendUrl() defaults to proxy-mode so a baked backend host
// does not compose an absolute origin that CSP `connect-src 'self'` blocks.
// =============================================================================

describe('getBackendUrl() — proxy-mode default (#12339)', () => {
  // getBackendUrl() reads import.meta.env directly, so we mutate/restore keys.
  const ENV_KEYS = ['VITE_API_BASE_URL', 'VITE_API_URL', 'VITE_BACKEND_HOST', 'VITE_BACKEND_PORT'] as const;
  let saved: Record<string, unknown>;

  beforeEach(() => {
    saved = {};
    for (const k of ENV_KEYS) {
      saved[k] = (import.meta.env as Record<string, unknown>)[k];
      delete (import.meta.env as Record<string, unknown>)[k];
    }
  });

  afterEach(() => {
    for (const k of ENV_KEYS) {
      if (saved[k] === undefined) {
        delete (import.meta.env as Record<string, unknown>)[k];
      } else {
        (import.meta.env as Record<string, unknown>)[k] = saved[k];
      }
    }
  });

  it('returns "" (proxy mode) when a baked VITE_BACKEND_HOST + VITE_BACKEND_PORT is set but no VITE_API_BASE_URL', () => {
    (import.meta.env as Record<string, unknown>).VITE_BACKEND_HOST = '10.0.0.42';
    (import.meta.env as Record<string, unknown>).VITE_BACKEND_PORT = '8443';
    expect(getBackendUrl()).toBe('');
  });

  it('returns the explicit VITE_API_BASE_URL unchanged (cross-origin override preserved)', () => {
    (import.meta.env as Record<string, unknown>).VITE_API_BASE_URL = 'https://api.example.com';
    // Even with a baked host present, the explicit base URL wins.
    (import.meta.env as Record<string, unknown>).VITE_BACKEND_HOST = '10.0.0.42';
    (import.meta.env as Record<string, unknown>).VITE_BACKEND_PORT = '8443';
    expect(getBackendUrl()).toBe('https://api.example.com');
  });

  it('returns the legacy VITE_API_URL unchanged when set (override alias)', () => {
    (import.meta.env as Record<string, unknown>).VITE_API_URL = 'https://legacy.example.com';
    expect(getBackendUrl()).toBe('https://legacy.example.com');
  });

  it('returns "" (proxy mode) when neither host nor base URL is set', () => {
    expect(getBackendUrl()).toBe('');
  });
});

describe('liveEventsUrl (#14822)', () => {
  it('points at the channel socket, not the legacy broadcast endpoint', () => {
    // The migration is only real if the canonical getter actually resolves to
    // /api/ws/live — the deprecated websocketUrl still ends at /api/ws.
    expect(getConfig().liveEventsUrl.endsWith('/api/ws/live')).toBe(true);
  });

  it('stays exactly websocketUrl plus /live', () => {
    // liveEventsUrl duplicates websocketUrl's host/protocol resolution rather
    // than reading `this` (a getter on a contextually-typed object literal makes
    // `this` awkward to type). Duplication is only safe while the two agree, so
    // this is the assertion that keeps them from drifting apart.
    const config = getConfig();
    expect(config.liveEventsUrl).toBe(`${config.websocketUrl}/live`);
  });

  it('uses the same ws/wss scheme as websocketUrl', () => {
    const config = getConfig();
    const scheme = (url: string) => url.split('://')[0];
    expect(scheme(config.liveEventsUrl)).toBe(scheme(config.websocketUrl));
  });

  describe('under https', () => {
    const realLocation = window.location;

    afterEach(() => {
      Object.defineProperty(window, 'location', { value: realLocation, writable: true });
      reloadConfig();
    });

    it('upgrades to wss and uses the page host', () => {
      // The https branch is unreachable under the default jsdom origin, so it
      // needs an explicit stub — otherwise a mixed-content bug (ws:// on an
      // https page, which browsers block outright) would ship untested.
      Object.defineProperty(window, 'location', {
        value: { protocol: 'https:', host: 'autobot.example' },
        writable: true,
      });
      reloadConfig();

      expect(getConfig().liveEventsUrl).toBe('wss://autobot.example/api/ws/live');
    });

    it('still equals websocketUrl plus /live under https', () => {
      Object.defineProperty(window, 'location', {
        value: { protocol: 'https:', host: 'autobot.example' },
        writable: true,
      });
      reloadConfig();

      const config = getConfig();
      expect(config.liveEventsUrl).toBe(`${config.websocketUrl}/live`);
    });
  });
});
