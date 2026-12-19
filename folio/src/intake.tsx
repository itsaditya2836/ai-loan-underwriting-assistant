import { useEffect, useState } from "react";
import { ArrowRight, ArrowLeft, Check } from "lucide-react";
import {
  api,
  useApp,
  Head,
  ErrorBox,
  label,
  enc,
  Notes,
  ApplicantFacts,
  Dict,
  Loading,
  pct,
} from "./core";
import { FilePicker, filesBody } from "./review";
const fields = [
  ["applicant_id", "Application ID"],
  ["name", "Full name"],
  ["age", "Age", 18, 100],
  ["employment_type", "Employment"],
  ["employment_years", "Years employed", 0, 100, "any"],
  ["loan_amount", "Loan amount (₹)", 1, 1e12, 0.01],
  ["loan_tenure", "Tenure (months)", 1],
  ["monthly_income", "Monthly income (₹)", 0, 1e12, 0.01],
  ["existing_emi", "Existing EMI (₹)", 0, 1e12, 0.01],
  ["credit_score", "Declared credit score", 300, 900],
  ["bank_balance", "Bank balance (₹)", 0, 1e12, 0.01],
  ["monthly_expenses", "Monthly expenses (optional)", 0, 1e12, 0.01],
  ["number_of_dependents", "Dependents (optional)", 0, 20],
];
export function Intake() {
  const {
    draft: d,
    setDraft,
    working,
    lock,
    refresh,
    openCase,
    notify,
    user,
    rows,
  } = useApp();
  const [error, err] = useState(""),
    [progress, show] = useState("");
  const step = d.step || 0,
    v = d.values || {},
    files = d.files || [],
    id = v.applicant_id,
    sections = ["Applicant", "Financials", "Documents", "Confirm"];
  const [stage, recordStage] = useState("");
  useEffect(() => {
    if (!progress.startsWith("Running") || !d.thread) return;
    let mounted = true;
    async function poll() {
      try {
        const listing = await api(
          "workflows/threads?application_id=" + enc(id),
        );
        const current = listing.threads.find((t) => t.thread_id === d.thread);
        if (mounted && current)
          recordStage(
            [current.workflow_status, current.current_node]
              .filter(Boolean)
              .map(label)
              .join(" · "),
          );
      } catch {
        /* Keep the start request authoritative. */
      }
    }
    const timer = setInterval(poll, 3000);
    return () => {
      mounted = false;
      clearInterval(timer);
    };
  }, [progress, d.thread]);
  const update = (o) => setDraft((a: Dict) => ({ ...a, ...o }));
  async function next(e) {
    e.preventDefault();
    recordStage("");
    err("");
    lock(true);
    try {
      if (step === 0) {
        if (rows.some((r) => r.applicant_id === id))
          throw Error(
            "This ID is already in the directory. Open the existing case or choose a different ID.",
          );
        update({ step: 1 });
      }
      if (step === 1) {
        show("Checking the profile…");
        const result = await api("folio/validate", v);
        update({ ...result, step: 2, registrationKey: crypto.randomUUID() });
      }
      if (step === 2) {
        show("Classifying documents…");
        const preview = files.length
          ? await api("folio/preview/" + enc(id), filesBody(files))
          : { found: [], missing: user.documents[v.employment_type] };
        update({
          preview,
          step: 3,
          key: crypto.randomUUID(),
          thread: crypto.randomUUID(),
        });
      }
      if (step === 3) {
        if (!d.created) {
          show("Registering application…");
          await api("applicants", d.record, {
            "Idempotency-Key": d.registrationKey,
          });
          update({ created: true });
        }
        if (files.length && !d.uploaded) {
          show("Uploading evidence…");
          await api("applicants/" + enc(id) + "/documents", filesBody(files), {
            "Idempotency-Key": d.key,
          });
          update({ uploaded: true });
        }
        show("Running underwriting. Waiting for the saved workflow…");
        let status: string;
        try {
          const res = await api(
            "workflows/applications/" + enc(id) + "/start",
            {
              thread_id: d.thread,
              use_existing_documents: files.length > 0,
            },
          );
          status = res.status;
        } catch (startError) {
          // The workflow may already be saved even if the start reply was lost.
          const saved = await api("workflows/threads/" + enc(d.thread)).catch(
            () => null,
          );
          if (saved?.thread?.application_id !== id) throw startError;
          status = saved.thread.workflow_status;
        }
        setDraft({});
        await refresh();
        lock(false);
        openCase({ applicant_id: id });
        notify("Application " + id + " submitted · " + label(status));
      }
    } catch (e: any) {
      err(e.message);
    } finally {
      lock(false);
      show("");
    }
  }
  return (
    <>
      <Head
        title="New application"
        sub="This draft stays in the current tab until reload or sign-out."
      />
      <div className="intake panel">
        <div className="steps">
          {sections.map((k, i) => (
            <button
              key={k}
              disabled={
                i >= step || working || (d.created && i < 2) || d.uploaded
              }
              aria-current={i === step ? "step" : undefined}
              onClick={() => update({ step: i })}
            >
              <b>{i < step ? <Check /> : i + 1}</b>
              {k}
            </button>
          ))}
        </div>
        <form className="pad stack" onSubmit={next}>
          <h2>
            {
              [
                "Applicant details",
                "Financial profile",
                "Supporting documents",
                "Review application",
              ][step]
            }
          </h2>
          <fieldset disabled={working}>
            <div className="stack">
              {step < 2 && (
                <>
                  <div className="between">
                    <p>All fields are required unless marked optional.</p>
                    {step === 0 && (
                      <button
                        type="button"
                        onClick={() =>
                          update({
                            values: {
                              ...v,
                              applicant_id:
                                "APP-" +
                                crypto.randomUUID().slice(0, 8).toUpperCase(),
                            },
                          })
                        }
                      >
                        Generate ID
                      </button>
                    )}
                  </div>
                  <div className="formgrid">
                    {fields
                      .slice(step === 0 ? 0 : 5, step === 0 ? 5 : undefined)
                      .map(([k, title, min, max, increment]: any) => {
                        const props = {
                          value: v[k] ?? "",
                          name: k,
                          required: !title.includes("optional"),
                          onChange: (e) =>
                            update({ values: { ...v, [k]: e.target.value } }),
                        };
                        return (
                          <label key={k}>
                            {title}
                            {k === "employment_type" ? (
                              <select {...props}>
                                <option value="">Select employment</option>
                                {Object.keys(user.documents).map((o) => (
                                  <option key={o}>{o}</option>
                                ))}
                              </select>
                            ) : min != null ? (
                              <input
                                type="number"
                                min={min}
                                max={max}
                                step={increment || 1}
                                {...props}
                              />
                            ) : (
                              <input
                                {...props}
                                pattern={
                                  k === "applicant_id"
                                    ? "[A-Za-z0-9_\\-]{3,40}"
                                    : ".*\\S.*"
                                }
                                maxLength={k === "applicant_id" ? 40 : 120}
                              />
                            )}
                            {k === "applicant_id" && (
                              <small>
                                3–40 letters, numbers, hyphens or underscores
                              </small>
                            )}
                          </label>
                        );
                      })}
                  </div>
                </>
              )}
              {step === 2 && (
                <>
                  <p>
                    Expected for {v.employment_type} ·{" "}
                    {user.documents[v.employment_type]?.map(label).join(", ")}.
                    Missing evidence can affect the assessment.
                  </p>
                  <FilePicker
                    files={files}
                    change={(files) => update({ files })}
                  />
                </>
              )}
              {step === 3 && (
                <>
                  <ApplicantFacts profile={d.record} />
                  <Notes title="Profile warnings" items={d.warnings} open />
                  <h3>Document preview</h3>
                  {d.preview.found.map((f) => (
                    <div key={f.filename} className="line">
                      {f.filename}
                      <small>
                        {label(f.type)} · {f.pages} pages ·{" "}
                        {pct(f.confidence * 100)} classification confidence
                      </small>
                    </div>
                  ))}
                  <Notes
                    title="Upload warnings"
                    items={d.preview.warnings}
                    open
                  />
                  <Notes
                    title="Missing documents"
                    items={d.preview.missing.map(label)}
                    open
                  />
                  <label className="check">
                    <input required type="checkbox" />I confirm the details and
                    authorise submission and underwriting for {id}, including
                    any configured AI providers.
                  </label>
                </>
              )}
              {d.created && (
                <p className="note">
                  Profile saved ·{" "}
                  {d.uploaded
                    ? "Evidence uploaded"
                    : "Check evidence before continuing"}
                  . You can also return to Applications after refreshing.
                </p>
              )}
              <div className="between">
                <button
                  type="button"
                  onClick={() => {
                    if (
                      window.confirm(
                        "Clear this tab’s draft? Saved records will remain.",
                      )
                    ) {
                      setDraft({});
                      err("");
                    }
                  }}
                >
                  Clear draft
                </button>
                <div className="actions">
                  {step > 0 && !d.uploaded && (
                    <button
                      type="button"
                      onClick={() => update({ step: step - 1 })}
                    >
                      <ArrowLeft />
                      Back
                    </button>
                  )}
                  <button className="primary">
                    {step === 3
                      ? "Submit and assess"
                      : step === 2
                        ? "Preview and review"
                        : "Continue"}
                    <ArrowRight />
                  </button>
                </div>
              </div>
            </div>
          </fieldset>
          {working && <Loading text={stage || progress} />}
          <ErrorBox message={error} />
        </form>
      </div>
    </>
  );
}
