import { chromium } from "@playwright/test";

export default async function checkBrowser() {
  try {
    await (await chromium.launch()).close();
  } catch (error) {
    throw new Error(
      `Chromium does not start. Run \`npx playwright install chromium\` in web/.\n${error}`,
    );
  }
}
