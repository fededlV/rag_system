import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import type { Answer } from "../api/types";
import { LanguageProvider } from "../i18n/language";
import { MESSAGES } from "../i18n/messages";
import { answer, citation } from "../test-data";
import { AnswerView, SafeMarkdown } from "./answer";

const texts = MESSAGES.en.answer;

function show(change: Partial<Answer> = {}) {
  return render(
    <LanguageProvider>
      <AnswerView answer={answer(change)} onOpen={() => {}} />
    </LanguageProvider>,
  ).container;
}

function html(text: string): string {
  const { container, unmount } = render(<SafeMarkdown text={text} language="en" />);
  const content = container.firstElementChild?.innerHTML ?? "";
  unmount();
  return content;
}

test.each([
  ["paragraphs", "one\n\ntwo", "<p>one</p><p>two</p>"],
  ["a single line break", "one\ntwo", "<p>one\ntwo</p>"],
  ["a hard line break", "one  \ntwo", "<p>one<br>two</p>"],
  ["emphasis", "**a** *b* `c`", "<p><strong>a</strong> <em>b</em> <code>c</code></p>"],
  ["emphasis in two lines", "**a**\n**b**", "<p><strong>a</strong>\n<strong>b</strong></p>"],
  ["a tight list", "- a\n- b", "<ul><li>a</li><li>b</li></ul>"],
  ["a loose list", "1. a\n\n2. b", "<ol><li><p>a</p></li><li><p>b</p></li></ol>"],
  ["a list that starts at 2024", "2024. a\n2025. b", '<ol start="2024"><li>a</li><li>b</li></ol>'],
  [
    "an interrupted list",
    "1. a\n\nb\n\n2. c",
    '<ol><li>a</li></ol><p>b</p><ol start="2"><li>c</li></ol>',
  ],
  ["a nested list", "- a\n  - b", "<ul><li>a<ul><li>b</li></ul></li></ul>"],
  ["a link", "[text](https://evil.test)", "<p>text</p>"],
  ["a script link", "[text](javascript:alert(1))", "<p>text</p>"],
  ["an automatic link", "<https://evil.test>", "<p>https://evil.test</p>"],
  ["an image", "![chart](https://evil.test/a.png)", "<p>chart</p>"],
  ["an image in a link", "[![chart](/a.png)](/b)", "<p>chart</p>"],
  ["a heading", "# Title\ntext", "<p>Title</p><p>text</p>"],
  ["a quote", "> said", "<p>said</p>"],
  ["a code block", "```js\na\nb\n```", "<p>a\nb</p>"],
  ["a table", "| a |\n| - |\n| b |", "<p>| a |\n| - |\n| b |</p>"],
  ["a thematic break", "a\n\n---\n\nb", "<p>a</p><p>b</p>"],
  ["a reference definition", "a\n\n[x]: https://evil.test", "<p>a</p>"],
  ["a block of HTML", "<script>alert(1)</script>", "<p>&lt;script&gt;alert(1)&lt;/script&gt;</p>"],
  ["HTML in a line", "a <img src=x onerror=b> c", "<p>a &lt;img src=x onerror=b&gt; c</p>"],
  ["two blocks of HTML", "<hr>\n\n<br>", "<p>&lt;hr&gt;\n&lt;br&gt;</p>"],
  ["an HTML comment", "<!-- a -->", "<p>&lt;!-- a --&gt;</p>"],
])("%s has only the allowed elements", (_, text, expected) => {
  expect(html(text)).toBe(expected);
});

test("an answer shows its text, sources in order, and details", () => {
  const container = show({
    language: "es",
    citations: [citation(), citation({ doc_id: "company/about.md" })],
  });

  expect(container.querySelector("[lang=es]")?.textContent).toBe("It costs $1,000 a month.");
  expect(screen.getAllByRole("listitem").map((item) => item.textContent)).toEqual([
    "1 · products/Carllm.md",
    "2 · company/about.md",
  ]);
  expect(container.querySelector("dl")?.textContent).toBe(
    "Model:claude-haiku-5-5Search:78 msWriting:4.4 secCost:$0.000521",
  );
});

test("a null time is not applicable, and a cost of zero is a cost", () => {
  const details = show({ generation_ms: null, cost_usd: 0 }).querySelector("dl");

  expect(details?.textContent).toContain(`Writing:${texts.notApplicable}`);
  expect(details?.textContent).toContain("Cost:$0.00");
});

test.each(["abstained", "degraded", "cached"] as const)("a badge marks a %s answer", (field) => {
  show({ [field]: true });

  const names = ["abstained", "degraded", "cached"] as const;
  expect(names.filter((name) => screen.queryByText(texts[name]))).toEqual([field]);
});

test.each(["en", "es"] as const)("an abstention in %s says nothing about access", (language) => {
  vi.spyOn(navigator, "language", "get").mockReturnValue(language);

  const container = show({ abstained: true, citations: [], answer: "I do not know." });

  expect(container.textContent).not.toMatch(/access|acceso|role|\brol|permis|key|clave/i);
  expect(container.querySelector("[role=alert], .text-danger")).toBeNull();
});

test("no source file can insert HTML or run text", () => {
  const files = import.meta.glob<string>("../**/*", {
    query: "?raw",
    import: "default",
    eager: true,
  });
  const sources = Object.entries(files).filter(([path]) => !path.includes(".test."));

  expect(sources.map(([path]) => path)).toContain("../app.tsx");
  expect(sources.map(([path]) => path)).toContain("./answer.tsx");
  const forbidden = /dangerouslySetInnerHTML|innerHTML|eval\(|new Function/;
  expect(sources.filter(([, text]) => forbidden.test(text)).map(([path]) => path)).toEqual([]);
});
