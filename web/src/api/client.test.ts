import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ask, type Failure, type Result, readIdentity, readReadiness } from "./client";
import { PROBLEM_CODES } from "./types";

const KEY = "test-key";
const IDENTITY = { key_id: "0a1b2c3d", client: "web", role: "viewer" };
const ANSWER = {
  answer: "Yes.",
  abstained: false,
  citations: [],
  role: "viewer",
  model: "claude-haiku-5-5",
  prompt_version: "v1",
  language: "en",
  cost_usd: 0.001,
  input_tokens: null,
  output_tokens: null,
  retrieval_ms: 10,
  generation_ms: null,
  degraded: false,
  cached: true,
  request_id: "request",
};
const CHECKS = { qdrant: true, index: true, model: true, ledger: true, keys: true };

const fetchMock = vi.fn<typeof fetch>();

beforeEach(() => {
  fetchMock.mockReset();
  vi.stubGlobal("fetch", fetchMock);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.useRealTimers();
});

function reply(status: number, body: unknown, headers: Record<string, string> = {}) {
  const content = typeof body === "string" ? body : JSON.stringify(body);
  fetchMock.mockResolvedValueOnce(new Response(content, { status, headers }));
}

function problem(status: number, code: string) {
  return { type: "about:blank", title: "Title", status, code, request_id: "request" };
}

function failure(result: Result<unknown>): Failure {
  if (result.ok) throw new Error("the request did not fail");
  return result.failure;
}

test("a question sends only the contract, with the key in its header", async () => {
  reply(200, ANSWER);
  reply(200, ANSWER);

  const result = await ask(KEY, { question: "Why?" });
  await ask(KEY, { question: "Why?", as_of_date: "2026-06-01" });

  expect(result).toEqual({ ok: true, value: ANSWER });
  const [path, options] = fetchMock.mock.calls[0] ?? [];
  expect(path).toBe("/v1/query");
  expect(options).toMatchObject({
    method: "POST",
    body: '{"question":"Why?"}',
    credentials: "omit",
  });
  expect(options?.headers).toEqual({
    Authorization: `Bearer ${KEY}`,
    "Content-Type": "application/json",
  });
  expect(fetchMock.mock.calls[1]?.[1]?.body).toBe('{"question":"Why?","as_of_date":"2026-06-01"}');
});

test("the identity of a key is read without a body", async () => {
  reply(200, IDENTITY);

  expect(await readIdentity(KEY)).toEqual({ ok: true, value: IDENTITY });

  const [path, options] = fetchMock.mock.calls[0] ?? [];
  expect([path, options?.method, options?.body]).toEqual(["/v1/me", "GET", undefined]);
  expect(options?.headers).toEqual({ Authorization: `Bearer ${KEY}` });
});

test.each(PROBLEM_CODES)("the problem %s keeps its code and request", async (code) => {
  reply(503, problem(503, code));

  expect(failure(await readIdentity(KEY))).toEqual({
    reason: code,
    requestId: "request",
    retryAfterSeconds: null,
    mayBeBilled: false,
  });
});

test.each([
  ["an unknown code", 503, problem(503, "new_code")],
  ["another JSON", 500, { detail: "secret" }],
  ["a null", 500, "null"],
  ["a text", 400, "Invalid HTTP request received."],
])("%s is an unexpected failure without its text", async (_, status, body) => {
  reply(status, body);

  const found = failure(await readIdentity(KEY));

  expect(found.reason).toBe("unexpected");
  expect(JSON.stringify(found)).not.toContain("secret");
});

test("an unknown code keeps the ID of the request", async () => {
  reply(503, problem(503, "new_code"));

  expect(failure(await readIdentity(KEY)).requestId).toBe("request");
});

test.each([
  ["12", 12],
  ["1", 1],
  ["0", null],
  ["-3", null],
  ["1.5", null],
  ["Wed, 21 Oct 2026 07:28:00 GMT", null],
])("the header Retry-After %s is %s seconds", async (value, expected) => {
  reply(429, problem(429, "rate_limited"), { "Retry-After": value });

  expect(failure(await readIdentity(KEY)).retryAfterSeconds).toBe(expected);
});

