import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Role } from "../api/types";
import { answer, FakeApi, failure, identity } from "../test-data";
import { activeEntry, type Entry, Session } from "./session";

let api: FakeApi;
let session: Session;

beforeEach(() => {
  api = new FakeApi();
  session = new Session(api);
});
afterEach(() => {
  vi.useRealTimers();
});

async function add(role: Role): Promise<number> {
  expect(await session.add(role)).toEqual({ kind: "added" });
  return session.getState().activeId ?? -1;
}

function entry(id: number): Entry {
  const found = session.getState().entries.find((item) => item.id === id);
  if (!found) throw new Error("no entry");
  return found;
}

const roles = () => session.getState().entries.map((item) => item.identity.role);
const answers = (id: number) => entry(id).conversation.turns.map((turn) => turn.answer.answer);

async function askIn(id: number, question = "Why?") {
  session.edit(id, { draft: question });
  const sent = session.send(id);
  return { index: api.questions.length - 1, sent };
}

// Keys

test("a key gets the role of the service and becomes active", async () => {
  api.knowsKeys = false;
  const added = session.add("  secret \n");
  api.identities[0]?.finish({ ok: true, value: identity("hr") });

  expect(await added).toEqual({ kind: "added" });
  expect(api.identities[0]?.key).toBe("secret");
  expect(activeEntry(session.getState())?.identity).toEqual(identity("hr"));
});

test("the state never has the key", async () => {
  api.knowsKeys = false;
  const added = session.add("secret");
  api.identities[0]?.finish({ ok: true, value: identity("hr") });
  await added;

  expect(JSON.stringify(session.getState())).not.toContain("secret");
  expect(JSON.stringify(session)).not.toContain("secret");
});

test.each([
  ["", "ignored"],
  [" \n\t", "ignored"],
  ["ключ", "invalid"],
  ["rag_ñ", "invalid"],
  ["two words", "invalid"],
  ["a\u0000b", "invalid"],
])("the text %j is %s without a request", async (text, kind) => {
  api.knowsKeys = false;

  expect(await session.add(text)).toEqual({ kind });
  expect(api.identities).toEqual([]);
});

test("a second key for a role is refused", async () => {
  const id = await add("sales");
  session.edit(id, { draft: "draft" });

  expect(await session.add("sales")).toEqual({ kind: "repeated", role: "sales" });
  expect(roles()).toEqual(["sales"]);
  expect(entry(id).conversation.draft).toBe("draft");
});

test("two additions of one role at the same time add one key", async () => {
  const results = await Promise.all([session.add("sales"), session.add("sales")]);

  expect(results.map((result) => result.kind)).toEqual(["added", "repeated"]);
  expect(roles()).toEqual(["sales"]);
});

test("a rejected key and a failure add nothing", async () => {
  vi.useFakeTimers({ now: 1000 });
  api.knowsKeys = false;
  const limited = failure("rate_limited", { retryAfterSeconds: 7 });
  const added = [session.add("a"), session.add("b")];
  api.identities[0]?.finish({ ok: false, failure: failure("unauthorized") });
  api.identities[1]?.finish({ ok: false, failure: limited });

  expect(await Promise.all(added)).toEqual([
    { kind: "invalid" },
    { kind: "failed", problem: { failure: limited, blockedUntil: 8000 } },
  ]);
  expect(session.getState()).toEqual({ entries: [], activeId: null });
});

test("only a role with a key can be selected", async () => {
  const [viewer] = [await add("viewer"), await add("hr")];

  session.select(viewer);
  expect(activeEntry(session.getState())?.identity.role).toBe("viewer");
  session.select(99);
  expect(activeEntry(session.getState())?.identity.role).toBe("viewer");
});

test("after the active key is removed, no key is active", async () => {
  const [viewer, hr] = [await add("viewer"), await add("hr")];

  session.remove(hr);
  expect([roles(), session.getState().activeId]).toEqual([["viewer"], null]);

  session.select(viewer);
  const sales = await add("sales");
  session.remove(viewer);
  expect(session.getState().activeId).toBe(sales);
});

// Questions

