import { chromium } from "playwright-core";
import assert from "node:assert/strict";
const b = await chromium.launch({ channel: "chrome" });
const p = await b.newPage({ viewport: { width: 1024, height: 800 } });
p.setDefaultTimeout(6000);
const url = process.env.FOLIO_TEST_URL || "http://127.0.0.1:8787/folio/";
const see = (s) => p.getByText(s, { exact: false }).first().waitFor();
const click = (name) =>
  p.getByRole("button", { name, exact: true }).first().click();
const errors = [];
p.on("pageerror", (e) => errors.push(e.message));
try {
  await p.goto(url);
  await p.route(
    "**/folio/directory",
    (route) => route.fulfill({ status: 503, body: "{}" }),
    { times: 1 },
  );
  await click(/^Loan officer/);
  await see("Service unavailable");
  await p.route(
    "**/folio/directory",
    async (route) => {
      await new Promise((resolve) => setTimeout(resolve, 700));
      await route.continue();
    },
    { times: 1 },
  );
  await click("Retry");
  await see("Loading workspace");
  await see("Underwriting overview");
  await p.locator(".legend button").first().click();
  await see("Reset");
  const tier = await p.getByLabel("risk", { exact: true }).inputValue();
  assert.ok(tier);
  await p.route(
    "**/folio/thread/*",
    (route) => route.fulfill({ status: 403, body: "{}" }),
    { times: 1 },
  );
  await p.locator(".person").first().click();
  await see("does not have access");
  await click("Retry");
  await see("Assessment findings");
  await click("Back");
  assert.equal(await p.getByLabel("risk", { exact: true }).inputValue(), tier);
  await p.keyboard.press("Control+k");
  await p.getByPlaceholder("Applicant name or ID").fill("APP0003");
  await p.locator(".results button").first().click();
  await see("Approved");
  await p.getByRole("heading", { name: "Risk-o-meter" }).waitFor();
  await click("Review");
  await see("Decision history");
  assert.equal(await p.getByLabel("Action", { exact: true }).count(), 0);
  await click("Dark theme");
  await p.reload();
  await see("Sign in to Folio");
  assert.equal(await p.locator("html").getAttribute("data-theme"), "dark");
  assert.deepEqual(errors, []);
  console.log(
    "Loading, 503, 403, retry, chart filters, keyboard search, decided case and theme persistence passed.",
  );
} finally {
  await b.close();
}
