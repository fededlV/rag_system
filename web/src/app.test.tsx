import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test } from "vitest";
import { App } from "./app";
import { MESSAGES } from "./i18n/messages";
import { Session } from "./state/session";
import { answer, FakeApi } from "./test-data";

const { chat, keys, roles } = MESSAGES.en;

let api: FakeApi;

beforeEach(() => {
  api = new FakeApi();
  render(<App session={new Session(api)} />);
});

async function addKey(role: string) {
  await userEvent.type(screen.getByLabelText(keys.label), `${role}{Enter}`);
}

const field = () => screen.getByLabelText<HTMLTextAreaElement>(chat.question);
const choose = (role: string) =>
  userEvent.click(screen.getByRole("radio", { name: new RegExp(role) }));

/** Everything that the page holds, with the values of its fields. */
function page(): string {
  const fields = document.querySelectorAll<HTMLInputElement>("input, textarea");
  return [document.documentElement.outerHTML, ...[...fields].map(({ value }) => value)].join("\n");
}

test("the page starts without a conversation", () => {
  expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Insurellm RAG");
  expect(screen.getByRole("main").textContent).toBe(keys.noKeys);
});

test("nothing of a conversation is in the page while another is active", async () => {
  await addKey("hr");
  await userEvent.type(field(), "salary one{Enter}");
  await act(() => api.reply(0, answer({ answer: "secret one" })));
  await userEvent.type(field(), "salary two{Enter}");
  await addKey("viewer");

  expect(page()).not.toMatch(/salary|secret/);

  await act(() => api.reply(1, answer({ answer: "secret two" })));
  expect(page()).not.toMatch(/salary|secret/);

  await choose(roles.hr);
  expect(page()).toContain("secret one");
  expect(page()).toContain("secret two");

  await userEvent.type(field(), "salary draft");
  await choose(roles.viewer);
  expect(page()).not.toMatch(/salary|secret/);
});

test("another conversation has its own live region", async () => {
  await addKey("hr");
  const log = screen.getByRole("log");
  await addKey("viewer");

  // The same node with other content would announce it.
  expect(screen.getByRole("log")).not.toBe(log);
  expect(log.isConnected).toBe(false);
});

test("after the active key is removed, no conversation appears and the key field has the focus", async () => {
  await addKey("viewer");
  await addKey("hr");

  await userEvent.click(screen.getByRole("button", { name: keys.remove(roles.hr) }));

  expect(screen.getByRole("main").textContent).toBe(keys.noneActive);
  expect(document.activeElement).toBe(screen.getByLabelText(keys.label));
});

test("a change of language keeps the conversation and the draft", async () => {
  await addKey("viewer");
  await userEvent.type(field(), "Why?{Enter}");
  await act(() => api.reply(0, answer({ answer: "Because." })));
  await userEvent.type(field(), "draft");

  await userEvent.selectOptions(screen.getByRole("combobox"), "es");

  const spanish = MESSAGES.es.chat;
  expect(screen.getByText("Because.")).toBeTruthy();
  expect(screen.getByLabelText<HTMLTextAreaElement>(spanish.question).value).toBe("draft");
  expect(screen.getByText(spanish.conversation(MESSAGES.es.roles.viewer))).toBeTruthy();
});
