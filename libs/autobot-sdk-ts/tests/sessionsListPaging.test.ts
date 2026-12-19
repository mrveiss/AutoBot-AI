// Copyright 2025-2026 mrveiss
// SPDX-License-Identifier: Apache-2.0
// AutoBot - AI-Powered Automation Platform
// Author: mrveiss
/**
 * #23227 AC1 -- `sessions.list` takes optional `page` / `perPage` and puts
 * `page` / `per_page` on the wire only when they are given (the route's
 * paging is opt-in: neither key means the whole list). Mocks `global.fetch`
 * like `apiPrefix.test.ts` and reads the query string `fetch` received.
 */

import { jest } from "@jest/globals";
import { AutoBot } from "../src/index.js";

interface FakeFetchResponse {
  ok: boolean;
  status: number;
  statusText: string;
  json: () => Promise<Record<string, unknown>>;
}

describe("sessions.list paging parameters (#23227)", () => {
  let fetchMock: ReturnType<typeof jest.fn<(...args: unknown[]) => Promise<FakeFetchResponse>>>;
  const originalFetch = global.fetch;

  beforeEach(() => {
    fetchMock = jest.fn<(...args: unknown[]) => Promise<FakeFetchResponse>>(async () => ({
      ok: true,
      status: 200,
      statusText: "OK",
      json: async () => ({}),
    }));
    global.fetch = fetchMock as unknown as typeof fetch;
  });

  afterEach(() => {
    global.fetch = originalFetch;
  });

  function sentQuery(): URLSearchParams {
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url] = fetchMock.mock.calls[0] as [string];
    return new URL(url).searchParams;
  }

  test("list(scope, teamId, 2, 50) sends page=2 and per_page=50", async () => {
    const bot = new AutoBot({ baseUrl: "http://localhost:8000" });
    await bot.sessions.list("team", "t1", 2, 50);
    const query = sentQuery();
    expect(query.get("page")).toBe("2");
    expect(query.get("per_page")).toBe("50");
    expect(query.get("scope")).toBe("team");
    expect(query.get("team_id")).toBe("t1");
  });

  test("list(undefined, undefined, 2) sends page=2 and no per_page key", async () => {
    const bot = new AutoBot({ baseUrl: "http://localhost:8000" });
    await bot.sessions.list(undefined, undefined, 2);
    const query = sentQuery();
    expect(query.get("page")).toBe("2");
    expect(query.has("per_page")).toBe(false);
  });

  test("list() sends neither paging key", async () => {
    const bot = new AutoBot({ baseUrl: "http://localhost:8000" });
    await bot.sessions.list();
    const query = sentQuery();
    expect(query.has("page")).toBe(false);
    expect(query.has("per_page")).toBe(false);
  });

  test("list(scope) sends neither paging key", async () => {
    const bot = new AutoBot({ baseUrl: "http://localhost:8000" });
    await bot.sessions.list("org");
    const query = sentQuery();
    expect(query.get("scope")).toBe("org");
    expect(query.has("page")).toBe(false);
    expect(query.has("per_page")).toBe(false);
  });
});
