import { chromium } from "playwright-core";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import assert from "node:assert/strict";
const dir = process.env.FOLIO_SHOTS || "screenshots";
await mkdir(dir, { recursive: true });
const url = process.env.FOLIO_TEST_URL || "http://127.0.0.1:8787/folio/";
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
    height: w <= 390 ? 844 : w === 768 ? 1024 : 950,
  });
  await p.waitForTimeout(65);
};
async function check(name) {
  await p.evaluate(() => document.fonts.ready);
  for (const w of [1920, 1440, 1280, 1024, 768, 390, 320]) {
    await dimensions(w);
    const overflow = await p.evaluate(
      () => document.documentElement.scrollWidth - innerWidth,
    );
    if (overflow) issues.push({ name, w, overflow });
    if (w === 1440)
      await shot(
        name,
        [
          "Summary",
          "Summary-dark",
          "Financials-dark",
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
async function checkStageColors() {
  const colors = async (status) =>
    p
      .locator(`.graph button[data-status="${status}"] small`)
      .evaluateAll((nodes) => nodes.map((n) => getComputedStyle(n).color));
  const completed = await colors("Completed"),
    review = await colors("Requires review");
  assert.ok(completed.length && review.length);
  assert.ok(review.every((c) => !completed.includes(c)));
}
async function checkOverview() {
  const checkText = async (selector, pattern) =>
    assert.match(await p.locator(selector).innerText(), pattern);
  await checkText(".gauge", /51\.3 \/ 100/);
  await checkText(".gauge", /Low 33\.0/);
  await checkText(".policy-pair", /All 11 rules pass/);
  await checkText(".foir", /54\.3%/);
  await checkText(".foir", /32\.2%/);
  await checkText(".foir", /60%/);
  assert.deepEqual(await p.locator(".difference > strong").allTextContents(), [
    "−21.6%",
    "+₹13,000",
    "−65.5%",
  ]);
  await checkText(".amounts", /₹44,759/);
  await checkText(".capacity", /₹17,58,638/);
  const profile = p
    .locator("section")
    .filter({ has: p.getByRole("heading", { name: "Declared profile" }) })
    .last();
  assert.match(await profile.innerText(), /Monthly income\s+₹1,25,000/);
  const bars = await p
    .locator(".bars")
    .evaluateAll((nodes) =>
      nodes.map((node) =>
        Array.from(node.children, (bar) => bar.clientWidth / node.clientWidth),
      ),
    );
  for (const [i, ratio] of [
    98000 / 125000,
    21000 / 8000,
    145000 / 420000,
  ].entries()) {
    assert.ok(Math.abs(bars[i][1] / bars[i][0] - ratio) < 0.04);
  }
  const gap = async () =>
    p
      .locator(".evidence-summary")
      .evaluate(
        (el) =>
          el.nextElementSibling.getBoundingClientRect().top -
          el.getBoundingClientRect().bottom,
      );
  assert.ok(Math.abs((await gap()) - 18) < 1);
  const reason = p.locator(".evidence-summary details").first();
  await reason.locator("summary").press("Enter");
  await reason.locator("p").waitFor();
  assert.ok(Math.abs((await gap()) - 18) < 1);
  await reason.locator("summary").press("Enter");
  await p.evaluate(() => window.scrollTo(0, 0));
}
async function checkSimulator() {
  const sliders = p.locator(".simulator input[type=range]"),
    numbers = p.locator(".simulator input[type=number]");
  const values = () =>
    numbers.evaluateAll((nodes) => nodes.map((x) => x.valueAsNumber));
  const metrics = p.locator(".scenario-metrics");
  const baseline = await metrics.innerText();
  assert.deepEqual(await values(), [1500000, 60, 125000]);
  for (const slider of await sliders.all()) await slider.press("ArrowRight");
  assert.deepEqual(await values(), [1510000, 66, 126000]);
  await metrics.waitFor();
  assert.notEqual(await metrics.innerText(), baseline);
  await go("Use document income (₹98,000)");
  assert.deepEqual(await values(), [1510000, 66, 98000]);
  await metrics.waitFor();
  await go("Compare scenario");
  await p.locator(".scenario-output table").waitFor();
  const emi = p.locator(".scenario-output tbody tr").first().locator("td");
  assert.notEqual(await emi.nth(1).innerText(), await emi.nth(2).innerText());
  await shot("scenario-comparison", true);
  await go("Hide comparison");
  await numbers.nth(1).fill("0");
  await p.getByText(/Enter a positive amount/).waitFor();
  assert.equal(await metrics.count(), 0);
  await go("Reset to the form");
  await metrics.waitFor();
  assert.equal(await metrics.innerText(), baseline);
  assert.deepEqual(await values(), [1500000, 60, 125000]);
  await p.evaluate(() => window.scrollTo(0, 0));
}
async function login(role) {
  await p.goto(url);
  await p.getByRole("button", { name: new RegExp("^" + role) }).click();
  await p.getByText("Underwriting overview").waitFor();
}
try {
  await p.goto(new URL("/?view=signin", url).href);
  assert.equal(new URL(p.url()).pathname, "/folio/");
  await p.goto(new URL("/", url).href);
  await p.locator("[data-workbench-link]:visible").first().click();
  assert.equal(new URL(p.url()).pathname, "/folio/");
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
    if (k === "Review") {
      assert.equal(await p.locator(".difference").count(), 3);
      await p.locator(".repayment").waitFor();
    }
    if (k === "Review")
      await p
        .getByLabel("Action", { exact: true })
        .selectOption("REQUEST_ADDITIONAL_INFO");
    if (k === "Financials") await p.locator(".scenario-metrics").waitFor();
    if (k === "Agents") await p.locator(".graph").waitFor();
    await check(k);
    if (k === "Agents") await checkStageColors();
    if (k === "Summary" || k === "Financials") {
      await go("Dark theme");
      await check(k + "-dark");
      await go("Light theme");
      if (k === "Summary") await checkOverview();
      else await checkSimulator();
    }
  }
  await go("Agents");
  await go("Dark theme");
  await check("dark");
  await checkStageColors();
  await p.locator(".graph button").nth(3).click();
  await p.getByText("Compares the declared", { exact: false }).waitFor();
  await go("Overview");
  await shot("darkhome");
  const sidebar = p.locator("aside");
  assert.equal(await p.locator(".bar .menu-launcher").isVisible(), false);
  await sidebar
    .getByRole("button", { name: "Collapse sidebar" })
    .press("Enter");
  assert.equal(
    await sidebar
      .getByRole("button", { name: "Expand sidebar" })
      .getAttribute("aria-expanded"),
    "false",
  );
  await shot("collapsed");
  await go("Expand sidebar");
  assert.equal(
    await sidebar
      .getByRole("button", { name: "Collapse sidebar" })
      .getAttribute("aria-expanded"),
    "true",
  );
  await dimensions(390);
  await go("Open menu");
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
    await p.goto(url);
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
