import { act, render } from "@testing-library/react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { ServiceStatus } from "../api/client";
import { LanguageProvider } from "../i18n/language";
import { ServiceStatusView } from "./service-status";

let answers: ((status: ServiceStatus) => void)[];
let isHidden: boolean;

beforeEach(() => {
  vi.useFakeTimers();
  answers = [];
  isHidden = false;
  vi.spyOn(document, "hidden", "get").mockImplementation(() => isHidden);
});
afterEach(() => {
  vi.useRealTimers();
});

function show() {
  const read = () => new Promise<ServiceStatus>((resolve) => answers.push(resolve));
  return render(
    <LanguageProvider>
      <ServiceStatusView read={read} />
    </LanguageProvider>,
  );
}

const reply = (status: ServiceStatus) => act(async () => answers.at(-1)?.(status));
const wait = (milliseconds: number) => act(() => vi.advanceTimersByTimeAsync(milliseconds));

test("each state is a text", async () => {
  const { container } = show();
  expect(container.textContent).toBe("Service: checking…");

  await reply({ state: "ready" });
  expect(container.textContent).toBe("Service: ready");

  await wait(30_000);
  await reply({ state: "not_ready", failed: ["qdrant", "ledger"] });
  expect(container.textContent).toBe("Service: not ready: database, cost record");

  await wait(30_000);
  await reply({ state: "unreachable" });
  expect(container.textContent).toBe("Service: unreachable");
});

test("the status is read every 30 seconds, and never twice at the same time", async () => {
  show();
  await wait(90_000);
  expect(answers).toHaveLength(1);

  await reply({ state: "ready" });
  await wait(29_999);
  expect(answers).toHaveLength(1);
  await wait(1);
  expect(answers).toHaveLength(2);
});

test("a hidden page reads nothing until it is visible", async () => {
  isHidden = true;
  show();
  await wait(60_000);
  expect(answers).toHaveLength(0);

  isHidden = false;
  act(() => {
    document.dispatchEvent(new Event("visibilitychange"));
  });

  expect(answers).toHaveLength(1);
});

test("nothing is read after the page is gone", async () => {
  const { unmount } = show();
  unmount();
  await reply({ state: "ready" });
  await wait(60_000);

  expect(answers).toHaveLength(1);
});
