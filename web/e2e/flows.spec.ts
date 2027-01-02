import { execFileSync } from "node:child_process";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import {
  addKey,
  ask,
  chip,
  conversation,
  en,
  expect,
  expectFast,
  KEYS,
  readMeasures,
  test,
} from "./fixtures";

const QUESTION = "What does Carllm cost?";
const squeeze = (text: string) => text.replace(/\s+/g, "");

test("a person asks, checks a source, and switches roles", async ({ page }) => {
  const requests: string[] = [];
  page.on("request", (request) =>
    requests.push(JSON.stringify([request.url(), request.postData(), request.headers()])),
  );
  await page.goto("/");
  await expect(page.getByText("Service: ready")).toBeVisible();
  const icon = await page.locator("link[rel=icon]").getAttribute("href");
  expect(icon).toMatch(/^\/assets\//);
  expect((await page.request.get(icon ?? "")).status()).toBe(200);

  await addKey(page, "viewer");
  await addKey(page, "hr");
  await ask(page, QUESTION);
  await chip(page).click();
  const values = await page.getByRole("dialog").locator("dd").allTextContents();
  const [document = "", , , passage = ""] = values;
  const source = readFileSync(join("..", "knowledge-base", document), "utf-8");
  expect(passage).not.toBe("");
  expect(squeeze(source)).toContain(squeeze(passage));

  await page.getByRole("radio", { name: en.roles.viewer }).click();
  await expect(page.getByRole("heading", { name: conversation("viewer") })).toBeVisible();
  await expect(page.getByRole("dialog")).toHaveCount(0);
  await expect(page.getByText(QUESTION)).toHaveCount(0);
  await ask(page, "What is the salary of a person? uncited-marker");
  await expect(page.getByText(en.answer.abstained)).toBeVisible();
  await expect(chip(page)).toHaveCount(0);

  const questions = requests.filter((request) => request.includes("/v1/query"));
  expect(
    questions.map((request) => [KEYS.hr, KEYS.viewer].find((key) => request.includes(key))),
  ).toEqual([KEYS.hr, KEYS.viewer]);
  expect(requests.filter((request) => /role/i.test(request))).toEqual([]);

  // The last interaction is recorded after its paint.
  await page.waitForTimeout(200);
  const measures = await readMeasures(page);
  console.log("measures of the main flow:", JSON.stringify(measures));
  expectFast(measures);
});

test("a slow handler is recorded and rejected", async ({ page }) => {
  await page.goto("/");
  await page.evaluate(() => {
    document.addEventListener("click", () => {
      const end = performance.now() + 300;
      while (performance.now() < end);
    });
  });

  await page.getByRole("heading", { level: 1 }).click();

  await expect.poll(async () => (await readMeasures(page)).longestEvent).toBeGreaterThan(200);
  const measures = await readMeasures(page);
  expect(() => expectFast(measures)).toThrow();
});

test("an inline script is a violation that fails a test", async ({ page, problems }) => {
  await page.goto("/");
  await page.evaluate(() => {
    const script = document.createElement("script");
    script.textContent = "window.injected = true";
    document.body.append(script);
  });

  await expect.poll(() => problems.join()).toContain("Content Security Policy");
  expect(await page.evaluate(() => "injected" in window)).toBe(false);
  problems.length = 0;
});

test("a revoked key is rejected and keeps its conversation", async ({ page, problems }) => {
  await page.goto("/");
  await addKey(page, "sales");
  await ask(page, QUESTION);
  execFileSync(process.env.E2E_RAG ?? "", ["api-key", "revoke", KEYS.sales.split("_")[1] ?? ""], {
    cwd: process.env.E2E_WORKDIR,
  });

  await page.getByLabel(en.chat.question).fill("And the other products?");
  await page.keyboard.press("Enter");

  await expect(page.getByText(en.failures.unauthorized)).toBeVisible();
  await expect(page.getByText(en.keys.rejectedNotice)).toBeVisible();
  await expect(page.getByRole("button", { name: en.chat.send })).toBeDisabled();
  await expect(page.getByRole("article")).toHaveCount(1);
  expect(problems).toEqual([expect.stringContaining("401")]);
  problems.length = 0;
});

test("an incomplete date stops the question, with Enter and with the button", async ({ page }) => {
  const questions: string[] = [];
  page.on("request", (request) => {
    if (request.url().endsWith("/v1/query")) questions.push(request.postData() ?? "");
  });
  await page.goto("/");
  await addKey(page, "viewer");
  await page.getByLabel(en.chat.date).focus();
  await page.keyboard.type("02");
  await page.getByLabel(en.chat.question).fill("Which contracts are active?");

  await page.keyboard.press("Enter");
  await page.getByRole("button", { name: en.chat.send }).click();
  await expect(page.getByLabel(en.chat.date)).toBeFocused();
  expect(questions).toEqual([]);

  await page.getByLabel(en.chat.date).fill("2026-06-01");
  await page.getByLabel(en.chat.question).press("Enter");
  await expect(page.getByRole("article")).toHaveCount(1);
  expect(questions).toEqual([
    JSON.stringify({ question: "Which contracts are active?", as_of_date: "2026-06-01" }),
  ]);
});

test("nothing is stored, and a reload forgets everything", async ({ page, context }) => {
  await page.goto("/");
  await addKey(page, "viewer");
  await ask(page, QUESTION);
  const url = page.url();

  const stored = await page.evaluate(async () => ({
    local: localStorage.length,
    session: sessionStorage.length,
    databases: (await indexedDB.databases()).length,
    caches: (await caches.keys()).length,
    cookie: document.cookie,
  }));
  expect(stored).toEqual({ local: 0, session: 0, databases: 0, caches: 0, cookie: "" });
  expect(await context.cookies()).toEqual([]);
  expect(new URL(url).pathname + new URL(url).search + new URL(url).hash).toBe("/");
  expect(await page.content()).not.toContain(KEYS.viewer);
  await expect(page.getByLabel(en.keys.label)).toHaveValue("");

  await page.reload();

  await expect(page.getByText(en.keys.noKeys)).toBeVisible();
  await expect(page.getByText(QUESTION)).toHaveCount(0);
  await expect(page.getByRole("radio")).toHaveCount(0);
});

test("hostile text runs nothing and requests nothing", async ({ page }) => {
  await page.goto("/");
  await addKey(page, "viewer");
  await ask(page, "hostile-marker");

  const answer = page.locator(".answer");
  await expect(answer).toContainText("<script>window.hostile = true</script>");
  await expect(answer).toContainText("a picture a link");
  await expect(answer.locator("script, img, a, h1, h2, table, blockquote, pre")).toHaveCount(0);
  expect(await page.evaluate(() => "hostile" in window)).toBe(false);

  // A single line break of the source is visible.
  const [first, second] = await answer
    .locator("p")
    .first()
    .evaluate((element) => {
      const text = element.firstChild as Text;
      return ["first line", "second line"].map((words) => {
        const range = document.createRange();
        const start = text.data.indexOf(words);
        range.setStart(text, start);
        range.setEnd(text, start + words.length);
        const { left, top, height } = range.getBoundingClientRect();
        return { left, top, height };
      });
    });
  if (!first || !second) throw new Error("the lines are missing");
  expect(second.left).toBe(first.left);
  expect(second.top).toBeGreaterThanOrEqual(first.top + first.height / 2);
});
