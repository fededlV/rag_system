import { act, createEvent, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useSyncExternalStore } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { LanguageProvider } from "../i18n/language";
import { MESSAGES } from "../i18n/messages";
import { activeEntry, Session } from "../state/session";
import { answer, FakeApi, failure } from "../test-data";
import { Chat } from "./chat";

const { chat, failures, failure: notices, keys } = MESSAGES.en;

let api: FakeApi;

function Harness({ session }: { session: Session }) {
  const entry = activeEntry(useSyncExternalStore(session.subscribe, session.getState));
  return entry ? <Chat session={session} entry={entry} /> : null;
}

beforeEach(async () => {
  api = new FakeApi();
  const session = new Session(api);
  await session.add("viewer");
  render(
    <LanguageProvider>
      <Harness session={session} />
    </LanguageProvider>,
  );
});
afterEach(() => {
  vi.useRealTimers();
});

const field = () => screen.getByLabelText<HTMLTextAreaElement>(chat.question);
const button = () => screen.getByRole<HTMLButtonElement>("button", { name: chat.send });
const requests = () => api.questions.map(({ request }) => request);

test("the button and Enter send a question, and Shift+Enter adds a line", async () => {
  await userEvent.type(field(), "One{Shift>}{Enter}{/Shift}two{Enter}");
  expect(requests()).toEqual([{ question: "One\ntwo" }]);

  await act(() => api.reply(0, answer()));
  await userEvent.type(field(), "Three");
  await userEvent.click(button());

  expect(requests()[1]).toEqual({ question: "Three" });
});

test("a pending question cannot be sent again", async () => {
  await userEvent.type(field(), "Why?");
  await userEvent.dblClick(button());
  await userEvent.type(field(), "{Enter}");

  expect(requests()).toHaveLength(1);
  expect(button().disabled).toBe(true);
  expect(document.activeElement).toBe(field());
  expect(screen.getByRole("log").textContent).toContain(chat.pending);
});

test("a blank question cannot be sent", async () => {
  await userEvent.type(field(), "  {Enter}");

  expect(button().disabled).toBe(true);
  expect(requests()).toEqual([]);
});

test.each([
  ["inside an IME composition", { isComposing: true }],
  ["that ends an IME composition in Safari", { keyCode: 229 }],
])("Enter %s does not send", async (_, event) => {
  await userEvent.type(field(), "にほ");

  const composing = createEvent.keyDown(field(), { key: "Enter", ...event });
  fireEvent(field(), composing);

  expect(composing.defaultPrevented).toBe(false);
  expect(requests()).toEqual([]);
});

test("the date is sent only if the user chose one", async () => {
  fireEvent.change(screen.getByLabelText(chat.date), { target: { value: "2026-06-01" } });
  await userEvent.type(field(), "Why?{Enter}");

  expect(requests()).toEqual([{ question: "Why?", as_of_date: "2026-06-01" }]);
});

test("an answer appears in the live region, and the page says that questions are independent", async () => {
  const log = screen.getByRole("log");
  expect(log.textContent).toBe(chat.empty);
  expect(screen.getByText(chat.independent)).toBeTruthy();

  await userEvent.type(field(), "Why?{Enter}");
  await act(() => api.reply(0, answer({ answer: "Because." })));

  expect(screen.getByRole("log")).toBe(log);
  expect(log.textContent).toContain("Why?");
  expect(log.textContent).toContain("Because.");
  expect(field().value).toBe("");
});

test.each([
  ["network", true],
  ["internal_error", true],
  ["ledger_unavailable", true],
  ["budget_exhausted", false],
] as const)("the failure %s is announced, and can be billed: %s", async (reason, mayBeBilled) => {
  await userEvent.type(field(), "Why?{Enter}");
  await act(() => api.reply(0, failure(reason, { mayBeBilled, requestId: "abc" })));

  const text = screen.getByRole("status").textContent;
  expect(text).toContain(failures[reason]);
  expect(text).toContain(notices.requestId("abc"));
  expect(text?.includes(notices.mayBeBilled)).toBe(mayBeBilled);
  expect(field().value).toBe("Why?");
  expect(requests()).toHaveLength(1);

  await userEvent.click(button());
  expect(requests()).toHaveLength(2);
  expect(screen.getByRole("status").textContent).toBe("");
});

test("neither the button nor Enter sends until the countdown ends", async () => {
  await userEvent.type(field(), "Why?{Enter}");
  vi.useFakeTimers();
  await act(() => api.reply(0, failure("rate_limited", { retryAfterSeconds: 2 })));

  expect(screen.getByRole("status").textContent).toContain(notices.wait(2));
  expect(button().disabled).toBe(true);
  fireEvent.keyDown(field(), { key: "Enter" });
  expect(requests()).toHaveLength(1);

  await act(() => vi.advanceTimersByTimeAsync(2000));
  expect(button().disabled).toBe(false);
  fireEvent.keyDown(field(), { key: "Enter" });
  expect(requests()).toHaveLength(2);
});

test("a rejected key keeps its messages and cannot ask", async () => {
  await userEvent.type(field(), "One{Enter}");
  await act(() => api.reply(0, answer({ answer: "First." })));
  await userEvent.type(field(), "Two{Enter}");
  await act(() => api.reply(1, failure("unauthorized")));

  expect(screen.getByText("First.")).toBeTruthy();
  expect(screen.getByText(keys.rejectedNotice)).toBeTruthy();
  expect(button().disabled).toBe(true);
});
