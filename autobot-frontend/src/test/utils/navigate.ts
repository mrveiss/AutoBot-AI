// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// vitest-setup replaces window.location with a plain object, so history.pushState does not move its pathname.
// `navigateTo` sets the pathname the surface rule reads (utils/orgContext isCompanySurface, chatSurfaceSession).
export function navigateTo(path: string): void {
  window.location.pathname = path
}
