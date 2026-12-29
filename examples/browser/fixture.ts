import type { Page } from "playwright";

export default async ({ page }: { page: Page }) => {
  await page.setContent(
    "<title>Workshop</title><main><h1>Workshop times</h1><p>Doors open at 09:30</p></main>",
  );
};
