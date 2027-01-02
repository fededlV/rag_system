import { act, render } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { PROBLEM_CODES } from "../api/types";
import { LanguageProvider } from "../i18n/language";
import { type Language, MESSAGES } from "../i18n/messages";
import { failure } from "../test-data";
import { ProblemNotice } from "./problem";

test.each<Language>(["es", "en"])("every failure has its message in %s", (language) => {
  vi.spyOn(navigator, "language", "get").mockReturnValue(language);

  for (const reason of [...PROBLEM_CODES, "unexpected", "network"] as const) {
    const { container, unmount } = render(
      <LanguageProvider>
        <ProblemNotice problem={{ failure: failure(reason), blockedUntil: null }} />
      </LanguageProvider>,
    );
    expect(container.textContent).toBe(MESSAGES[language].failures[reason]);
    unmount();
  }
});

test("a question that may be billed has a notice", () => {
  const { container } = render(
    <LanguageProvider>
      <ProblemNotice
        problem={{ failure: failure("network", { mayBeBilled: true }), blockedUntil: null }}
      />
    </LanguageProvider>,
  );

  expect(container.textContent).toContain(MESSAGES.en.failure.mayBeBilled);
});

test("the countdown ends also if the clock advances between two reads", () => {
  vi.useFakeTimers();
  const until = Date.now() + 250;
  const { container } = render(
    <LanguageProvider>
      <ProblemNotice problem={{ failure: failure("overloaded"), blockedUntil: until }} />
    </LanguageProvider>,
  );
  const clock = vi.spyOn(Date, "now").mockReturnValue(until);
  clock.mockReturnValueOnce(until - 1);

  act(() => {
    vi.advanceTimersByTime(1000);
  });

  expect(container.textContent).toBe(MESSAGES.en.failures.overloaded);
  vi.useRealTimers();
});
