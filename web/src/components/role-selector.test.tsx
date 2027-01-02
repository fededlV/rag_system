import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useSyncExternalStore } from "react";
import { expect, test, vi } from "vitest";
import { LanguageProvider } from "../i18n/language";
import { MESSAGES } from "../i18n/messages";
import { activeEntry, Session } from "../state/session";
import { FakeApi, failure } from "../test-data";
import { RoleSelector } from "./role-selector";

const { keys } = MESSAGES.en;

function Harness({ session, onRemoved }: { session: Session; onRemoved: () => void }) {
  const state = useSyncExternalStore(session.subscribe, session.getState);
  return <RoleSelector session={session} state={state} onRemoved={onRemoved} />;
}

async function show(...roles: string[]) {
  const api = new FakeApi();
  const session = new Session(api);
  for (const role of roles) await session.add(role);
  const onRemoved = vi.fn();
  render(
    <LanguageProvider>
      <Harness session={session} onRemoved={onRemoved} />
    </LanguageProvider>,
  );
  return { api, session, onRemoved };
}

const radio = (name: RegExp) => screen.getByRole<HTMLInputElement>("radio", { name });

test("only the roles with a key are options", async () => {
  const { session } = await show("viewer", "hr");

  expect(screen.getAllByRole("radio")).toHaveLength(2);
  expect(radio(/Human Resources/).checked).toBe(true);
  expect(radio(/Viewer ?web · id-viewer/).checked).toBe(false);

  await userEvent.click(radio(/Viewer/));

  expect(activeEntry(session.getState())?.identity.role).toBe("viewer");
  expect(radio(/Viewer/).checked).toBe(true);
});

test("without keys there is no selector", async () => {
  await show();

  expect(screen.queryByRole("group")).toBeNull();
});

test("removing the active key selects no other", async () => {
  const { session, onRemoved } = await show("viewer", "hr");

  await userEvent.click(screen.getByRole("button", { name: keys.remove("Human Resources") }));

  expect(radio(/Viewer/).checked).toBe(false);
  expect(session.getState().activeId).toBeNull();
  expect(onRemoved).toHaveBeenCalledTimes(1);
});

test("a rejected key is marked", async () => {
  const { api, session } = await show("viewer");
  const id = session.getState().activeId ?? -1;
  session.edit(id, { draft: "Why?" });
  void session.send(id);

  await act(() => api.reply(0, failure("unauthorized")));

  expect(radio(/Rejected/).checked).toBe(true);
});
