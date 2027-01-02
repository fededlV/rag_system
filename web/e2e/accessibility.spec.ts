import AxeBuilder from "@axe-core/playwright";
import type { Locator, Page } from "@playwright/test";
import { addKey, ask, chip, conversation, en, expect, KEYS, test } from "./fixtures";

const RULES = ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"];
const WIDTHS = [320, 768, 1280];

/** Each state, and something that must be reachable in it. */
const STATES: Record<string, (page: Page) => Promise<Locator>> = {
  "without a key": async (page) => page.getByLabel(en.keys.label),
  "with an answer and its source": async (page) => {
    await addKey(page, "viewer");
    await ask(page, "long-marker");
    await chip(page).click();
    return page.getByRole("dialog").locator("dd").last();
  },
  "with an abstention": async (page) => {
    await addKey(page, "viewer");
    await ask(page, "uncited-marker");
    return page.getByLabel(en.chat.question);
  },
  "with an error": async (page) => {
    await page.route("**/v1/query", (route) =>
      route.fulfill({
        status: 503,
        headers: { "Retry-After": "60" },
        json: {
          type: "about:blank",
          title: "Overloaded",
          status: 503,
          code: "overloaded",
          request_id: "0123456789abcdef0123456789abcdef",
        },
      }),
    );
    await addKey(page, "viewer");
    await page.getByLabel(en.chat.question).fill("Why?");
    await page.keyboard.press("Enter");
    await expect(page.getByText(en.failures.overloaded)).toBeVisible();
    return page.getByLabel(en.chat.question);
  },
};

for (const [name, prepare] of Object.entries(STATES)) {
  for (const width of WIDTHS) {
    test(`the page ${name} is accessible with ${width} pixels`, async ({ page, problems }) => {
      await page.setViewportSize({ width, height: 800 });
      await page.goto("/");
      const target = await prepare(page);

      await target.scrollIntoViewIfNeeded();
      await expect(target).toBeInViewport();
      const overflow = await page.evaluate(() => {
        const { scrollWidth, clientWidth } = document.documentElement;
        return scrollWidth - clientWidth;
      });
      expect(overflow).toBeLessThanOrEqual(0);
      for (const colorScheme of ["light", "dark"] as const) {
        await page.emulateMedia({ colorScheme });
        const { violations } = await new AxeBuilder({ page }).withTags(RULES).analyze();
        expect(violations.map(({ id, nodes }) => [id, nodes.map((node) => node.html)])).toEqual([]);
      }
      if (name === "with an error") problems.length = 0;
    });
  }
}

for (const width of WIDTHS) {
  test(`the source with ${width} pixels is modal only up to 768`, async ({ page }) => {
    await page.setViewportSize({ width, height: 800 });
    await page.goto("/");
    await addKey(page, "viewer");
    await ask(page, "What does Carllm cost?");
    await chip(page).click();

    const dialog = page.getByRole("dialog");
    expect(await dialog.evaluate((element) => element.matches(":modal"))).toBe(width <= 768);
    if (width <= 768) {
      for (let count = 0; count < 5; count += 1) {
        await page.keyboard.press("Tab");
        const isInside = await dialog.evaluate(
          (element) =>
            document.activeElement === document.body || element.contains(document.activeElement),
        );
        expect(isInside).toBe(true);
      }
    }
    await page.keyboard.press("Escape");
    await expect(dialog).toHaveCount(0);
    await expect(chip(page)).toBeFocused();
  });
}

/** Press Tab until an element has the focus. Every element on the way needs an outline. */
async function tabTo(page: Page, target: Locator) {
  for (let count = 0; count < 40; count += 1) {
    await page.keyboard.press("Tab");
    const outline = await page.evaluate(() => {
      const element = document.activeElement;
      if (!element || element === document.body) return null;
      const { outlineStyle, outlineWidth } = getComputedStyle(element);
      return { name: element.outerHTML.slice(0, 80), outlineStyle, outlineWidth };
    });
    if (outline) {
      const expected = { name: outline.name, outlineStyle: "solid", outlineWidth: "2px" };
      expect(outline).toEqual(expected);
    }
    if (await target.evaluate((element) => element === document.activeElement)) return;
  }
  throw new Error("the keyboard does not reach the element");
}

test("the keyboard is enough for everything", async ({ page }) => {
  await page.goto("/");
  const keyField = page.getByLabel(en.keys.label);
  await tabTo(page, keyField);
  await page.keyboard.insertText(KEYS.viewer);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: conversation("viewer") })).toBeVisible();

  await tabTo(page, page.getByLabel(en.chat.question));
  await page.keyboard.type("What does Carllm cost?");
  await page.keyboard.press("Enter");
  await expect(chip(page)).toBeVisible();
  await tabTo(page, chip(page));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("dialog")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(chip(page)).toBeFocused();

  await tabTo(page, keyField);
  await page.keyboard.insertText(KEYS.hr);
  await page.keyboard.press("Enter");
  await expect(page.getByRole("heading", { name: conversation("hr") })).toBeVisible();
  await tabTo(page, page.getByRole("radio", { name: en.roles.hr }));
  await page.keyboard.press("ArrowUp");
  await expect(page.getByRole("heading", { name: conversation("viewer") })).toBeVisible();

  await tabTo(page, page.getByRole("button", { name: en.keys.remove(en.roles.hr) }));
  await page.keyboard.press("Enter");
  await expect(page.getByRole("radio")).toHaveCount(1);
  await expect(keyField).toBeFocused();

  await tabTo(page, page.getByRole("combobox"));
  await page.keyboard.press("ArrowUp");
  await expect(page.locator("html")).toHaveAttribute("lang", "es");
  await expect(page.getByRole("heading", { name: "Claves de acceso" })).toBeVisible();
});

test("reduced motion stops the animation of a pending answer", async ({ page }) => {
  let release = () => {};
  const released = new Promise<void>((resolve) => {
    release = resolve;
  });
  await page.route("**/v1/query", async (route) => {
    await released;
    await route.continue();
  });
  await page.goto("/");
  await addKey(page, "viewer");
  await page.getByLabel(en.chat.question).fill("What does Carllm cost?");
  await page.keyboard.press("Enter");
  await expect(page.getByText(en.chat.pending)).toBeVisible();
  const animations = () => page.evaluate(() => document.getAnimations().length);

  expect(await animations()).toBe(1);
  await page.emulateMedia({ reducedMotion: "reduce" });
  expect(await animations()).toBe(0);
  release();
  await expect(chip(page)).toBeVisible();
  expect(await animations()).toBe(0);
});
