// Values for the tests of the interface.

import type { Failure, Result } from "./api/client";
import type { Answer, Citation, Identity, QueryRequest, Role } from "./api/types";
import type { Api } from "./state/session";

export function identity(role: Role, keyId = `id-${role}`): Identity {
  return { key_id: keyId, client: "web", role };
}

export function citation(change: Partial<Citation> = {}): Citation {
  return {
    chunk_id: "00000000-0000-4000-8000-000000000001",
    doc_id: "products/Carllm.md",
    section: "Pricing > Basic",
    cited_text: "Basic Tier: $1,000/month",
    access_level: "public",
    ...change,
  };
}

export function answer(change: Partial<Answer> = {}): Answer {
  return {
    answer: "It costs $1,000 a month.",
    abstained: false,
    citations: [citation()],
    role: "viewer",
    model: "claude-haiku-5-5",
    prompt_version: "v1",
    language: "en",
    cost_usd: 0.0005205,
    input_tokens: 100,
    output_tokens: 20,
    retrieval_ms: 78.4,
    generation_ms: 4416.2,
    degraded: false,
    cached: false,
    request_id: "request",
    ...change,
  };
}

export function failure(reason: Failure["reason"], change: Partial<Failure> = {}): Failure {
  return { reason, requestId: null, retryAfterSeconds: null, mayBeBilled: false, ...change };
}

type Pending<T> = { key: string; request?: QueryRequest; finish: (result: Result<T>) => void };

/** An API whose answers come when the test gives them. A key is the name of its role. */
export class FakeApi implements Api {
  readonly identities: Pending<Identity>[] = [];
  readonly questions: Pending<Answer>[] = [];
  /** Answer each identity request at once. */
  knowsKeys = true;

  readonly readIdentity = (key: string): Promise<Result<Identity>> => {
    if (this.knowsKeys) return Promise.resolve({ ok: true, value: identity(key as Role) });
    return new Promise((finish) => this.identities.push({ key, finish }));
  };

  readonly ask = (key: string, request: QueryRequest): Promise<Result<Answer>> =>
    new Promise((finish) => this.questions.push({ key, request, finish }));

  /** Finish the question with this position. */
  async reply(index: number, result: Answer | Failure): Promise<void> {
    this.questions[index]?.finish(
      "reason" in result ? { ok: false, failure: result } : { ok: true, value: result },
    );
    await Promise.resolve();
  }
}
