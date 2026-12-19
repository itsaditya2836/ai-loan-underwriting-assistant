// Only run against a disposable, offline demo launched by preview.py.
import { chromium } from "playwright-core";
import assert from "node:assert/strict";
import { fileURLToPath } from "node:url";
const url = process.env.FOLIO_DISPOSABLE_URL;
assert.match(url || "", /^http:\/\/127\.0\.0\.1:\d+\/folio\/$/);
const browser = await chromium.launch({ channel: "chrome" });
const p = await browser.newPage({ viewport: { width: 1280, height: 900 } });
const id = "APP-" + Date.now();
const pdf = (name) =>
  fileURLToPath(
    new URL("../../data/documents/APP0002/" + name + ".pdf", import.meta.url),
  );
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
const click = (name) => button(name).click();
const wait = (s) => p.getByText(s, { exact: false }).first().waitFor();
const fill = (name, value) =>
  p.locator('[name="' + name + '"]').fill(String(value));
const errors = [];
p.on("pageerror", (e) => errors.push(e.message));
p.setDefaultTimeout(9000);
async function login(role) {
  await p.goto(url);
  await p.getByRole("button", { name: new RegExp("^" + role) }).click();
  await wait("Underwriting overview");
}
async function open(role, tab) {
  await login(role);
  await click("Search applications");
  await p.getByPlaceholder("Applicant name or ID").fill(id);
  await p.locator(".results button").first().click();
  await click(tab);
}
async function decision(action, detail, value, expected) {
  await p.getByLabel("Action", { exact: true }).selectOption(action);
  await fill(
    "decision_reason",
    "Synthetic workflow test with independently reviewed evidence.",
  );
  if (detail) await fill(detail, value);
  if (await p.locator("[name=correction_explanation]").count())
    await fill(
      "correction_explanation",
      "Supporting documents warrant a new investigation.",
    );
  await click("Documents");
  await click("Review");
  assert.match(
    await p.locator("[name=decision_reason]").inputValue(),
    /Synthetic workflow/,
  );
  await click("Check decision");
  const modal = p.getByRole("dialog");
  await modal.getByRole("button", { name: /^Record/ }).click();
  assert.equal(await modal.isVisible(), true);
  await modal.getByRole("checkbox").check();
  await modal.getByRole("button", { name: /^Record/ }).click();
  await wait("Review recorded");
  await p
    .locator(".strip")
    .getByText(expected, { exact: true })
    .first()
    .waitFor();
  console.log("Receipt", action);
}
try {
  await login("Loan officer");
  assert.equal(await button("Review queue").count(), 0);
  await click("New application");
  await click("Continue");
  await wait("Applicant details");
  await click("Generate ID");
  assert.match(await p.locator("[name=applicant_id]").inputValue(), /^APP-/);
  await fill("applicant_id", id);
  await fill("name", "Test Applicant");
  await fill("age", 35);
  await fill("employment_years", 7);
  await p.locator("select[name=employment_type]").selectOption("Salaried");
  await click("Continue");
  await wait("Financial profile");
  await click("Overview");
  await click("Resume draft");
  for (const [k, v] of Object.entries({
    loan_amount: 350000,
    loan_tenure: 48,
    credit_score: 755,
    existing_emi: 5000,
    monthly_income: 67000,
    bank_balance: 120000,
  }))
    await fill(k, v);
  await click("Continue");
  const upload = p.locator("input[type=file]");
  await upload.setInputFiles({
    name: "test.pdf",
    mimeType: "application/pdf",
    buffer: Buffer.from("not a pdf"),
  });
  await click("Preview and review");
  await wait("Invalid PDF");
  await click("Remove");
  await upload.setInputFiles([pdf("salary_slip")]);
  await click("Preview and review");
  await wait("Document preview");
  await p.getByRole("checkbox").check();
  // Simulate a lost reply after the server has already registered the profile.
  await p.route(
    "**/api/v1/applicants",
    async (route) => {
      assert.equal((await route.fetch()).status(), 201);
      await route.abort();
    },
    { times: 1 },
  );
  await click("Submit and assess");
  await wait("Connection lost");
  await p.route(
    "**/api/v1/workflows/applications/*/start",
    async (route) => {
      assert.equal((await route.fetch()).status(), 201);
      await route.abort();
    },
    { times: 1 },
  );
  await click("Submit and assess");
  await wait("Application " + id + " submitted");
  await click("Agents");
  await wait("Credit risk");
  console.log("Draft, validation, upload, assessment and agent map passed");
  await click("Documents");
  await p.locator(".paper img").waitFor();
  await click("Financials");
  await fill("loan_amount", 200000);
  await click("Compare scenario");
  await wait("Baseline");
  const download = p.waitForEvent("download");
  await click("Report");
  assert.equal((await download).suggestedFilename(), id + "-decision.pdf");
  await open("Underwriter", "Review");
  await decision(
    "REQUEST_ADDITIONAL_INFO",
    "additional_info_request",
    "Please submit another bank statement.",
    "Additional info requested",
  );
  await open("Loan officer", "Documents");
  await upload.setInputFiles(pdf("bank_statement"));
  await p.getByLabel("I confirm this evidence", { exact: false }).check();
  await click("Upload and reprocess");
  await wait("Evidence reprocessed");
  console.log("Supplementary upload passed");
  await open("Underwriter", "Review");
  await decision(
    "RETURN_TO_PENDING",
    "additional_info_response",
    "Reviewed the new evidence.",
    "Pending",
  );
  await decision("REJECT", null, null, "Rejected");
  await open("Supervisor", "Review");
  await wait("Linked correction");
  await decision(
    "RETURN_FOR_INVESTIGATION",
    "investigation_instructions",
    "Independently verify the submitted evidence.",
    "Investigation required",
  );
  assert.deepEqual(errors, []);
  console.log("Human review, decision and supervisor access passed");
} catch (e) {
  console.error((await p.locator("main").innerText()).slice(-1350), errors);
  throw e;
} finally {
  await browser.close();
}