test.each([
  ["a missing field", { ...ANSWER, answer: undefined }],
  ["a wrong type", { ...ANSWER, cost_usd: "1" }],
  ["an unknown role", { ...ANSWER, role: "root" }],
  ["an invalid citation", { ...ANSWER, citations: [{}] }],
  ["a text", "<html>"],
])("a 200 with %s is an unexpected failure that can be billed", async (_, body) => {
  reply(200, body);

  expect(failure(await ask(KEY, { question: "Why?" }))).toMatchObject({
    reason: "unexpected",
    mayBeBilled: true,
  });
});

test("an invalid 200 keeps the ID of the request", async () => {
  reply(200, { ...ANSWER, model: 1 });

  expect(failure(await ask(KEY, { question: "Why?" })).requestId).toBe("request");
});

test.each<[number, string, boolean]>([
  [500, "internal_error", true],
  [502, "generation_failed", true],
  [503, "ledger_unavailable", true],
  [503, "overloaded", false],
  [503, "circuit_open", false],
  [503, "budget_exhausted", false],
  [503, "index_unavailable", false],
  [429, "rate_limited", false],
  [422, "invalid_request", false],
  [401, "unauthorized", false],
])("a question with %i %s can be billed: %s", async (status, code, billed) => {
  reply(status, problem(status, code));
  reply(status, problem(status, code));

  expect(failure(await ask(KEY, { question: "Why?" })).mayBeBilled).toBe(billed);
  expect(failure(await readIdentity(KEY)).mayBeBilled).toBe(false);
});

test("a network failure is never repeated, and only a question can be billed", async () => {
  fetchMock.mockRejectedValue(new TypeError("Failed to fetch"));

  const question = failure(await ask(KEY, { question: "Why?" }));
  const identity = failure(await readIdentity(KEY));

  expect([question.reason, question.mayBeBilled]).toEqual(["network", true]);
  expect([identity.reason, identity.mayBeBilled]).toEqual(["network", false]);
  expect(fetchMock).toHaveBeenCalledTimes(2);
});

test("the readiness has the names of the failed checks", async () => {
  reply(200, { ready: true, checks: CHECKS });
  reply(503, { ready: false, checks: { ...CHECKS, qdrant: false, index: false } });

  expect(await readReadiness()).toEqual({ state: "ready" });
  expect(await readReadiness()).toEqual({ state: "not_ready", failed: ["qdrant", "index"] });
  reply(503, { ready: true, checks: CHECKS });
  expect(await readReadiness()).toEqual({ state: "not_ready", failed: [] });
  expect(fetchMock.mock.calls[0]?.[0]).toBe("/ready");
  expect(fetchMock.mock.calls[0]?.[1]?.headers).toEqual({});
});

test.each([
  ["a problem", 500, problem(500, "internal_error")],
  ["a partial body", 503, { ready: false, checks: {} }],
  ["another status", 404, { ready: true, checks: CHECKS }],
  ["a text", 200, "ok"],
])("%s means that the service is unreachable", async (_, status, body) => {
  reply(status, body);

  expect(await readReadiness()).toEqual({ state: "unreachable" });
});

test("a readiness request without an answer ends after 10 seconds", async () => {
  vi.useFakeTimers();
  fetchMock.mockImplementation(
    (_, options) =>
      new Promise((_resolve, reject) => {
        options?.signal?.addEventListener("abort", () => reject(new Error("aborted")));
      }),
  );
  const finished = vi.fn();
  const pending = readReadiness().then(finished);

  await vi.advanceTimersByTimeAsync(9_999);
  expect(finished).not.toHaveBeenCalled();
  await vi.advanceTimersByTimeAsync(1);
  await pending;

  expect(finished).toHaveBeenCalledWith({ state: "unreachable" });
});
