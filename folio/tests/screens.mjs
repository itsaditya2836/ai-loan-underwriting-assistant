import { chromium } from "playwright-core";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import assert from "node:assert/strict";
const dir = process.env.FOLIO_SHOTS || "screenshots";
await mkdir(dir, { recursive: true });
const url = "http://127.0.0.1:8787/folio/";
const browser = await chromium.launch({ channel: "chrome" });
const p = await browser.newPage({
  viewport: { width: 1440, height: 950 },
  reducedMotion: "reduce",
});
p.setDefaultTimeout(6000);
const issues = [],
  results = [];
p.on("pageerror", (e) => issues.push(e.message));
const button = (name) =>
  p
    .getByRole("button", {
      name:
        name === "Account"
          ? / account$/i
          : name === "Review queue"
            ? /^Review queue/
            : name === "Search applications"
              ? /^Search applications/
              : name,
      exact: true,
    })
    .first();
const go = async (n) => {
  await button(n).click();
  await p.waitForTimeout(250);
};
const shot = async (name, fullPage = false) => {
  await p.screenshot({
    path: dir + "/" + name + ".jpg",
    quality: 89,
    fullPage,
  });
};
const dimensions = async (w) => {
  await p.setViewportSize({
    width: w,
    height: w === 390 ? 844 : w === 768 ? 1024 : 950,
  });
  await p.waitForTimeout(65);
};
async function check(name) {
  await p.evaluate(() => document.fonts.ready);
  for (const w of [1920, 1440, 1280, 1024, 768, 390]) {
    await dimensions(w);
    const overflow = await p.evaluate(
      () => document.documentElement.scrollWidth - innerWidth,
    );
    if (overflow) issues.push({ name, w, overflow });
    if (w === 1440)
      await shot(
        name,
        [
          "Agents",
          "Review",
          "Documents",
          "dark",
          "Financials",
          "Activity",
        ].includes(name),
      );
    if (w === 390 || name === "home")
      await shot(name + "-" + w, w === 390 && name !== "home");
    results.push([name, w, overflow]);
  }
  await dimensions(1440);
  if (!(await p.evaluate(() => !!window.axe)))
    await p.addScriptTag({
      path: createRequire(import.meta.url).resolve("axe-core/axe.min.js"),
    });
  const violations = await p.evaluate(async () =>
    (
      await window.axe.run({
        runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"],
      })
    ).violations.map((v) => [v.id, v.nodes.slice(0, 3).map((n) => n.target)]),
  );
  if (violations.length) issues.push({ name, violations });
  console.log(name, violations.length);
}
async function login(role) {
  await p.goto(url);
  await p.getByRole("button", { name: new RegExp("^" + role) }).click();
  await p.getByText("Underwriting overview").waitFor();
}
try {
  await p.goto(url);
  await p.getByText("Loan officer", { exact: false }).first().waitFor();
  await check("login");
  await login("Loan officer");
  await check("home");
  await go("New application");
  await check("intake");
  await p.locator("[name=applicant_id]").fill("APP-SAMPLE");
  await p.locator("[name=name]").fill("Sample Applicant");
  await p.locator("[name=age]").fill("33");
  await p.locator("[name=employment_years]").fill("7");
  await p.locator("[name=employment_type]").selectOption("Salaried");
  await go("Continue");
  await shot("financial-intake");
  await go("Applications");
  await check("directory");
  await p.getByLabel("Scope").selectOption("Catalogue");
  await go("Next page");
  await go("Previous page");
  await p.getByLabel("Filter applications").fill("no such name");
  await p.getByText("No matching applications.").waitFor();
  await shot("empty");
  await login("Underwriter");
  await go("Review queue");
  await check("queue");
  await go("Agent runs");
  await check("runs");
  await p.keyboard.press("Control+k");
  await p.getByPlaceholder("Applicant name or ID").fill("APP9605");
  await shot("search");
  await p.locator(".results button").first().click();
  await p.getByText("Assessment findings").waitFor();
  for (const k of [
    "Summary",
    "Documents",
    "Agents",
    "Financials",
    "Review",
    "Activity",
  ]) {
    await go(k);
    if (k === "Documents") {
      await p.locator(".paper img").waitFor();
      await p
        .locator(".two details")
        .first()
        .evaluate((el) => (el.open = true));
    }
    if (k === "Review")
      await p
        .getByLabel("Action", { exact: true })
        .selectOption("REQUEST_ADDITIONAL_INFO");
    await check(k);
  }
  await go("Agents");
  await go("Dark theme");
  await check("dark");
  await p.locator(".graph button").nth(3).click();
  await p.getByText("Compares the declared", { exact: false }).waitFor();
  await go("Overview");
  await shot("darkhome");
  await go("Toggle navigation");
  await shot("collapsed");
  await go("Toggle navigation");
  await dimensions(390);
  await go("Toggle navigation");
  await shot("navigation");
  await go("Close menu");
  await dimensions(1440);
  await go("Light theme");
  await login("Supervisor");
  await go("Portfolio");
  await check("portfolio");
  await p.getByLabel("Activity dates").selectOption("30");
  await shot("trends", true);
  await go("Audit history");
  await check("audit");
  await p.getByLabel("Event type").selectOption("Assessment");
  await p.locator(".event summary").first().click();
  await go("Inspect stored assessment");
  await p.getByText("Historical audit snapshot", { exact: false }).waitFor();
  await go("Account");
  await shot("account");
  await go("Sign out");
  await button("Sign in").waitFor();
  if (process.env.FOLIO_TEST_ADMIN_PASSWORD) {
    await p.goto("http://127.0.0.1:18663/folio/");
    await p.getByLabel("Username").fill("demo_admin");
    await p.getByLabel("Password").fill(process.env.FOLIO_TEST_ADMIN_PASSWORD);
    await go("Sign in");
    await go("Administration");
    await check("admin");
  }
} finally {
  await writeFile(
    dir + "/checks.json",
    JSON.stringify({ results, issues }, null, 2),
  );
  console.log(results.length, JSON.stringify(issues));
  await browser.close();
}
assert.deepEqual(issues, []);
