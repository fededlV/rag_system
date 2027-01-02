import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { LanguageProvider, LanguageSelector, useLanguage } from "./language";
import { MESSAGES } from "./messages";

function Title() {
  return <p>{useLanguage().messages.subtitle}</p>;
}

function show() {
  render(
    <LanguageProvider>
      <LanguageSelector />
      <Title />
    </LanguageProvider>,
  );
}

test.each([
  ["es", "es"],
  ["es-AR", "es"],
  ["ES-mx", "es"],
  ["en-US", "en"],
  ["pt-BR", "en"],
] as const)("a browser in %s starts in %s", (preferred, expected) => {
  vi.spyOn(navigator, "language", "get").mockReturnValue(preferred);

  show();

  expect(screen.getByText(MESSAGES[expected].subtitle)).toBeTruthy();
  expect(document.documentElement.lang).toBe(expected);
});

test("the selector changes the texts and the language of the document", async () => {
  vi.spyOn(navigator, "language", "get").mockReturnValue("en");
  show();

  await userEvent.selectOptions(screen.getByRole("combobox", { name: "Language" }), "Español");

  expect(screen.getByText(MESSAGES.es.subtitle)).toBeTruthy();
  expect(screen.getByRole("combobox", { name: "Idioma" })).toBeTruthy();
  expect(document.documentElement.lang).toBe("es");
});

test("a component without its provider fails", () => {
  vi.spyOn(console, "error").mockImplementation(() => {});

  expect(() => render(<Title />)).toThrow("LanguageProvider");
});

/** Every text of a catalog, with its path. */
function texts(value: unknown, path = ""): [string, string][] {
  if (typeof value === "function") return [[path, String(value("first", "second", "third"))]];
  if (typeof value === "string") return [[path, value]];
  return Object.entries(value as object).flatMap(([name, item]) => texts(item, `${path}.${name}`));
}

test("both catalogs have a text for every key, and each failure has its own", () => {
  const [en, es] = [texts(MESSAGES.en), texts(MESSAGES.es)];

  expect(es.map(([path]) => path)).toEqual(en.map(([path]) => path));
  for (const catalog of [en, es]) {
    expect(catalog.filter(([, text]) => text.trim() === "")).toEqual([]);
    const failures = catalog.filter(([path]) => path.startsWith(".failures."));
    expect(new Set(failures.map(([, text]) => text)).size).toBe(failures.length);
  }
  // A text that someone forgot to translate.
  const same = en.filter(([, text], index) => text === es[index]?.[1]).map(([path]) => path);
  expect(same).toEqual([".title"]);
});
