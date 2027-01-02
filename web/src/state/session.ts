// The keys and conversations of this tab. They exist only in this object: nothing is stored, and a
// reload forgets everything. Changes are synchronous, so a double click sends one question.

import type { Failure, Result } from "../api/client";
import type { Answer, Identity, QueryRequest, Role } from "../api/types";

export type Turn = { id: number; question: string; answer: Answer };

export type Problem = { failure: Failure; blockedUntil: number | null };

/** All the state of a conversation, so that nothing of it is shown with another key. */
export type Conversation = {
  turns: readonly Turn[];
  draft: string;
  date: string;
  pending: string | null;
  problem: Problem | null;
};

/** A key. `id` is new each time that a key is added, also if it is the same key again. */
export type Entry = {
  id: number;
  identity: Identity;
  rejected: boolean;
  conversation: Conversation;
};

export type State = { entries: readonly Entry[]; activeId: number | null };

export type AddResult =
  | { kind: "added" }
  | { kind: "ignored" }
  | { kind: "invalid" }
  | { kind: "repeated"; role: Role }
  | { kind: "failed"; problem: Problem };

export type Api = {
  readIdentity: (key: string) => Promise<Result<Identity>>;
  ask: (key: string, request: QueryRequest) => Promise<Result<Answer>>;
};

const EMPTY: Conversation = { turns: [], draft: "", date: "", pending: null, problem: null };
// What the service accepts in the header. `fetch` fails with other characters.
const KEY = /^[\x21-\x7e]+$/;

export class Session {
  readonly #api: Api;
  readonly #secrets = new Map<number, string>();
  readonly #listeners = new Set<() => void>();
  #state: State = { entries: [], activeId: null };
  #lastId = 0;

  constructor(api: Api) {
    this.#api = api;
  }

  readonly getState = (): State => this.#state;

  readonly subscribe = (listener: () => void): (() => void) => {
    this.#listeners.add(listener);
    return () => this.#listeners.delete(listener);
  };

  /** Check a key with the service, and add it with the role that the service returns. */
  async add(text: string): Promise<AddResult> {
    const key = text.trim();
    if (key === "") return { kind: "ignored" };
    if (!KEY.test(key)) return { kind: "invalid" };
    const result = await this.#api.readIdentity(key);
    if (!result.ok) {
      return result.failure.reason === "unauthorized"
        ? { kind: "invalid" }
        : { kind: "failed", problem: toProblem(result.failure) };
    }
    const identity = result.value;
    if (this.#state.entries.some((entry) => entry.identity.role === identity.role)) {
      return { kind: "repeated", role: identity.role };
    }
    const id = this.#nextId();
    this.#secrets.set(id, key);
    const entry: Entry = { id, identity, rejected: false, conversation: EMPTY };
    this.#update({ entries: [...this.#state.entries, entry], activeId: id });
    return { kind: "added" };
  }

  select(id: number): void {
    if (this.#find(id)) this.#update({ ...this.#state, activeId: id });
  }

  /** Forget a key and its conversation. No other conversation appears in its place. */
  remove(id: number): void {
    this.#secrets.delete(id);
    const { entries, activeId } = this.#state;
    this.#update({
      entries: entries.filter((entry) => entry.id !== id),
      activeId: activeId === id ? null : activeId,
    });
  }

  edit(id: number, change: Partial<Pick<Conversation, "draft" | "date">>): void {
    this.#change(id, change);
  }

  /** Send the draft of a conversation, unless it cannot send now. */
  async send(id: number): Promise<void> {
    const entry = this.#find(id);
    const key = this.#secrets.get(id);
    if (!entry || key === undefined || !canSend(entry, Date.now())) return;
    const { draft, date } = entry.conversation;
    const question = draft.trim();
    this.#change(id, { pending: question, problem: null });
    const result = await this.#api.ask(key, date ? { question, as_of_date: date } : { question });
    // Read again: the key can be gone, and then the answer is discarded.
    const current = this.#find(id);
    if (!current) return;
    if (result.ok) {
      const turn: Turn = { id: this.#nextId(), question, answer: result.value };
      const turns = [...current.conversation.turns, turn];
      this.#change(id, { pending: null, draft: "", turns });
      return;
    }
    // The draft stays, so that the user can send it again.
    this.#replace({
      ...current,
      rejected: result.failure.reason === "unauthorized",
      conversation: {
        ...current.conversation,
        pending: null,
        problem: toProblem(result.failure),
      },
    });
  }

  #nextId(): number {
    this.#lastId += 1;
    return this.#lastId;
  }

  #find(id: number): Entry | undefined {
    return this.#state.entries.find((entry) => entry.id === id);
  }

  #change(id: number, change: Partial<Conversation>): void {
    const entry = this.#find(id);
    if (entry) this.#replace({ ...entry, conversation: { ...entry.conversation, ...change } });
  }

  #replace(changed: Entry): void {
    const entries = this.#state.entries.map((entry) => (entry.id === changed.id ? changed : entry));
    this.#update({ ...this.#state, entries });
  }

  #update(state: State): void {
    this.#state = state;
    for (const listener of this.#listeners) listener();
  }
}

export function activeEntry(state: State): Entry | undefined {
  return state.entries.find((entry) => entry.id === state.activeId);
}

export function canSend({ rejected, conversation }: Entry, now: number): boolean {
  const { draft, pending, problem } = conversation;
  const blocked = problem?.blockedUntil != null && now < problem.blockedUntil;
  return !rejected && pending === null && !blocked && draft.trim() !== "";
}

function toProblem(failure: Failure): Problem {
  const seconds = failure.retryAfterSeconds;
  return { failure, blockedUntil: seconds === null ? null : Date.now() + seconds * 1000 };
}
