# Three-applicant workflow evaluation

**Run 8 December 2026.** Three synthetic applicants, generated with the project's own document generator, went through the full LangGraph workflow (upload, extraction, verification, fraud, financial, credit risk, decision, human-review pause). I ran each case twice: once with the LLM off, and once with live Gemini (`gemini-3.1-flash-lite`). Script: `scripts/evaluate_three_applicants.py`. Raw output: `results.json`.

## Ground truth and outcome

| Case | What was planted | Expected | System output (LLM off) | Correct? |
| --- | --- | --- | --- | --- |
| A, Priya Raghavan | Nothing; every document agrees with the form | Approve-level, no flags | **APPROVE**, eligible, LOW risk 34.7, no discrepancies, no fraud flags, DTI 24.6% | Yes |
| B, Rohan Mehta | Declared income ₹1,10,000; payslip and bank salary credit ₹82,000 | Manual review naming the income gap | **MANUAL_REVIEW**. Income gap found in both documents (25.5%). Stressed DTI 35.6% vs declared 26.5%. One MEDIUM anomaly flag. | Yes |
| C, Arjun Patil | Income ₹1,50,000 vs ₹62,000 documented; EMI ₹4,000 vs ₹21,000 debited; balance ₹6,00,000 vs ₹38,000; payslip name "Arun Patil"; 18 years employment at age 29 | Never approve; list every problem | **MANUAL_REVIEW**. All five problems caught: four HIGH flags (name, income, hidden EMI, balance) plus the employment-years plausibility flag. "Eligible on declared data, ineligible on documentary data." | Mostly (see weaknesses) |

Detection was 100% on the planted problems: 6 of 6, with zero false flags on the clean case.

## What a loan officer gets that is genuinely useful

* A concrete question list. For example, case C says: "Declared EMI (4,000) diverges from bank_statement.pdf = 21,000 (diff INR 17,000)."
* The same income checked against two independent documents, with percentage gaps.
* A stressed DTI recomputed on documented income (C: 24% declared vs 58% documented). That is the number that actually matters for affordability.
* Declared-vs-documentary eligibility side by side.
* Human sign-off enforced; the system never authorizes a loan.

## Weaknesses found

1. **The headline numbers in case C are misleading.** Eligibility shows ELIGIBLE and risk shows LOW (15.1) because both are computed on the applicant's own declared figures. Even on documented figures the model only moves to 37.1, still LOW. That's because the self-declared credit score of 790 dominates the Random Forest (audit F-18). An officer skimming the top line would see "eligible, low risk" on the worst applicant.
2. **C is MANUAL_REVIEW, not REJECT,** despite four HIGH flags and documentary ineligibility. That's defensible (flags aren't proof), but the recommendation doesn't separate "some doubts" from "fails on its own documents".
3. **The LLM advice that came back was partly wrong.** For case C, the credit-risk advisory said the applicant "demonstrates consistent repayment behavior" and that there was "no significant material uncertainty". Both are false. The LLM is only given the model score and global feature importances, never the discrepancies or the documentary score, so it invented a reassuring story. The case B financial advisory was accurate but only repeated what the rules had already found.
4. **An LLM outage changes the recommendation.** With Gemini returning 503s, case A dropped from APPROVE to MANUAL_REVIEW (DEC-SYS-003, "specialist stages partial"). An agent whose advice call fails marks itself PARTIAL even though its deterministic work finished. That contradicts the rule that the LLM never changes a decision.
5. **The provider was unreliable during the test.** Only 2 of 13 Gemini calls succeeded; the rest were HTTP 503 ("high demand") or timeouts. Groq earlier managed 3 of 6, with the rest failing JSON validation.
6. **Minor:** the outstanding-review list says credit score is "CONSISTENT" across sources, but it only appears on the applicant's own form.

## Recommended fixes, in priority order

1. Lead with documentary figures when they diverge: show documentary eligibility and risk first, with a clear "declared figures not supported by documents" banner.
2. Give the LLM advisors the discrepancy list and the documentary-basis result, and require them to cite them. This is the G1 work, and it stops the "consistent repayment behavior" kind of answer.
3. Don't mark a stage PARTIAL when only the advisory call failed. Record the outage in the audit, but leave the deterministic status alone.
4. Add a rule: HIGH identity or income flags plus documentary ineligibility gives "recommend decline, pending review" rather than plain manual review.
5. Don't report self-declared fields as cross-source CONSISTENT.

## After the fixes (rerun 8 December 2026, evening)

Same three applicants, run offline and live. Live used Gemini with four-key rotation, with Groq as the fallback provider. `results.json` holds this rerun.

| Case | Offline | Live | Change from the first run |
| --- | --- | --- | --- |
| A | APPROVE | APPROVE | An LLM outage no longer drops it to manual review |
| B | MANUAL_REVIEW | MANUAL_REVIEW | Advice now names the ₹1,10,000 vs ₹82,000 gap and labels which sources are independent |
| C | **REJECT** (DEC-ANOM-004) | **REJECT** | Was MANUAL_REVIEW; the officer now sees documentary eligibility and risk first |

What changed:

1. **Key rotation and provider fallback.** An HTTP 429 on one Gemini key retries the same request with the next configured key. That key then rests for `GEMINI_KEY_COOLDOWN_SECONDS`, and the last working key is preferred. When every key is limited, or Gemini is overloaded (503), the request falls back to Groq if fallback is enabled. Every attempt still reserves budget. In the rerun, one request rotated from key 1 to key 2, and several overloaded Gemini calls were answered by Groq.
2. **Outages don't change decisions.** If an advisory call fails, the outage is recorded in the audit, but the agent's status comes only from its deterministic work.
3. **Grounded advice.** The credit-risk and decision advisors now receive the open discrepancies, the documentary-basis score and a note that the credit score is self-declared. Advice that claims a repayment history or bureau data, or that ignores open discrepancies, is withheld and replaced with a note. The verification advisor is told which sources are independent; the loan form isn't. All amounts are labelled INR.
4. **Decline rule DEC-ANOM-004.** A HIGH identity or income contradiction plus documentary ineligibility produces a REJECT recommendation. A human still confirms it. The rule can be switched off in `DecisionPolicy`.
5. **Self-declared fields.** Credit score and employment years are now listed as "self-declared only", not as cross-source agreement.
6. **UI.** When the documents don't support the declared figures, the case summary shows a warning banner. The eligibility and risk cards then lead with the documentary values, with the declared values underneath.

Still open:

* **Credit score dominates the model.** Even on documented figures, applicant C scores 37.1 (LOW), because the self-declared credit score of 790 dominates the Random Forest (F-18). Fixing this needs model work or real bureau data.
* **Groq JSON errors.** Groq still rejects some structured outputs with HTTP 400 `json_validate_failed`; 5 of 13 calls failed in the first rerun. When it happens, the deterministic result stands.
* **Gemini capacity.** `gemini-3.1-flash-lite` returned many 503 "high demand" errors on this day.