test("a question goes with the key of its conversation", async () => {
  const [viewer, hr] = [await add("viewer"), await add("hr")];
  session.edit(viewer, { date: "2026-06-01" });

  await askIn(viewer, "  One?  ");
  await askIn(hr, "Two?");

  expect(api.questions.map(({ key, request }) => [key, request])).toEqual([
    ["viewer", { question: "One?", as_of_date: "2026-06-01" }],
    ["hr", { question: "Two?" }],
  ]);
});

test("an answer is added once and clears the draft", async () => {
  const id = await add("viewer");
  const { index, sent } = await askIn(id);
  expect(entry(id).conversation.pending).toBe("Why?");

  await api.reply(index, answer({ answer: "Because." }));
  await sent;

  expect(answers(id)).toEqual(["Because."]);
  expect(entry(id).conversation).toMatchObject({ pending: null, draft: "", problem: null });
});

test("nothing is sent twice, blank, or without a key", async () => {
  const id = await add("viewer");
  session.edit(id, { draft: " \n " });
  void session.send(id);
  expect(api.questions).toHaveLength(0);

  session.edit(id, { draft: "Why?" });
  void session.send(id);
  void session.send(id);
  void session.send(99);

  expect(api.questions).toHaveLength(1);
});

test("an answer after a switch goes to the conversation that asked", async () => {
  const [viewer, hr] = [await add("viewer"), await add("hr")];
  const { index, sent } = await askIn(hr);
  session.select(viewer);

  await api.reply(index, answer({ answer: "Salary" }));
  await sent;

  expect([answers(hr), answers(viewer)]).toEqual([["Salary"], []]);
  expect(session.getState().activeId).toBe(viewer);
});

test("an answer after a removal is discarded, also if the same key is back", async () => {
  const old = await add("hr");
  const { index, sent } = await askIn(old);
  session.remove(old);
  const added = await add("hr");

  await api.reply(index, answer());
  await sent;

  expect(roles()).toEqual(["hr"]);
  expect(entry(added).conversation).toMatchObject({ turns: [], pending: null, problem: null });
});

test("each conversation has its own draft, date, and problem", async () => {
  const [viewer, hr] = [await add("viewer"), await add("hr")];
  session.edit(hr, { draft: "salary of", date: "2026-01-01" });
  const { index, sent } = await askIn(hr);
  await api.reply(index, failure("overloaded", { retryAfterSeconds: 5 }));
  await sent;

  expect(entry(viewer).conversation).toEqual({
    turns: [],
    draft: "",
    date: "",
    pending: null,
    problem: null,
  });
  await askIn(viewer);
  expect(api.questions).toHaveLength(2);
});

// Failures

test("a failure keeps the question and sends nothing by itself", async () => {
  vi.useFakeTimers();
  const id = await add("viewer");
  const { index, sent } = await askIn(id);

  await api.reply(index, failure("network", { mayBeBilled: true }));
  await sent;
  await vi.advanceTimersByTimeAsync(600_000);

  expect(entry(id).conversation).toMatchObject({ draft: "Why?", pending: null });
  expect(entry(id).conversation.problem?.failure.reason).toBe("network");
  expect(api.questions).toHaveLength(1);
});

test("a conversation waits for Retry-After, and then the next question clears the problem", async () => {
  vi.useFakeTimers();
  const id = await add("viewer");
  const { index, sent } = await askIn(id);
  await api.reply(index, failure("rate_limited", { retryAfterSeconds: 3 }));
  await sent;

  vi.advanceTimersByTime(2999);
  void session.send(id);
  expect(api.questions).toHaveLength(1);
  vi.advanceTimersByTime(1);
  void session.send(id);

  expect(api.questions).toHaveLength(2);
  expect(entry(id).conversation.problem).toBeNull();
});

test("a rejected key keeps its conversation and cannot ask", async () => {
  const id = await add("viewer");
  const first = await askIn(id);
  await api.reply(first.index, answer());
  await first.sent;
  const second = await askIn(id);
  await api.reply(second.index, failure("unauthorized"));
  await second.sent;

  await askIn(id);

  expect(entry(id).rejected).toBe(true);
  expect(answers(id)).toHaveLength(1);
  expect(api.questions).toHaveLength(2);
});

test("a listener runs until it is removed", async () => {
  const listener = vi.fn();
  const unsubscribe = session.subscribe(listener);
  await add("viewer");
  expect(listener).toHaveBeenCalledTimes(1);

  unsubscribe();
  session.remove(1);

  expect(listener).toHaveBeenCalledTimes(1);
});
