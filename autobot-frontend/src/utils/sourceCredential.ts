// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss

/** A repository's credential is checked before it is stored on a code source (#24471). */

import { isHttpError } from '@autobot/ui'

/** The backend's `detail.code` when it refuses a source's credential (`SOURCE_CREDENTIAL_REFUSED_CODE`). */
const SOURCE_CREDENTIAL_REFUSED_CODE = 'source_credential_refused'

/** Whether a listed credential is of the kind a clone uses. */
export function isCloneCredential(secret: { type?: string }): boolean {
  return secret.type === 'token' || secret.type === 'api_key'
}

export function isCredentialRefusal(error: unknown): boolean {
  return isHttpError(error) && error.code === SOURCE_CREDENTIAL_REFUSED_CODE
}
