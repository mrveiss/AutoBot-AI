// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { readFile } from "node:fs/promises";

import { makeDiagnostic } from "../diagnostic.mjs";
import { relPath } from "../kit.mjs";

/**
 * Reads one line at a time: a call whose path is built elsewhere, or split over lines, is not seen. It finds the API
 * modules, the paths and the helpers by name, so a new module for the secrets API has to be added here.
 */
export const RULE_ID = "fe-secrets-one-home";
export const ISSUE = "#21909";
//: `block`: the count is zero, so any hit is a new secrets surface.
export const SEVERITY = "block";
export const TARGETS = ["autobot-frontend/src", "autobot-slm-frontend/src"];
export const DESCRIPTION =
  "a file outside the Secrets page calls the secrets list, create, update or delete API -- /secrets is the one place secrets are managed (the SLM has its own secrets page for its own vault)";
export const FIX_HINT =
  "Link to the matching section of /secrets (autobot-frontend/src/utils/secretsDeepLink.ts lists them), or in the SLM use SecretsHomeLink. " +
  "A package with secrets of its own adds a section to the page (utils/secretsSections.ts) and lists it in HOMES. " +
  "A screen that only lets the user pick a stored secret may read names: add it to READERS in this rule with its reason";

//: The Secrets page of each app: its components, and the modules that hold their API calls. A trailing slash is a folder.
export const HOMES = [
  "autobot-frontend/src/components/secrets/",
  "autobot-frontend/src/components/security/SecretsManager.vue",
  // The section Company OS adds to the page, and its API calls.
  "autobot-frontend/src/components/llc/CompanySecrets.vue",
  "autobot-frontend/src/composables/llc/useCompanySecretsApi.ts",
  "autobot-frontend/src/composables/security/useSecretWrites.ts",
  "autobot-frontend/src/composables/security/useSecretsInfraApi.ts",
  "autobot-frontend/src/utils/SecretsApiClient.ts",
  "autobot-slm-frontend/src/composables/useSecretsApi.ts",
  "autobot-slm-frontend/src/composables/useSlmApi.ts",
  "autobot-slm-frontend/src/views/settings/admin/SecretsSettings.vue",
  // The documented first-run exception (#22630): the setup wizard stores one key before the SLM has a page to link to.
  "autobot-slm-frontend/src/views/SetupWizardView.vue",
];

//: Files that read names only, each with what for. A call that writes is still a hit in them.
export const READERS = {
  "autobot-frontend/src/components/settings/ApiKeySetupWizard.vue": "shows which required keys are stored; links to /secrets",
  "autobot-frontend/src/components/ui/HostSelectionDialog.vue": "offers the stored hosts; links to /secrets",
  "autobot-frontend/src/composables/analytics/useSourceRegistry.ts": "offers the stored credentials for a code source",
  "autobot-frontend/src/views/llc/ProjectBrowserView.vue": "offers the stored credentials for a repository link",
  "autobot-slm-frontend/src/components/common/SecretsHomeLink.vue": "says whether a key is stored; links to the SLM's secrets page",
  "autobot-slm-frontend/src/composables/useWizardSecretStatus.ts": "says whether the setup wizard's key is stored",
};

//: Giving a secret to the members of a chat session: the dialog is in a home folder, these carry its call.
export const SHARE_FILES = ["autobot-frontend/src/composables/useSessionCollaboration.ts", "autobot-frontend/src/services/api.ts"];
const SHARE_CALL = /\bshareSecretWithSession\b/;

const API_MODULE = /(?:from\s+|import\(\s*)['"][^'"]*\/(?:SecretsApiClient|useCompanySecretsApi|useSecretWrites|useSecretsInfraApi|useSecretsApi)['"]/;
const WRITE_MODULE = /(?:from\s+|import\(\s*)['"][^'"]*\/(?:useCompanySecretsApi|useSecretWrites|useSecretsInfraApi)['"]/;
//: The path as either app spells it; `/secrets` followed by a letter or a dash is another route (`/secrets-usage`).
const API_PATH = /(?:\/api(?:\/v\d+)?(?:\/llc)?|getApiBase\(\)\})\/secrets(?![\w-])/;
//: The SLM client takes paths without the `/api` prefix; a link is not a call, so the call must be on the line.
const SLM_CALL = /\.(?:get|post|put|patch|delete)(?:<[^(]*>)?\(\s*['"`]\/secrets(?![\w-])/;
const SLM_HELPER = /\b(?:upsertSecret|listSecrets|deleteSecret|getSecretValue)\b/;
const WRITE_CALL =
  /\b(?:create|update|delete|apply|transfer)\w*Secrets?\b|\bupsertSecret\b|(?:\.(?:post|put|patch|delete)(?:<[^(]*>)?\(|\.call\(\s*['"](?:post|put|patch|delete)['"]).*\/secrets(?![\w-])/i;

//: `fetch('/api/secrets/', { method: 'POST' })` on one line; the default of a call without a method is a read.
const WRITE_METHOD = /\bmethod\s*:\s*['"`](?:post|put|patch|delete)\b/i;

const WAIVER = /canonical:\s*ignore\s+fe-secrets-one-home\b/;
const COMMENT_LINE = /^\s*(?:\*|\/\/|\/\*|<!--)/;
//: Tests and stories fake the calls; the generated types name every path.
const NOT_READ = /(?:\.(?:test|spec|stories)\.[cm]?[jt]s$|\/__tests__\/|\/types\/generated\/)/;

const isHome = (rel) => HOMES.some((home) => (home.endsWith("/") ? rel.startsWith(home) : rel === home));

/** Whether `line`, in the file at `rel`, reaches the secrets API in a way that file may not. */
export function reachesSecrets(line, rel) {
  if (rel in READERS) return WRITE_MODULE.test(line) || WRITE_CALL.test(line) || (API_PATH.test(line) && WRITE_METHOD.test(line));
  const slm = rel.startsWith("autobot-slm-frontend/") && (SLM_CALL.test(line) || SLM_HELPER.test(line));
  if (SHARE_CALL.test(line) && !SHARE_FILES.includes(rel)) return true;
  return slm || API_MODULE.test(line) || API_PATH.test(line);
}

export async function check(filePath) {
  const rel = relPath(filePath);
  if (NOT_READ.test(rel) || isHome(rel)) return [];
  // A read that throws is rethrown (main().catch exits 2), so a run can't pass without having read the file.
  const lines = (await readFile(filePath, "utf-8")).split(/\r?\n/);
  return lines.flatMap((line, idx) =>
    reachesSecrets(line, rel) && !COMMENT_LINE.test(line) && !WAIVER.test(line)
      ? [
          makeDiagnostic({
            ruleId: RULE_ID,
            issue: ISSUE,
            severity: SEVERITY,
            file: filePath,
            line: idx + 1,
            col: 0,
            message: "secrets are managed on the Secrets page only -- link there instead of calling the secrets API here",
            snippet: line.trim().slice(0, 120),
            fixHint: FIX_HINT,
          }),
        ]
      : [],
  );
}
