import { test as base, expect, type Page } from "@playwright/test";
import { MESSAGES } from "../src/i18n/messages";

export { expect };
export const en = MESSAGES.en;
export const KEYS: Record<"viewer" | "sales" | "hr", string> = JSON.parse(
  process.env.E2E_KEYS ?? "{}",
);

/** What the page measured since its navigation, in milliseconds. */
export type Measures = { lcp: number | null; cls: number; longestEvent: number };

type Fixtures = {
  /** Console messages, failed requests, and requests to another origin. A test fails with any. */
  problems: string[];
};

export const test = base.extend<Fixtures>({
  problems: [
    async ({ page, baseURL }, use) => {
      const problems: string[] = [];
      // Chromium writes each CSP violation to the console.
      page.on("console", (message) => problems.push(`console: ${message.text()}`));
      page.on("pageerror", (error) => problems.push(`error: ${error.message}`));
      page.on("requestfailed", (request) => problems.push(`failed: ${request.url()}`));
      page.on("request", (request) => {
        if (new URL(request.url()).origin !== baseURL) problems.push(`origin: ${request.url()}`);
      });
      await page.addInitScript(observe);
      await use(problems);
      expect(problems).toEqual([]);
    },
    { auto: true },
  ],
});

/** Runs in the page before its own scripts. */
function observe() {
  const measures: Measures = { lcp: null, cls: 0, longestEvent: 0 };
  Object.assign(window, { measures });
  const watch = (type: string, read: (entry: PerformanceEntry) => void) =>
    new PerformanceObserver((list) => list.getEntries().forEach(read)).observe({
      type,
      buffered: true,
      durationThreshold: 16,
    } as PerformanceObserverInit);
  watch("largest-contentful-paint", (entry) => {
    measures.lcp = entry.startTime;
  });
  watch("layout-shift", (entry) => {
    const shift = entry as PerformanceEntry & { value: number; hadRecentInput: boolean };
    if (!shift.hadRecentInput) measures.cls += shift.value;
  });
  watch("event", (entry) => {
    measures.longestEvent = Math.max(measures.longestEvent, entry.duration);
  });
}

export function readMeasures(page: Page): Promise<Measures> {
  return page.evaluate(() => (window as unknown as { measures: Measures }).measures);
}

export function expectFast({ lcp, cls, longestEvent }: Measures) {
  expect(lcp, "the page has no LCP entry").not.toBeNull();
  expect(lcp).toBeLessThan(2500);
  expect(cls).toBeLessThan(0.1);
  expect(longestEvent).toBeLessThan(200);
}

export async function addKey(page: Page, role: keyof typeof KEYS) {
  await page.getByLabel(en.keys.label).fill(KEYS[role]);
  await page.getByRole("button", { name: en.keys.add }).click();
  await expect(page.getByRole("heading", { name: conversation(role) })).toBeVisible();
}

export function conversation(role: keyof typeof KEYS): string {
  return en.chat.conversation(en.roles[role]);
}

/** Send a question and wait for its answer. */
export async function ask(page: Page, question: string) {
  const answers = page.getByRole("article");
  const count = await answers.count();
  await page.getByLabel(en.chat.question).fill(question);
  await page.getByRole("button", { name: en.chat.send }).click();
  await expect(answers).toHaveCount(count + 1);
}

export function chip(page: Page) {
  return page.getByRole("button", { name: /^Open source 1:/ });
}
