import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { createRef } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { LanguageProvider } from "../i18n/language";
import { MESSAGES } from "../i18n/messages";
import { Session } from "../state/session";
import { FakeApi, failure, identity } from "../test-data";
import { KeyForm } from "./key-form";

const { keys, failures, failure: notices } = MESSAGES.en;

let api: FakeApi;
let session: Session;

beforeEach(() => {
  api = new FakeApi();
  api.knowsKeys = false;
  session = new Session(api);
  render(
    <LanguageProvider>
      <KeyForm session={session} fieldRef={createRef()} />
    </LanguageProvider>,
  );
});
afterEach(() => {
  vi.useRealTimers();
});

const field = () => screen.getByLabelText<HTMLInputElement>(keys.label);
const button = () => screen.getByRole<HTMLButtonElement>("button");

test("the field hides the key and asks the browser not to keep it", () => {
  expect([field().type, field().autocomplete]).toEqual(["password", "off"]);
  expect(button().disabled).toBe(true);
});

test("one key is sent once, also with two submits, and then the field is empty", async () => {
  await userEvent.type(field(), "secret{Enter}{Enter}");
  await userEvent.click(button());

  expect(button().textContent).toBe(keys.adding);
  expect(api.identities.map((request) => request.key)).toEqual(["secret"]);

  await act(async () => api.identities[0]?.finish({ ok: true, value: identity("hr") }));

  expect(field().value).toBe("");
  expect(document.documentElement.outerHTML).not.toContain("secret");
  expect(session.getState().entries).toHaveLength(1);
});

test("a blank key cannot be submitted", async () => {
  await userEvent.type(field(), "   {Enter}");

  expect(button().disabled).toBe(true);
  expect(api.identities).toEqual([]);
});

test("a rejected key has its own message and can be corrected", async () => {
  await userEvent.type(field(), "wrong{Enter}");
  await act(async () => api.identities[0]?.finish({ ok: false, failure: failure("unauthorized") }));

  expect(screen.getByRole("status").textContent).toBe(keys.invalid);
  expect(button().disabled).toBe(false);
});

test("a second key for a role asks to remove the first", async () => {
  api.knowsKeys = true;

  await userEvent.type(field(), "sales{Enter}");
  await userEvent.type(field(), "sales{Enter}");

  expect(screen.getByRole("status").textContent).toBe(keys.repeated("Sales"));
});

test("the form waits for Retry-After", async () => {
  await userEvent.type(field(), "a{Enter}");
  vi.useFakeTimers();
  await act(async () =>
    api.identities[0]?.finish({
      ok: false,
      failure: failure("rate_limited", { retryAfterSeconds: 2, requestId: "abc" }),
    }),
  );

  const status = screen.getByRole("status");
  expect(status.textContent).toContain(failures.rate_limited);
  expect(status.textContent).toContain(notices.wait(2));
  expect(status.textContent).toContain(notices.requestId("abc"));
  expect(status.textContent).not.toContain(notices.mayBeBilled);
  expect(button().disabled).toBe(true);

  await act(() => vi.advanceTimersByTimeAsync(1000));
  expect(status.textContent).toContain(notices.wait(1));
  await act(() => vi.advanceTimersByTimeAsync(1000));

  expect(status.textContent).not.toContain("You can try again");
  expect(button().disabled).toBe(false);
});
