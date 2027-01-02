import { spawnSync } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { afterEach, beforeEach, expect, test } from "vitest";

let directory;

beforeEach(() => {
  directory = mkdtempSync(join(tmpdir(), "bundle-"));
  mkdirSync(join(directory, "assets"));
});
afterEach(() => rmSync(directory, { recursive: true }));

function check(target = directory) {
  const script = resolve("scripts/check-bundle.mjs");
  const { status, stderr } = spawnSync(process.execPath, [script, target], { encoding: "utf-8" });
  return [status, stderr.trim()];
}

// Random bytes do not get smaller with gzip.
const write = (name, bytes) => writeFileSync(join(directory, "assets", name), randomBytes(bytes));

test("a build under the limit passes, whatever its other files", () => {
  write("a.js", 1000);
  write("a.css", 200_000);

  expect(check()).toEqual([0, ""]);
});

test("the limit is for the sum of the files", () => {
  write("a.js", 80_000);
  expect(check()[0]).toBe(0);
  write("b.js", 80_000);

  expect(check()).toEqual([1, "FAIL check-bundle: the JavaScript is over the limit"]);
});

test("a missing build or one without JavaScript fails", () => {
  expect(check()[1]).toContain("no JavaScript");
  expect(check(join(directory, "none"))[1]).toContain("no build");
  expect(check()[0]).toBe(1);
});
