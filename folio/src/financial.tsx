import { useEffect, useState } from "react";
import {
  api,
  Dict,
  enc,
  ErrorBox,
  Facts,
  label,
  money,
  Notes,
  pct,
  Tag,
} from "./core";

const measures = [
  ["monthly_income", "Monthly income"],
  ["existing_emi", "Existing EMIs"],
  ["bank_balance", "Bank balance"],
] as const;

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
          {measures.map(([k, name]) => (
            <tr key={k}>
              <td>{name}</td>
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

export function Financials({ c }) {
  const e = c.data.eligibility || {};
  return (
    <div className="stack">
      <Simulator c={c} key={c.profile.applicant_id} />
      <div className={c.breakdown ? "two" : "stack"}>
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
        {c.breakdown && <Repayment c={c} />}
      </div>
      <section className="panel pad">
        <h2>Policy checks</h2>
        <p>{e.policy_version || "No recorded checks"}</p>
        <div className="rule-grid">
          {e.rule_results?.map((r) => (
            <details key={r.rule_id}>
              <summary>
                <Tag value={r.status} /> {r.rule_name}
              </summary>
              <p>{r.reason}</p>
              <Facts
                items={{
                  Observed: r.actual_value,
                  Expected: r.expected_value,
                }}
              />
            </details>
          ))}
        </div>
        <Notes items={e.documentary_rules_failed} title="Failed on documents" />
      </section>
    </div>
  );
}

export function Differences({ c }) {
  const docs = c.data.risk.documentary_basis?.documentary_values || {};
  const rows = measures.flatMap(([key, name]) => {
    const form = c.profile[key],
      doc = docs[key];
    if (
      !Number.isFinite(form) ||
      !Number.isFinite(doc) ||
      Math.abs(doc - form) < 0.5
    )
      return [];
    const change = Math.abs(doc - form);
    const delta =
      (doc > form ? "+" : "−") +
      (key === "existing_emi" || !form
        ? money(change)
        : ((100 * change) / Math.abs(form)).toFixed(1) + "%");
    return [
      {
        name,
        form,
        doc,
        delta,
        scale: Math.max(Math.abs(form), Math.abs(doc)),
      },
    ];
  });
  if (!rows.length) return null;
  return (
    <div className="differences stack">
      <div className="between">
        <h2>What the form said vs what the documents show</h2>
        <span className="tag red">
          {rows.length} {rows.length === 1 ? "differs" : "differ"}
        </span>
      </div>
      {rows.map(({ name, form, doc, delta, scale }) => (
        <div className="difference" key={name}>
          <div>
            <strong>{name}</strong>
            <small>
              <span className="sr">Form </span>
              {money(form)} → <span className="sr">Documents </span>
              {money(doc)}
            </small>
          </div>
          <div className="bars" aria-hidden="true">
            <i style={{ width: (100 * Math.abs(form)) / scale + "%" }} />
            <i style={{ width: (100 * Math.abs(doc)) / scale + "%" }} />
          </div>
          <strong>{delta}</strong>
        </div>
      ))}
      <small className="bar-key">
        <span>Form</span>
        <span>Documents</span>
      </small>
    </div>
  );
}

export function Repayment({ c }) {
  const {
    income,
    on_documents,
    segments,
    short,
    requested,
    capacity,
    over_capacity,
  } = c.breakdown;
  const scale = Math.max(requested, capacity, 1);
  return (
    <section className="panel pad repayment">
      <h2>Where the monthly income goes</h2>
      <p>
        Income {on_documents ? "on documents" : "on the form"}{" "}
        <strong>{money(income)}</strong>
      </p>
      <div className="allocation" aria-hidden="true">
        {segments.slice(0, short ? 2 : 3).map((a) => (
          <i key={a.label} style={{ width: a.pct + "%" }} />
        ))}
      </div>
      <div className={short ? "amounts short" : "amounts"}>
        {segments.map((a, i) => (
          <div className="between" key={a.label}>
            <span>
              {a.label}
              {i === 1 && " · " + c.profile.loan_tenure + " months"}
            </span>
            <strong>{a.text}</strong>
          </div>
        ))}
      </div>
      {requested != null && capacity != null && (
        <div className="capacity">
          <h3>Requested amount vs capacity</h3>
          {[
            [
              "Requested",
              requested,
              over_capacity ? "var(--red)" : "var(--doc-bar)",
            ],
            ["Capacity at the cap", capacity, "var(--accent)"],
          ].map(([name, value, color]) => (
            <div key={name}>
              <div className="between">
                {name}
                <strong style={{ color }}>{money(Math.round(value))}</strong>
              </div>
              <div className="capacity-track" aria-hidden="true">
                <i
                  style={{
                    width: (100 * value) / scale + "%",
                    background: color,
                  }}
                />
              </div>
            </div>
          ))}
          <small>
            Capacity is the largest loan that keeps EMIs within{" "}
            {c.foir?.cap != null
              ? pct(c.foir.cap) + " of income"
              : "the policy cap"}{" "}
            over the same term at the benchmark rate. Living expenses are
            excluded.
          </small>
        </div>
      )}
    </section>
  );
}

function Simulator({ c }) {
  const p = c.profile,
    docIncome =
      c.data.risk.documentary_basis?.documentary_values?.monthly_income;
  const defaults = {
    loan_amount: String(p.loan_amount),
    loan_tenure: String(p.loan_tenure),
    monthly_income: String(p.monthly_income),
  };
  const [values, change] = useState(defaults),
    [compare, toggle] = useState(false);
  const [response, setResponse] = useState<{
    key: string;
    result?: Dict;
    error?: string;
  }>();
  const amount = Number(values.loan_amount),
    tenure = Number(values.loan_tenure),
    income = Number(values.monthly_income);
  const valid =
    amount > 0 &&
    amount <= 1e12 &&
    Number.isInteger(tenure) &&
    tenure >= 6 &&
    tenure <= 360 &&
    values.monthly_income !== "" &&
    income >= 0 &&
    income <= 1e12;
  const key = valid
    ? JSON.stringify({
        loan_amount: amount,
        loan_tenure: tenure,
        monthly_income: income,
      })
    : "";
  const active = response?.key === key ? response : undefined;
  useEffect(() => {
    if (!key) return;
    let current = true;
    // Ignore responses for a previous slider position, including after a tab change.
    const timer = setTimeout(async () => {
      try {
        const result = await api(
          "folio/scenario/" + enc(p.applicant_id),
          JSON.parse(key),
        );
        if (current) setResponse({ key, result });
      } catch (e: any) {
        if (current) setResponse({ key, error: e.message });
      }
    }, 220);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [p.applicant_id, key]);
  const controls = [
    [
      "loan_amount",
      "Loan amount (₹)",
      Math.min(50000, p.loan_amount),
      Math.max(5000000, p.loan_amount),
      10000,
    ],
    [
      "loan_tenure",
      "Tenure (months)",
      Math.min(12, p.loan_tenure),
      Math.max(240, p.loan_tenure),
      p.loan_tenure % 6 ? 1 : 6,
    ],
    [
      "monthly_income",
      "Monthly income (₹)",
      0,
      Math.max(100000, p.monthly_income * 2, docIncome ?? 0),
      1000,
    ],
  ] as const;
  return (
    <section className="panel pad stack simulator">
      <div>
        <div className="between">
          <h2>What-if simulator</h2>
          <span className="tag green">Simulation · not saved</span>
        </div>
        <p>
          Move a slider or type an exact value to recalculate. Other figures
          stay as declared on the form.
        </p>
      </div>
      <div className="scenario-controls">
        {controls.map(([k, name, min, max, step]) => {
          const update = (ev) => change({ ...values, [k]: ev.target.value });
          return (
            <div key={k}>
              <label>
                {name}
                <input
                  name={k}
                  type="number"
                  value={values[k]}
                  onChange={update}
                  required
                  min={k === "loan_tenure" ? 6 : k === "loan_amount" ? 0.01 : 0}
                  max={k === "loan_tenure" ? 360 : 1e12}
                  step={k === "loan_tenure" ? 1 : 0.01}
                />
              </label>
              <input
                aria-label={name}
                type="range"
                min={min}
                max={max}
                step={step}
                value={values[k] || min}
                onChange={update}
              />
            </div>
          );
        })}
      </div>
      <div className="between">
        <div className="actions">
          <button onClick={() => change(defaults)}>Reset to the form</button>
          {docIncome != null && (
            <button
              onClick={() =>
                change({ ...values, monthly_income: String(docIncome) })
              }
            >
              Use document income ({money(docIncome)})
            </button>
          )}
        </div>
        <button
          aria-expanded={compare}
          className="link"
          onClick={() => toggle(!compare)}
        >
          {compare ? "Hide comparison" : "Compare scenario"}
        </button>
      </div>
      <div aria-live="polite" className="scenario-output">
        {!valid ? (
          <p>
            Enter a positive amount, a whole term of 6 to 360 months and a
            non-negative income. The maximum amount and income are ₹1 trillion
            each.
          </p>
        ) : active?.error ? (
          <ErrorBox message={active.error} />
        ) : active?.result ? (
          <ScenarioResults result={active.result} compare={compare} />
        ) : (
          <p>Calculating scenario…</p>
        )}
      </div>
    </section>
  );
}

function ScenarioResults({ result, compare }) {
  const { baseline: b, scenario: s } = result;
  const delta = (
    v: number | null,
    base: number | null,
    format: (x: number) => string,
  ) => {
    if (v == null || base == null) return "—";
    if (v === base) return "No change";
    return (v > base ? "+" : "−") + format(Math.abs(v - base)) + " vs form";
  };
  const metrics = [
    {
      title: "Monthly EMI",
      format: (a) => money(a.emi),
      hint: delta(s.emi, b.emi, money),
    },
    {
      title: "Post-loan FOIR",
      format: (a) => pct(a.post_loan_foir),
      hint:
        delta(
          s.post_loan_foir,
          b.post_loan_foir,
          (x) => Number(x.toFixed(2)) + " pts",
        ) +
        " · cap " +
        pct(s.foir_cap),
      warn: s.post_loan_foir > s.foir_cap,
    },
    {
      title: "Risk score",
      format: (a) => a.risk_score.toFixed(1),
      hint:
        label(s.risk_category) +
        " · " +
        delta(s.risk_score, b.risk_score, (x) => String(Number(x.toFixed(2)))),
    },
    {
      title: "Policy eligibility",
      format: (a) => label(a.eligibility_status),
      hint:
        s.eligibility_status === b.eligibility_status
          ? "No change"
          : "Was " + label(b.eligibility_status),
      warn: s.eligibility_status === "INELIGIBLE",
    },
  ];
  return (
    <div className="stack">
      <div className="scenario-metrics">
        {metrics.map((m) => (
          <div key={m.title} className={m.warn ? "red" : ""}>
            <small>{m.title}</small>
            <strong>{m.format(s)}</strong>
            <small>{m.hint}</small>
          </div>
        ))}
      </div>
      <small>
        Maximum eligible amount at this income{" "}
        <strong>{money(s.max_eligible_amount)}</strong> · {label(s.risk_method)}
      </small>
      {compare && (
        <div className="scroll">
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
                ...metrics,
                {
                  title: "Risk category",
                  format: (a) => label(a.risk_category),
                },
              ].map((m) => (
                <tr key={m.title}>
                  <td>{m.title}</td>
                  <td>{m.format(b)}</td>
                  <td>{m.format(s)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <Notes title="Scenario failures" items={s.rules_failed} />
    </div>
  );
}
