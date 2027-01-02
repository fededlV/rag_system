import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import { LanguageProvider } from "../i18n/language";
import { MESSAGES } from "../i18n/messages";
import { answer, citation } from "../test-data";
import { AnswerView } from "./answer";
import { type Evidence, EvidencePanel } from "./evidence-panel";

const { evidence: texts, levels } = MESSAGES.en;

const HOSTILE = '<img src=x onerror="alert(1)"> **bold** [link](https://evil.test)';
const CITATIONS = [
  citation(),
  citation({
    doc_id: "employees/Avery.md",
    section: HOSTILE,
    cited_text: `line 1\n  line 2\n${HOSTILE}`,
    access_level: "hr_confidential",
  }),
];

function Harness() {
  const [evidence, setEvidence] = useState<Evidence | null>(null);
  return (
    <LanguageProvider>
      <AnswerView answer={answer({ citations: CITATIONS })} onOpen={setEvidence} />
      {evidence && <EvidencePanel evidence={evidence} onClose={() => setEvidence(null)} />}
    </LanguageProvider>
  );
}

const chip = (number: number) =>
  screen.getByRole("button", { name: new RegExp(`Open source ${number}:`) });
const values = () =>
  [...screen.getByRole("dialog").querySelectorAll("dd")].map((item) => item.textContent);

test("a chip opens its own citation, and another chip replaces it", async () => {
  render(<Harness />);

  await userEvent.click(chip(2));
  expect(screen.getByRole("dialog", { name: texts.title(2) })).toBeTruthy();
  expect(values()).toEqual([
    "employees/Avery.md",
    HOSTILE,
    levels.hr_confidential,
    `line 1\n  line 2\n${HOSTILE}`,
  ]);
  expect(screen.getByRole("dialog").querySelector("img, a, strong")).toBeNull();

  await userEvent.click(chip(1));
  expect(values()[0]).toBe("products/Carllm.md");
  expect(screen.getAllByRole("dialog")).toHaveLength(1);
});

test.each([
  ["the button", () => userEvent.click(screen.getByRole("button", { name: texts.close }))],
  ["Escape", () => userEvent.keyboard("{Escape}")],
  [
    "a request of the browser",
    async () => {
      fireEvent(screen.getByRole("dialog"), new Event("cancel", { cancelable: true }));
    },
  ],
])("%s closes the panel and returns the focus", async (_, close) => {
  render(<Harness />);
  await userEvent.click(chip(2));
  expect(document.activeElement).toBe(screen.getByRole("button", { name: texts.close }));

  await close();

  expect(screen.queryByRole("dialog")).toBeNull();
  expect(document.activeElement).toBe(chip(2));
});

test("the panel is modal only in a narrow window, also after a change of size", async () => {
  let notify = () => {};
  const media = {
    matches: false,
    addEventListener: (_: string, listener: () => void) => {
      notify = listener;
    },
    removeEventListener: () => {},
  };
  const matchMedia = vi.fn(() => media);
  vi.stubGlobal("matchMedia", matchMedia);
  const { show, showModal } = HTMLDialogElement.prototype;
  render(<Harness />);

  await userEvent.click(chip(1));
  expect(matchMedia).toHaveBeenCalledWith("(min-width: 769px)");
  expect([vi.mocked(showModal).mock.calls.length, vi.mocked(show).mock.calls.length]).toEqual([
    1, 0,
  ]);

  media.matches = true;
  act(() => notify());
  expect([vi.mocked(showModal).mock.calls.length, vi.mocked(show).mock.calls.length]).toEqual([
    1, 1,
  ]);
});
