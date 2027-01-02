// The only module that sends requests. It never repeats one: a question can be paid twice.

import {
  type Answer,
  type CheckName,
  IDENTITY,
  type Identity,
  matches,
  PROBLEM,
  type ProblemCode,
  QUERY_RESPONSE,
  type QueryRequest,
  READINESS,
} from "./types";

const READINESS_TIMEOUT_MS = 10_000;

/** Why a request failed. It never has the text of the server. */
export type Failure = {
  reason: ProblemCode | "unexpected" | "network";
  requestId: string | null;
  retryAfterSeconds: number | null;
  mayBeBilled: boolean;
};

export type Result<T> = { ok: true; value: T } | { ok: false; failure: Failure };

export type ServiceStatus =
  { state: "ready" } | { state: "not_ready"; failed: CheckName[] } | { state: "unreachable" };

const isIdentity = (value: unknown): value is Identity => matches(IDENTITY, value);
const isAnswer = (value: unknown): value is Answer => matches(QUERY_RESPONSE, value);

/** Return the identity of a key. It is free. */
export function readIdentity(key: string): Promise<Result<Identity>> {
  return send("/v1/me", key, isIdentity);
}

/** Send a question, which can cost money. */
export async function ask(key: string, request: QueryRequest): Promise<Result<Answer>> {
  return send("/v1/query", key, isAnswer, request);
}

/** Tell whether the service can answer questions. */
export async function readReadiness(): Promise<ServiceStatus> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), READINESS_TIMEOUT_MS);
  try {
    const response = await request("/ready", {}, { signal: controller.signal });
    const body: unknown = await response.json();
    if (![200, 503].includes(response.status) || !matches(READINESS, body)) {
      return { state: "unreachable" };
    }
    const names = Object.keys(body.checks) as CheckName[];
    return response.status === 200 && body.ready
      ? { state: "ready" }
      : { state: "not_ready", failed: names.filter((name) => !body.checks[name]) };
  } catch {
    return { state: "unreachable" };
  } finally {
    clearTimeout(timer);
  }
}

async function send<T>(
  path: string,
  key: string,
  isExpected: (value: unknown) => value is T,
  body?: QueryRequest,
): Promise<Result<T>> {
  const isQuestion = body !== undefined;
  const headers: Record<string, string> = { Authorization: `Bearer ${key}` };
  if (isQuestion) headers["Content-Type"] = "application/json";
  let response: Response;
  try {
    response = await request(
      path,
      headers,
      isQuestion ? { method: "POST", body: JSON.stringify(body) } : {},
    );
  } catch {
    return fail({ reason: "network", mayBeBilled: isQuestion });
  }
  const content: unknown = await response.json().catch(() => undefined);
  if (response.ok) {
    if (isExpected(content)) return { ok: true, value: content };
    return fail({
      reason: "unexpected",
      requestId: readRequestId(content),
      mayBeBilled: isQuestion,
    });
  }
  const reason = matches(PROBLEM, content) ? content.code : "unexpected";
  // The service writes its ledger after the answer, so that failure can also be a paid call.
  const billable = [500, 502].includes(response.status) || reason === "ledger_unavailable";
  return fail({
    reason,
    requestId: readRequestId(content),
    retryAfterSeconds: readRetryAfter(response.headers),
    mayBeBilled: isQuestion && billable,
  });
}

function request(
  path: string,
  headers: Record<string, string>,
  options: RequestInit,
): Promise<Response> {
  return fetch(path, {
    method: "GET",
    credentials: "omit",
    redirect: "error",
    ...options,
    headers,
  });
}

function fail(failure: Partial<Failure> & Pick<Failure, "reason">): {
  ok: false;
  failure: Failure;
} {
  return {
    ok: false,
    failure: { requestId: null, retryAfterSeconds: null, mayBeBilled: false, ...failure },
  };
}

function readRequestId(content: unknown): string | null {
  return matches({ fields: { request_id: "string" } } as const, content)
    ? content.request_id
    : null;
}

function readRetryAfter(headers: Headers): number | null {
  const value = headers.get("Retry-After") ?? "";
  return /^[1-9]\d{0,5}$/.test(value) ? Number(value) : null;
}
