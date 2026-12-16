import { useState, useEffect } from "react";
import {
  ArrowLeft,
  Download,
  ArrowRight,
  FileSearch,
  GitFork,
  ZoomIn,
  ChevronRight,
  ChevronLeft,
  ShieldCheck,
  Banknote,
  Files,
  Scale,
  ClipboardCheck,
  ScanLine,
  Workflow,
} from "lucide-react";
import {
  employment,
  Row,
  Dict,
  Head,
  useApp,
  useLoad,
  endpoint,
  api,
  enc,
  label,
  money,
  pct,
  date,
  Tag,
  ErrorBox,
  Empty,
  Facts,
  Go,
  Notes,
  Modal,
  Loading,
  terminal,
} from "./core";
import { Review, EvidenceUpload } from "./review";
export function Case({ row }: { row: Row }) {
  const {
    tab,
    setTab,
    returnToList,
    create,
    review,
    working,
    lock,
    refresh,
    notify,
  } = useApp();
  const [c, loading] = useLoad("folio/" + endpoint(row)),
    [error, err] = useState(""),
    [confirm, ask] = useState(""),
    [busy, set] = useState(false);
  const id = row.applicant_id;
  const [visited, visit] = useState(false);
  useEffect(() => {
    if (tab === "Review") visit(true);
  }, [tab]);
  useEffect(() => {
    if (c?.execution.execution_status === "Running") {
      const t = setTimeout(refresh, 4000);
      return () => clearTimeout(t);
    }
  }, [c]);
  if (!c) return loading;
  const { profile: p, thread: t, data: s, execution: x } = c;
  const running = x.execution_status === "Running",
    recovery =
      t.legacy_sync_recoverable ||
      t.reconciliation_pending ||
      x.execution_status === "Recoverable interruption";
  async function execute() {
    ask("");
    lock(true);
    err("");
    try {
      const res = await api(
        recovery
          ? "workflows/threads/" + enc(t.thread_id) + "/recover"
          : "workflows/applications/" + enc(id) + "/start",
        recovery ? {} : { thread_id: crypto.randomUUID() },
      );
      notify("Workflow · " + label(res.status));
      await refresh();
    } catch (e: any) {
      err(e.message);
    } finally {
      lock(false);
    }
  }
  async function pdf() {
    set(true);
    try {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(
        await api("folio/report/" + enc(t.thread_id)),
      );
      a.download = id + "-decision.pdf";
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 30000);
    } catch (e: any) {
      err(e.message);
    } finally {
      set(false);
    }
  }
  const canRun =
    create &&
    (!c.run || x.execution_status === "Failed" || terminal(c.status)) &&
    !running;
  return (
    <>
      <Head
        title={p.name}
        sub={[
          id,
          money(p.loan_amount),
          p.loan_tenure + " months",
          employment(p),
        ].join("   ·   ")}
      >
        <div className="actions">
          <button disabled={working} onClick={returnToList}>
            <ArrowLeft />
            Back
          </button>
          {t.thread_id && s.recommendation && (
            <button disabled={busy} onClick={pdf}>
              <Download />
              Report
            </button>
          )}
          {(
            recovery
              ? t.reconciliation_pending
                ? review
                : create || review
              : canRun
          ) ? (
            <button
              disabled={working}
              className="primary"
              onClick={() =>
                ask(
                  recovery
                    ? "Recover workflow"
                    : c.run
                      ? "Run new assessment"
                      : "Run assessment",
                )
              }
            >
              {recovery
                ? "Recover workflow"
                : c.run
                  ? "Reassess"
                  : "Run assessment"}
            </button>
          ) : (
            tab !== "Review" &&
            c.actions.length > 0 &&
            !running &&
            !working && (
              <button
                disabled={working}
                className="primary"
                onClick={() => setTab("Review")}
              >
                Open review
                <ArrowRight />
              </button>
            )
          )}
        </div>
      </Head>
      {confirm && (
        <Modal title={confirm} close={() => ask("")}>
          <p>
            {confirm} for {id} using the saved profile and available evidence?
            Configured providers may be contacted.
          </p>
          <button className="primary" onClick={execute}>
            Confirm
          </button>
        </Modal>
      )}
      <ErrorBox message={error} />
      <section className="panel strip">
        {[
          [
            "Workflow",
            x.execution_status || (c.run ? "Stored assessment" : "Not started"),
          ],
          ["AI recommendation", s.recommendation],
          ["Policy eligibility", s.eligibility_status],
          ["Human review", c.status],
        ].map(([k, v]) => (
          <div key={k}>
            <small>{k}</small>
            <Tag value={v} />
          </div>
        ))}
      </section>
      {running && (
        <Loading text="Assessment running. Checking the saved workflow…" />
      )}
      {recovery && (
        <div className="note warn">
          Recovery required · {t.legacy_sync_status}. Check the saved workflow
          before further actions.
        </div>
      )}
      {s.errors?.length > 0 && (
        <Notes title="Workflow issues" items={s.errors} open />
      )}
      {c.follow && (
        <div className="note warn">
          {s.additional_info_request ||
            s.investigation_instructions ||
            "Additional evidence required."}
        </div>
      )}
      {s.blocking_factors?.length > 0 && (
        <div className="between warning">
          <strong>
            {s.blocking_factors.length} blocking findings ·{" "}
            {s.review_reasons?.length || 0} review requirements
          </strong>
          {tab !== "Review" ? (
            <button
              className="link"
              disabled={working}
              onClick={() => setTab("Review")}
            >
              Inspect evidence <ArrowRight />
            </button>
          ) : (
            <button
              className="link"
              disabled={working}
              onClick={() => setTab("Documents")}
            >
              Inspect sources <ArrowRight />
            </button>
          )}
        </div>
      )}
      <div className="tabs">
        {[
          "Summary",
          "Documents",
          "Agents",
          "Financials",
          "Review",
          "Activity",
        ].map((k) => (
          <button
            key={k}
            disabled={working}
            aria-pressed={tab === k}
            onClick={() => setTab(k)}
          >
            {k}
          </button>
        ))}
      </div>
      {tab === "Summary" ? (
        <Summary c={c} />
      ) : tab === "Documents" ? (
        <Documents c={c} />
      ) : tab === "Agents" || tab === "Activity" ? (
        <Execution c={c} activity={tab === "Activity"} />
      ) : tab === "Financials" ? (
        <Financials c={c} />
      ) : null}
      {(visited || tab === "Review") && (
        <div hidden={tab !== "Review"}>
          <Review c={c} />
        </div>
      )}
    </>
  );
}
function Risk({ s }) {
  const d = s.risk.documentary_basis;
  return (
    <section className="panel pad stack">
      <div>
        <h2>Repayment risk</h2>
        <p>Score out of 100 · higher means more risk</p>
      </div>
      {[
        ["Documents", d?.risk_score, d?.risk_category],
        ["Application", s.risk_score, s.risk_category],
      ].map(([k, n, v]) => (
        <div key={k}>
          <div className="between">
            {k}
            <strong>
              {n?.toFixed(1) ?? "—"} <Tag value={v} />
            </strong>
          </div>
          <div className="track">
            <i
              style={{
                width: (n || 0) + "%",
                background:
                  v === "HIGH"
                    ? "#d76956"
                    : v === "LOW"
                      ? "var(--accent)"
                      : "#e2ad54",
              }}
            />
          </div>
        </div>
      ))}
      {d?.note && <p>{d.note}</p>}
    </section>
  );
}
function Summary({ c }) {
  const { setTab } = useApp(),
    { data: s, profile: p, package: pkg, explanation: exp } = c;
  const failed = Object.values(s.agent_execution_details || {}).filter(
    (d: any) => d.error || ["FAILED", "UNAVAILABLE"].includes(d.llm_status),
  ).length;
  return (
    <div className="split">
      <div className="stack">
        {c.run ? (
          <section className="panel pad stack">
            <div className="between">
              <h2>Assessment findings</h2>
              <Go onClick={() => setTab("Agents")}>Agent map</Go>
            </div>
            {s.ai_case_summary && (
              <div className="note">AI summary · {s.ai_case_summary}</div>
            )}
            {failed > 0 && (
              <p className="warn note">
                {failed} stages reported processing or advisory issues. Inspect
                the agent map for details.
              </p>
            )}
            {pkg.documents_missing?.length > 0 && (
              <p className="danger note">
                Missing · {pkg.documents_missing.map(label).join(", ")}
              </p>
            )}
            {c.headlines.length > 0 ? (
              <div>
                {c.headlines.map((r, i) => (
                  <details key={i}>
                    <summary>{r.title}</summary>
                    <small>{r.code}</small>
                    <p>{r.text}</p>
                  </details>
                ))}
              </div>
            ) : (
              <Notes title="Recommendation reasons" items={s.reasons} />
            )}
            <Notes items={s.blocking_factors} title="Blocking findings" />
            <Notes items={s.review_reasons} title="Required checks" />
            <Notes items={c.strengths} title="Supporting factors" />
            <Notes items={s.negative_factors} title="Adverse factors" />
            <p>
              Evidence agreement · {pct(s.confidence_pct)}. A human decision is
              required. This workspace cannot disburse loans.
            </p>
          </section>
        ) : (
          <Empty>
            No assessment recorded. An authorised officer can review the profile
            and start a run.
          </Empty>
        )}
        {exp?.factors?.length > 0 && (
          <section className="panel pad">
            <h2>What moved the score</h2>
            <p>{exp.note}</p>
            {exp.factors.map((f, i) => (
              <div className="factor" key={i}>
                <span>
                  {f.label}
                  <small>{label(f.source)}</small>
                </span>
                <div>
                  <i
                    style={{
                      width:
                        (Math.abs(f.points) * 45) /
                          Math.max(
                            ...exp.factors.map((x) => Math.abs(x.points)),
                          ) +
                        "%",
                    }}
                    className={f.points > 0 ? "up" : "down"}
                  />
                </div>
                <b>
                  {f.points > 0 ? "+" : ""}
                  {f.points.toFixed(1)}
                </b>
              </div>
            ))}
          </section>
        )}
      </div>
      <div className="stack">
        {c.run && <Risk s={s} />}
        {c.run && (
          <section className="panel pad">
            <h2>Evidence checks</h2>
            <Facts
              items={{
                Verification: <Tag value={s.document_verification_status} />,
                "Anomaly severity": <Tag value={s.fraud_status} />,
                Conflicts: s.consistency_conflicts?.length,
              }}
            />
            <Go onClick={() => setTab("Documents")}>Compare documents</Go>
          </section>
        )}
        <section className="panel pad">
          <h2>Declared profile</h2>
          <Facts items={p} />
          <small>Credit score is self-declared.</small>
        </section>
      </div>
    </div>
  );
}
export function Comparison({ c }) {
  const { profile: p, data: s } = c,
    d = s.risk.documentary_basis?.documentary_values || {},
    e = s.eligibility || {};
  return (
    <div className="scroll">
      <table>
        <thead>
          <tr>
            <th>Measure</th>
            <th>Form</th>
            <th>Documents</th>
          </tr>
        </thead>
        <tbody>
          {["monthly_income", "existing_emi", "bank_balance"].map((k) => (
            <tr key={k}>
              <td>{label(k)}</td>
              <td>{money(p[k])}</td>
              <td>{money(d[k])}</td>
            </tr>
          ))}
          <tr>
            <td>Existing EMI / income</td>
            <td>{pct(e.dti_ratio)}</td>
            <td>{pct(e.documentary_dti_ratio)}</td>
          </tr>
          <tr>
            <td>All EMIs / income</td>
            <td>{pct(e.post_loan_dti_ratio)}</td>
            <td>{pct(e.documentary_post_loan_dti_ratio)}</td>
          </tr>
        </tbody>
      </table>
      <p>
        Document figures show recorded substitutions and policy ratios only. A
        dash means unavailable.
      </p>
    </div>
  );
}
function Documents({ c }) {
  const { package: pkg, data: s, profile: p } = c,
    { create } = useApp();
  const [files, loading] = useLoad(
      "applicants/" + enc(p.applicant_id) + "/documents",
    ),
    [index, pick] = useState(0);
  if (!files) return loading;
  const docs = files.map((f) => ({
    ...f,
    ...pkg.documents_found?.find((d) => d.filename === f.filename),
  }));
  return (
    <div className="stack">
      {(c.follow || !c.run) && create && <EvidenceUpload c={c} />}
      {pkg.documents_missing?.length > 0 && (
        <div className="note warn">
          Missing · {pkg.documents_missing.map(label).join(", ")}
        </div>
      )}
      <section className="panel pad">
        <div className="between">
          <h2>Document intelligence</h2>
          <Tag value={s.document_verification_status} />
        </div>
        {docs.length ? (
          <>
            <div className="choices">
              {docs.map((d, i) => (
                <button
                  key={i}
                  onClick={() => pick(i)}
                  aria-pressed={index === i}
                >
                  {label(d.document_type || d.filename)}
                  {d.fields?.some((f) => f.status !== "ok") && " · Flagged"}
                </button>
              ))}
            </div>
            <Viewer key={index} doc={docs[index]} id={p.applicant_id} />
          </>
        ) : (
          <Empty>No stored documents available.</Empty>
        )}
      </section>
      <div className="two">
        <section className="panel pad">
          <h2>Evidence comparison</h2>
          <Comparison c={c} />
        </section>
        <section className="panel pad">
          <h2>Verification & anomalies</h2>
          <p>Indicators require investigation and do not establish fraud.</p>
          <Notes items={s.anomaly?.flags} title="Anomaly indicators" />
          <Notes items={s.consistency_conflicts} title="Conflicts" />
          <Notes items={s.resolved_conflicts} title="Resolved conflicts" />
          {[
            "security_warnings",
            "processing_errors",
            "missing_critical_fields",
            "duplicate_documents",
            "unclassified_documents",
          ].map((k) => (
            <Notes key={k} items={pkg[k]} title={label(k)} />
          ))}
          {[
            "missing_fields",
            "ambiguous_fields",
            "invalid_fields",
            "field_conflicts",
          ].map((k) => (
            <Notes
              key={k}
              title={label(k)}
              items={Object.entries(pkg[k] || {}).map(
                ([file, v]) =>
                  file +
                  " · " +
                  (Array.isArray(v)
                    ? v.join(", ")
                    : Object.keys(v || {}).join(", ")),
              )}
            />
          ))}
        </section>
      </div>
    </div>
  );
}
function Viewer({ doc: d, id }) {
  const [page, to] = useState(1),
    [zoom, set] = useState(false),
    [flags, filter] = useState(false);
  const [img, loading] = useLoad(
    "applicants/" +
      enc(id) +
      "/documents/" +
      enc(d.filename) +
      "/pages/" +
      page,
  );
  return (
    <div className="two">
      <div className="preview">
        <div className="between">
          <button
            aria-label="Previous page"
            disabled={page === 1}
            onClick={() => to(page - 1)}
          >
            <ChevronLeft />
          </button>
          {page} / {img?.page_count || d.page_count || 1}
          <button
            aria-label="Next page"
            disabled={page >= (img?.page_count || d.page_count || 1)}
            onClick={() => to(page + 1)}
          >
            <ChevronRight />
          </button>
          <button onClick={() => set(!zoom)}>
            <ZoomIn />
            {zoom ? "Fit" : "Zoom"}
          </button>
        </div>
        <div className="paper">
          {loading || (
            <img
              alt={d.filename + " page " + page}
              style={{ width: zoom ? "175%" : "100%" }}
              src={"data:image/png;base64," + img.image_png_base64}
            />
          )}
        </div>
      </div>
      <div>
        <h3>{d.filename}</h3>
        <p>
          {label(d.processing_status)} · {label(d.extraction_method)} ·{" "}
          {pct(
            d.classification_confidence == null
              ? undefined
              : d.classification_confidence * 100,
          )}{" "}
          classification confidence
        </p>
        <p>
          {label(d.origin_type)} ·{" "}
          {d.is_incorporated ? "Incorporated" : "Not incorporated"}
          {d.superseded_by_filename &&
            " · Superseded by " + d.superseded_by_filename}
        </p>
        <label className="check">
          <input
            type="checkbox"
            checked={flags}
            onChange={() => filter(!flags)}
          />
          Flagged fields only
        </label>
        {d.fields
          ?.filter((f) => !flags || f.status !== "ok")
          .map((f) => (
            <details key={f.field}>
              <summary>
                {f.label} ·{" "}
                {f.money && f.value !== "" && Number.isFinite(Number(f.value))
                  ? money(Number(f.value))
                  : f.value}{" "}
                {f.status !== "ok" && <Tag value={f.status} />}
              </summary>
              <Facts
                items={{
                  "Form value": f.form_value,
                  "Extraction confidence": pct(f.confidence * 100),
                }}
              />
              <p>{f.note}</p>
              <Go onClick={() => to(f.page)}>View page {f.page}</Go>
            </details>
          ))}
        {!d.fields?.some((f) => !flags || f.status !== "ok") && (
          <Empty>No matching extracted fields.</Empty>
        )}
        <small>
          Agreement with the application alone does not verify a field.
        </small>
      </div>
    </div>
  );
}
function Financials({ c }) {
  const { data: s, profile: p } = c,
    e = s.eligibility || {};
  const [result, set] = useState<Dict>(),
    [error, err] = useState(""),
    [busy, wait] = useState(false);
  async function scenario(ev) {
    ev.preventDefault();
    wait(true);
    err("");
    try {
      set(
        await api(
          "folio/scenario/" + enc(p.applicant_id),
          Object.fromEntries(new FormData(ev.currentTarget)),
        ),
      );
    } catch (e: any) {
      err(e.message);
    } finally {
      wait(false);
    }
  }
  return (
    <div className="two">
      <div className="stack">
        <section className="panel pad">
          <h2>Affordability</h2>
          <Comparison c={c} />
          <p>{e.basis_statement}</p>
          <Facts
            items={{
              "Maximum eligible amount": money(e.max_eligible_amount),
              "Policy scope": label(e.assessment_scope),
              "Document eligibility": label(e.documentary_status),
            }}
          />
        </section>
        {c.breakdown && (
          <section className="panel pad">
            <h2>Monthly repayment capacity</h2>
            <p>
              Income · {money(c.breakdown.income)} (
              {c.breakdown.on_documents ? "documents" : "form"})
            </p>
            <div className="allocation">
              {c.breakdown.segments
                .slice(0, c.breakdown.short ? 2 : 3)
                .map((a, i) => (
                  <i key={i} style={{ width: a.pct + "%" }} />
                ))}
            </div>
            <Facts
              items={{
                ...Object.fromEntries(
                  c.breakdown.segments.map((a) => [a.label, a.text]),
                ),
                "Policy cap": pct(c.foir?.cap),
                "Principal at cap": money(c.breakdown.capacity),
              }}
            />
            <small>
              Estimated with the benchmark rate over {p.loan_tenure} months.
              Living expenses are excluded.
            </small>
          </section>
        )}
        <section className="panel pad">
          <h2>Policy checks</h2>
          <p>{e.policy_version || "No recorded checks"}</p>
          {e.rule_results?.map((r) => (
            <details key={r.rule_id}>
              <summary>
                <Tag value={r.status} /> {r.rule_name}
              </summary>
              <p>{r.reason}</p>
              <Facts
                items={{ Observed: r.actual_value, Expected: r.expected_value }}
              />
            </details>
          ))}
          <Notes
            items={e.documentary_rules_failed}
            title="Failed on documents"
          />
        </section>
      </div>
      <section className="panel pad stack">
        <h2>What-if simulator</h2>
        <p>
          Compare a scenario with the declared profile using the current risk
          model and policy. Changes are never saved.
        </p>
        <form
          className="stack"
          onSubmit={scenario}
          onReset={() => set(undefined)}
          onChange={() => set(undefined)}
        >
          {["loan_amount", "loan_tenure", "monthly_income"].map((k) => (
            <label key={k}>
              {label(k)} {k === "loan_tenure" ? "(months)" : "(₹)"}
              <input
                required
                name={k}
                type="number"
                disabled={busy}
                min={k === "loan_tenure" ? 6 : k === "loan_amount" ? 1 : 0}
                step={k === "loan_tenure" ? 1 : 0.01}
                max={k === "loan_tenure" ? 360 : 1e12}
                defaultValue={p[k]}
              />
            </label>
          ))}
          <div className="actions">
            <button type="reset" disabled={busy}>
              Reset
            </button>
            {s.risk.documentary_basis?.documentary_values?.monthly_income !=
              null && (
              <button
                type="button"
                disabled={busy}
                onClick={(ev) => {
                  const form = ev.currentTarget.form!;
                  (
                    form.elements.namedItem(
                      "monthly_income",
                    ) as HTMLInputElement
                  ).value = String(
                    s.risk.documentary_basis.documentary_values.monthly_income,
                  );
                  set(undefined);
                }}
              >
                Use document income
              </button>
            )}
          </div>
          <button disabled={busy} className="primary">
            {busy ? "Comparing…" : "Compare scenario"}
          </button>
        </form>
        <ErrorBox message={error} />
        {result && (
          <>
            <table>
              <thead>
                <tr>
                  <th>Measure</th>
                  <th>Baseline</th>
                  <th>Scenario</th>
                </tr>
              </thead>
              <tbody>
                {[
                  "emi",
                  "post_loan_foir",
                  "eligibility_status",
                  "risk_score",
                  "risk_category",
                ].map((k) => (
                  <tr key={k}>
                    <td>
                      {k === "post_loan_foir" ? "All EMIs / income" : label(k)}
                    </td>
                    {[result.baseline, result.scenario].map((a, i) => (
                      <td key={i}>
                        {k === "emi"
                          ? money(a[k])
                          : k === "post_loan_foir"
                            ? pct(a[k])
                            : a[k]}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
            <small>
              {label(result.scenario.risk_method)} · Policy cap{" "}
              {pct(result.scenario.foir_cap)}
            </small>
            <Notes
              title="Scenario failures"
              items={result.scenario.rules_failed}
            />
          </>
        )}
      </section>
    </div>
  );
}
const nodes: Record<string, [string, any, string]> = {
  initialize_case: [
    "Coordinator",
    Workflow,
    "Initialises the case, shared state and routing.",
  ],
  document_intake: [
    "Document intake",
    Files,
    "Classifies PDFs and extracts fields using text or OCR.",
  ],
  extraction_evaluation: [
    "Extraction quality",
    ScanLine,
    "Checks coverage, ambiguous values and missing evidence before specialist checks.",
  ],
  verification: [
    "Verification",
    ShieldCheck,
    "Compares the declared profile with independent sources.",
  ],
  fraud_investigation: [
    "Anomaly checks",
    FileSearch,
    "Identifies suspicious patterns for investigation. Flags alone cannot establish fraud.",
  ],
  financial_analysis: [
    "Financial analysis",
    Banknote,
    "Assesses current obligations and repayment capacity after the proposed loan.",
  ],
  credit_risk: [
    "Credit risk",
    Scale,
    "Scores risk using the configured model or fallback and available documentary values.",
  ],
  underwriting_decision: [
    "Recommendation",
    ClipboardCheck,
    "Combines policy results and specialist findings for human review.",
  ],
  human_review_interrupt: [
    "Human review",
    GitFork,
    "Pauses for an authorised reviewer. Follow-up evidence returns to extraction. Approval routes through re-verification and a new recommendation. Rejection goes to finalisation.",
  ],
};
function Execution({ c, activity }) {
  const t = c.thread,
    s = c.data;
  const [h, loading] = useLoad(
    t.thread_id ? "workflows/threads/" + enc(t.thread_id) + "/history" : "",
  );
  const [selected, choose] = useState("credit_risk");
  if (!t.thread_id)
    return (
      <section className="panel pad">
        <h2>Stored run · {c.run || "None"}</h2>
        {Object.entries(s.agent_execution_details || {}).map(([k, d]: any) => (
          <p key={k}>
            {label(k)} · {label(d.status)}
          </p>
        ))}
        <Empty>No workflow thread recorded.</Empty>
      </section>
    );
  if (!h) return loading;
  const events = h.execution_events;
  if (activity)
    return (
      <div className="split">
        <section className="panel pad">
          <h2>Case timeline</h2>
          <p>Newest first · {h.timeline_events.length} events</p>
          {[...h.timeline_events]
            .sort((a, b) => Date.parse(b.timestamp) - Date.parse(a.timestamp))
            .map((a, i) => (
              <details key={i} className="event">
                <summary>
                  {label(a.actor)} <Tag value={a.status} />
                  <small>
                    {date(a.timestamp)} · {label(a.event_type)}
                  </small>
                </summary>
                <p>{a.summary}</p>
                <p>{typeof a.details === "string" ? a.details : ""}</p>
              </details>
            ))}
        </section>
        <div className="stack">
          <section className="panel pad">
            <h2>Trace details</h2>
            <Facts
              items={{
                Thread: t.thread_id,
                Run: c.run,
                "Started by": t.initiated_by_username,
                Updated: date(t.updated_at),
                Checkpoint: label(t.current_node),
                "Audit sync": label(t.legacy_sync_status),
                "Parent thread": t.parent_thread_id,
              }}
            />
          </section>
          <Budget id={c.profile.applicant_id} />
        </div>
      </div>
    );
  const event = (k) => events.filter((e) => e.node_name === k).at(-1),
    detail = s.agent_execution_details?.[selected],
    e = event(selected);
  const status = (k) =>
    event(k)?.status ||
    s.agent_execution_details?.[k]?.status ||
    (k === "human_review_interrupt" ? c.status : null);
  const node = (k) => {
    const [name, Icon] = nodes[k];
    return (
      <button key={k} aria-pressed={selected === k} onClick={() => choose(k)}>
        <Icon />
        <span>
          {name}
          <small>{label(status(k))}</small>
        </span>
      </button>
    );
  };
  const out = {
    initialize_case: { Workflow: label(t.workflow_status) },
    document_intake: {
      Documents: c.package.documents_found?.length,
      OCR: c.package.ocr_used ? "Used" : "—",
    },
    extraction_evaluation: {
      Processing: label(c.package.processing_status),
      "Missing documents":
        c.package.documents_missing?.map(label).join(", ") || "—",
    },
    verification: {
      Verification: label(s.document_verification_status),
      Conflicts: s.consistency_conflicts?.length,
    },
    fraud_investigation: {
      Severity: label(s.fraud_status),
      Indicators: s.anomaly?.flags?.length,
    },
    financial_analysis: {
      "All EMIs / income · form": pct(s.eligibility?.post_loan_dti_ratio),
      "All EMIs / income · documents": pct(
        s.eligibility?.documentary_post_loan_dti_ratio,
      ),
    },
    credit_risk: {
      Method: label(s.risk.method),
      "Form score": s.risk_score,
      "Document score": s.risk.documentary_basis?.risk_score,
    },
    underwriting_decision: {
      Recommendation: label(s.recommendation),
      "Evidence agreement": pct(s.confidence_pct),
    },
    human_review_interrupt: {
      Review: label(c.status),
      Outcome: label(s.human_decision_outcome),
    },
  };
  return (
    <div className="split">
      <section className="panel pad">
        <h2>Agent workflow</h2>
        <p>
          Primary route · Select a stage to inspect its latest record. A dash
          means no reported status.
        </p>
        <div className="graph">
          <div>
            {node("initialize_case")}
            {node("document_intake")}
            {node("extraction_evaluation")}
          </div>
          <small>Parallel specialist checks</small>
          <div className="parallel">
            {node("verification")}
            {node("fraud_investigation")}
            {node("financial_analysis")}
          </div>
          <small>Specialist results join</small>
          <div>
            {node("credit_risk")}
            {node("underwriting_decision")}
            {node("human_review_interrupt")}
          </div>
        </div>
        <p>Current checkpoint · {label(t.current_node)}</p>
        <details>
          <summary>Recorded execution order · {events.length}</summary>
          {events.map((a) => (
            <div className="line" key={a.execution_id}>
              {label(a.node_name || a.agent_id)} · {label(a.status)}
              <small>
                {date(a.started_at)} · {a.routing_decision}{" "}
                {a.duration_ms != null && a.duration_ms + " ms"}
              </small>
            </div>
          ))}
        </details>
      </section>
      <section className="panel pad stack" aria-live="polite">
        <div className="between">
          <h2>{nodes[selected][0]}</h2>
          <Tag value={status(selected)} />
        </div>
        <p>{nodes[selected][2]}</p>
        <Facts items={out[selected]} />
        {selected === "credit_risk" && s.risk.documentary_basis && (
          <p>{s.risk.documentary_basis.note}</p>
        )}
        <Facts
          items={{
            Duration:
              (e?.duration_ms ?? detail?.duration_ms) != null
                ? (e?.duration_ms ?? detail.duration_ms) + " ms"
                : "—",
            Attempt: e?.attempt_number,
            Route: label(e?.routing_decision),
            "LLM advisory": label(detail?.llm_status),
            "Fallback used":
              e?.fallback_used || detail?.llm_fallback_used
                ? "Yes"
                : e
                  ? "No"
                  : "—",
          }}
        />
        {(detail?.error || e?.error_message) && (
          <div className="note warn">{detail?.error || e.error_message}</div>
        )}
        <Notes
          title="Model advisory"
          items={s.advisory_summaries?.filter((a) => a.agent_id === selected)}
          open
        />
        <Notes
          title="Findings"
          items={
            selected === "fraud_investigation"
              ? s.anomaly?.flags
              : selected === "verification"
                ? s.consistency_conflicts
                : selected === "underwriting_decision"
                  ? s.reasons
                  : null
          }
        />
      </section>
    </div>
  );
}
function Budget({ id }) {
  const [data, loading] = useLoad(
    "workflows/applications/" + enc(id) + "/budget",
  );
  return (
    <section className="panel pad">
      <h2>Provider activity</h2>
      {loading || (
        <>
          <Facts
            items={{
              Budget: label(data.budget_status),
              "Active calls": data.active_calls,
              "Total tokens": data.total_tokens,
              "Cost basis (USD)": data.committed_total_usd,
            }}
          />
          {data.reservations.map((r) => (
            <p key={r.reservation_id}>
              {r.provider} · {r.model} · {label(r.status)}{" "}
              {r.is_fallback && "· fallback"}
            </p>
          ))}
        </>
      )}
    </section>
  );
}
