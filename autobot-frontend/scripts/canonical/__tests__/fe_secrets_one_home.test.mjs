// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
import { execSync } from "node:child_process";
import { existsSync, readFileSync } from "node:fs";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { describe, expect, it } from "vitest";

import { repoRoot, ruleAppliesTo } from "../registry.mjs";
import * as rule from "../rules/fe_secrets_one_home.mjs";

const MAIN = "autobot-frontend/src/views/NewView.vue";
const SLM = "autobot-slm-frontend/src/views/NewView.vue";
const READER = "autobot-frontend/src/views/llc/ProjectBrowserView.vue";

async function scratch(name, lines) {
  const file = join(await mkdtemp(join(tmpdir(), "secrets-home-")), name);
  await writeFile(file, lines.join("\n"), "utf-8");
  return file;
}

describe("fe-secrets-one-home (#21909)", () => {
  it("TRIPS on every way the main app reaches the secrets API", () => {
    for (const line of [
      "import { secretsApiClient } from '@/utils/SecretsApiClient'",
      "import { useCompanySecretsApi } from '@/composables/llc/useCompanySecretsApi'",
      "const { secretsApiClient } = await import('@/utils/SecretsApiClient')",
      "import { useSecretWrites } from './security/useSecretWrites'",
      "const r = await api.get<Row[]>(`/api/llc/secrets/${id}`)",
      "await api.post('/api/secrets/', body)",
      "await api.get('/api/v2/secrets')",
      "await this.apiClient.delete(`${getApiBase()}/secrets/${id}`)",
    ]) {
      expect(rule.reachesSecrets(line, MAIN), line).toBe(true);
    }
  });

  it("TRIPS on every way the SLM reaches its vault", () => {
    for (const line of [
      "import { useSecretsApi } from '@/composables/useSecretsApi'",
      "await client.post('/secrets', { key, value })",
      "const rows = await slmApiClient.get<SecretResponse[]>('/secrets')",
      "await upsertSecret('k', v)",
      "await deleteSecret('k')",
      "const { value } = await api.getSecretValue('k')",
    ]) {
      expect(rule.reachesSecrets(line, SLM), line).toBe(true);
    }
  });

  it("lets only the files of a chat session give a secret to its members", () => {
    const call = "await api.shareSecretWithSession(sessionId, secretId)";
    expect(rule.reachesSecrets(call, MAIN)).toBe(true);
    for (const path of rule.SHARE_FILES) expect(rule.reachesSecrets(call, path), path).toBe(false);
  });

  it("PASSES a link to the page and routes that only share the word", () => {
    for (const line of [
      "<router-link to=\"/secrets\">",
      "window.location.href = '/secrets?type=infrastructure_host'",
      "{ to: '/secrets', labelKey: 'nav.secrets' }",
      "apiClient.get('/api/templates/templates/secrets-usage')",
      "apiClient.get('/api/secrets-health')",
      "return this.post(`${getApiBase()}/sessions/${sessionId}/secrets/share`, {})",
    ]) {
      expect(rule.reachesSecrets(line, MAIN), line).toBe(false);
    }
  });

  it("a listed reader may read names but not write", () => {
    expect(rule.reachesSecrets("const r = await secretsApiClient.getSecrets({})", READER)).toBe(false);
    expect(rule.reachesSecrets("await fetch('/api/secrets/', { method: 'GET' })", READER)).toBe(false);
    expect(rule.reachesSecrets("import { secretsApiClient } from '@/utils/SecretsApiClient'", READER)).toBe(false);
    for (const line of [
      "await secretsApiClient.createSecret(data)",
      "await secretsApiClient.updateSecret(id, data)",
      "await secretsApiClient.deleteSecret(id)",
      "await secretsApiClient.transferSecrets(data)",
      "await apiClient.call('post', '/api/secrets/', data)",
      "await api.put(`/api/secrets/${id}`, data)",
      "import { useSecretWrites } from '@/composables/security/useSecretWrites'",
      "const { deleteSecret } = secretsApiClient",
      "await createSecret(data)",
      "await secretsApiClient.deleteChatSecrets(chatId)",
      "await fetch('/api/secrets/', { method: 'POST', body })",
    ]) {
      expect(rule.reachesSecrets(line, READER), line).toBe(true);
    }
  });

  it("reports the line, and skips comments, waived lines, tests and generated types", async () => {
    const call = "await api.get('/api/secrets/')";
    const file = await scratch("a.ts", ["const a = 1", call, `// ${call}`, `${call} // canonical: ignore fe-secrets-one-home`]);
    expect((await rule.check(file)).map((d) => [d.line, d.severity])).toEqual([[2, "block"]]);
    expect(await rule.check(await scratch("a.test.ts", [call]))).toEqual([]);
    expect(await rule.check(await scratch("a.stories.ts", [call]))).toEqual([]);
  });

  it("every listed file exists, and a listed reader still reads", () => {
    for (const path of [...rule.HOMES, ...rule.SHARE_FILES]) expect(existsSync(join(repoRoot(), path)), path).toBe(true);
    for (const path of Object.keys(rule.READERS)) {
      expect(readFileSync(join(repoRoot(), path), "utf-8"), path).toMatch(/secretsApiClient|\/api\/secrets|listSecrets/);
    }
  });

  it("no file outside the two secrets pages reaches the secrets API", async () => {
    const files = execSync("git ls-files autobot-frontend/src autobot-slm-frontend/src", { cwd: repoRoot(), maxBuffer: 1 << 26 })
      .toString()
      .trim()
      .split("\n")
      .filter((f) => ruleAppliesTo(rule, f));
    // Control: the sweep read a real tree, so "no findings" is not "read nothing".
    expect(files.length).toBeGreaterThan(500);
    const found = [];
    for (const f of files) found.push(...(await rule.check(join(repoRoot(), f))));
    expect(found.map((d) => `${d.file}:${d.line} ${d.snippet}`)).toEqual([]);
  }, 60_000);
});
