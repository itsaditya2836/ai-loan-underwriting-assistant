import { useState } from "react";
import {
  ArrowUpRight,
  Plus,
  ArrowRight,
  ChevronRight,
  Search,
  ChevronLeft,
  Layers,
  Clock3,
  CheckCheck,
} from "lucide-react";
import {
  Row,
  useApp,
  employment,
  active,
  stage,
  label,
  pending,
  priority,
  risk,
  urgent,
  money,
  Tag,
  Avatar,
  Go,
  Head,
  Empty,
  matches,
  useLoad,
  date,
  Facts,
} from "./core";
function Table({ rows, runs = false }: { rows: Row[]; runs?: boolean }) {
  const { openCase, page } = useApp();
  if (!rows.length) return <Empty>No matching applications.</Empty>;
  return (
    <div className="scroll">
      <table className="cases">
        <thead>
          <tr>
            {[
              "Applicant",
              "Loan amount",
              runs ? "Workflow" : "Recommendation",
              "Risk · docs / form",
              runs ? "Last update" : "Human review",
              "",
            ].map((t) => (
              <th key={t}>{t}</th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr
              key={r.applicant_id}
              onClick={() => openCase(r, runs ? "Agents" : "Summary")}
            >
              <td>
                <button className="person">
                  <Avatar name={r.name} />
                  <span>
                    {r.name}
                    <small>{r.applicant_id}</small>
                    {page === "Review queue" && (
                      <small className="focus">
                        {r.follow
                          ? "Evidence follow-up"
                          : r.fraud_severity === "HIGH"
                            ? "High anomaly severity"
                            : r.blocking
                              ? r.blocking + " blocking findings"
                              : risk(r) === "HIGH"
                                ? "High repayment risk"
                                : ""}
                      </small>
                    )}
                  </span>
                </button>
              </td>
              <td>{money(r.loan_amount)}</td>
              <td>{runs ? r.execution_status : label(r.recommendation)}</td>
              <td>
                <span className="pair">
                  {label(r.doc_risk)} / {label(r.risk_category)}
                </span>
              </td>
              <td>
                {runs ? (
                  date(r.updated_at)
                ) : (
                  <Tag
                    value={
                      ["Decided", "With reviewer", "Follow-up"].includes(
                        stage(r),
                      )
                        ? r.human_review_status
                        : stage(r)
                    }
                  />
                )}
              </td>
              <td>
                <ChevronRight />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
function Chart({ rows, by, title, sub, colors }) {
  const { go } = useApp();
  const groups = [...new Set<string>(rows.map(by))]
    .map((k) => ({ k, n: rows.filter((r) => by(r) === k).length }))
    .sort((a, b) => b.n - a.n);
  let a = 0;
  return (
    <section className="panel pad">
      <h2>{title}</h2>
      <p>{sub}</p>
      <div className="chart">
        <div className="ring">
          <svg viewBox="0 0 120 120" aria-hidden>
            {groups.map(({ k, n }, i) => {
              const size = (n / rows.length) * 100,
                pos = a;
              a += size;
              return (
                <circle
                  key={k}
                  cx="60"
                  cy="60"
                  r="50"
                  pathLength="100"
                  stroke={
                    colors[k] ||
                    ["#5485bc", "#956baa", "#cca456", "#63777a"][i % 4]
                  }
                  strokeDasharray={
                    Math.max(0, size - (groups.length === 1 ? 0 : 0.65)) +
                    " 100"
                  }
                  strokeDashoffset={-pos}
                />
              );
            })}
          </svg>
          <div>
            {rows.length}
            <small>Cases</small>
          </div>
        </div>
        <div className="legend">
          {groups.map(({ k, n }, i) => (
            <button
              key={k}
              onClick={() =>
                go("Applications", {
                  [by === risk ? "risk" : by === stage ? "stage" : "rec"]: k,
                })
              }
            >
              <i
                style={{
                  background:
                    colors[k] ||
                    ["#5485bc", "#956baa", "#cca456", "#63777a"][i % 4],
                }}
              />
              {label(k)}
              <b>{n}</b>
              <small>{Number(((n / rows.length) * 100).toFixed(1))}%</small>
            </button>
          ))}
        </div>
      </div>
    </section>
  );
}
const rec = (r: Row) => r.recommendation || "Unavailable";
export function Overview() {
  const { go, rows, review, create, page, updated, draft } = useApp(),
    all: Row[] = rows.filter(active),
    open = all.filter(pending),
    final = all.filter((r) => stage(r) === "Decided"),
    portfolio = page === "Portfolio";
  const total = all.reduce((a, r) => a + r.loan_amount, 0);
  const work = review
    ? open.sort((a, b) => priority(b) - priority(a))
    : [...all].sort((a, b) => Number(!!b.follow) - Number(!!a.follow));
  const metrics: [string, Row[], any, any, string][] = [
    ["Applications", all, Layers, {}, "Tracked cases"],
    [
      "Awaiting review",
      open,
      Clock3,
      { mode: "Open" },
      open.filter(urgent).length + " flagged or elevated",
    ],
    [
      "Decided",
      final,
      CheckCheck,
      { stage: "Decided" },
      final.filter((r) => r.human_review_status === "APPROVED").length +
        " approved",
    ],
  ];
  return (
    <>
      <Head
        title={portfolio ? "Portfolio" : "Underwriting overview"}
        sub={
          (portfolio
            ? "All accessible cases"
            : review
              ? "Review workload"
              : "Your applications") +
          " · Updated " +
          updated
        }
      >
        {!portfolio && create ? (
          <button className="primary" onClick={() => go("New application")}>
            <Plus />
            {draft.values ? "Resume draft" : "New application"}
          </button>
        ) : (
          <button className="primary" onClick={() => go("Review queue")}>
            Review queue
            <ArrowRight />
          </button>
        )}
      </Head>
      <div className="metrics panel">
        <div className="amount">
          <WavesLocal />
          <span>Total requested</span>
          <strong>{money(total)}</strong>
          <small>Across {all.length} applications</small>
        </div>
        {metrics.map(([title, list, Icon, f, caption]) => (
          <button key={title} onClick={() => go("Applications", f)}>
            <span>
              <Icon />
              {title}
            </span>
            <strong>{list.length}</strong>
            <small>{caption}</small>
            <ArrowUpRight />
          </button>
        ))}
      </div>
      {all.length ? (
        <>
          <div className="two">
            <Chart
              title="Risk distribution"
              sub="Document score where available, otherwise form"
              by={risk}
              rows={all}
              colors={{
                LOW: "#268471",
                MEDIUM: "#efb557",
                HIGH: "#d76b51",
                BORDERLINE: "#8882ba",
                Unscored: "#a1aaa9",
              }}
            />
            {portfolio ? (
              <Chart
                title="Recommendations"
                sub="Advisory outcomes before human review"
                rows={all}
                by={rec}
                colors={{
                  APPROVE: "#268471",
                  MANUAL_REVIEW: "#efb557",
                  REJECT: "#d76b51",
                }}
              />
            ) : (
              <section className="panel pad">
                <div className="between">
                  <h2>Agent workflow</h2>
                  <Go onClick={() => go("Agent runs")}>View runs</Go>
                </div>
                <p>Latest workflow stage per application</p>
                <div className="stages">
                  {[
                    ...new Set([
                      ...all.map(stage),
                      "Not started",
                      "Running",
                      "With reviewer",
                      "Decided",
                    ]),
                  ].map((k) => {
                    const n = all.filter((r) => stage(r) === k).length;
                    return (
                      <button
                        key={k}
                        disabled={!n}
                        onClick={() => go("Applications", { stage: k })}
                      >
                        <span>{k}</span>
                        <div>
                          <i style={{ width: (n / all.length) * 100 + "%" }} />
                        </div>
                        <b>{n}</b>
                      </button>
                    );
                  })}
                </div>
              </section>
            )}
          </div>
          {portfolio && (
            <section className="panel pad">
              <h2>Exposure by employment</h2>
              <p>Requested principal, including unresolved applications</p>
              <div className="stages">
                {[...new Set(all.map(employment))].map((k) => {
                  let n = all
                    .filter((r) => employment(r) === k)
                    .reduce((s, r) => s + r.loan_amount, 0);
                  return (
                    <button
                      key={k}
                      onClick={() => go("Applications", { employment: k })}
                    >
                      <span>{k}</span>
                      <div>
                        <i style={{ width: (n / total) * 100 + "%" }} />
                      </div>
                      {money(n)}
                    </button>
                  );
                })}
              </div>
            </section>
          )}
          {portfolio && <Trends />}
          <section className="panel">
            <div className="between title">
              <h2>
                {portfolio
                  ? "Decided applications"
                  : review
                    ? "Priority reviews"
                    : "Recent applications"}
              </h2>
              <Go
                onClick={() =>
                  go(
                    review && !portfolio ? "Review queue" : "Applications",
                    portfolio ? { stage: "Decided" } : {},
                  )
                }
              >
                View all
              </Go>
            </div>
            <Table rows={(portfolio ? final : work).slice(0, 5)} />
          </section>
        </>
      ) : (
        <Empty>No applications in your workspace yet.</Empty>
      )}
    </>
  );
}
function WavesLocal() {
  return (
    <svg
      viewBox="0 0 300 160"
      className="waves"
      preserveAspectRatio="none"
      aria-hidden
    >
      {Array.from({ length: 30 }, (_, i) => (
        <path
          key={i}
          d={`M10 ${180 + i * 2} Q130 ${180 - i * 3} 210 ${110 + i * 3} T320 ${-30 + i * 6}`}
          stroke="currentColor"
          fill="none"
        />
      ))}
    </svg>
  );
}
function Pager({ index, total, set }) {
  return (
    <div className="pager">
      <small>
        {total ? index * 10 + 1 : 0}–{Math.min(index * 10 + 10, total)} of{" "}
        {total}
      </small>
      <button
        disabled={!index}
        aria-label="Previous page"
        onClick={() => set(index - 1)}
      >
        <ChevronLeft />
      </button>
      <button
        disabled={(index + 1) * 10 >= total}
        aria-label="Next page"
        onClick={() => set(index + 1)}
      >
        <ChevronRight />
      </button>
    </div>
  );
}
export function Directory() {
  const { rows, page, filter: f, filterBy, create, go } = useApp(),
    queue = page === "Review queue",
    runs = page === "Agent runs";
  const all: Row[] = rows.filter((r) =>
    queue
      ? pending(r)
      : runs
        ? !!r.thread_id
        : f.mode === "Catalogue"
          ? !active(r)
          : f.mode === "Open"
            ? pending(r)
            : active(r),
  );
  const update = (key, v) => filterBy({ ...f, [key]: v, index: 0 });
  const fields = {
    stage,
    risk,
    rec,
    employment,
    status: (r) => r.human_review_status || "Unavailable",
  };
  const list = all.filter(
    (r) =>
      matches(r, f.q || "") &&
      Object.entries(fields).every(([k, fn]) => !f[k] || fn(r) === f[k]) &&
      (!f.flagged || urgent(r)),
  );
  const sort = f.sort || (queue ? "Priority" : "Most recent");
  list.sort((a, b) =>
    sort === "Priority"
      ? priority(b) - priority(a)
      : sort === "Amount"
        ? b.loan_amount - a.loan_amount
        : sort === "Name"
          ? a.name.localeCompare(b.name)
          : (b.updated_at || b.created_at || "").localeCompare(
              a.updated_at || a.created_at || "",
            ),
  );
  const index = Math.min(
    f.index || 0,
    Math.max(0, Math.ceil(list.length / 10) - 1),
  );
  return (
    <>
      <Head
        title={page}
        sub={
          queue
            ? "Priority puts follow-ups first, then high anomaly severity, high risk and blocking findings."
            : runs
              ? "Latest thread per application. Select a row to explore the agent map."
              : "Search submitted applications or browse unused synthetic profiles."
        }
      >
        {!queue && !runs && create && (
          <button className="primary" onClick={() => go("New application")}>
            <Plus />
            New application
          </button>
        )}
      </Head>
      <section className="panel">
        <div className="filters">
          <div className="fieldsearch">
            <Search />
            <input
              aria-label="Filter applications"
              placeholder="Name or application ID"
              value={f.q || ""}
              onChange={(e) => update("q", e.target.value)}
            />
          </div>
          {!queue && !runs && (
            <select
              aria-label="Scope"
              value={f.mode || "Tracked"}
              onChange={(e) => filterBy({ mode: e.target.value })}
            >
              {["Tracked", "Open", "Catalogue"].map((x) => (
                <option key={x}>{x}</option>
              ))}
            </select>
          )}
          <select
            aria-label="Sort"
            value={sort}
            onChange={(e) => update("sort", e.target.value)}
          >
            {["Most recent", "Priority", "Name", "Amount"].map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
          <button className="link" onClick={() => filterBy({})}>
            Reset
          </button>
        </div>
        <div className="filters secondary">
          {Object.entries(fields).map(([k, fn], i) => (
            <select
              key={k}
              aria-label={k}
              value={f[k] || ""}
              onChange={(e) => update(k, e.target.value)}
            >
              <option value="">
                {
                  [
                    "All stages",
                    "All risk tiers",
                    "All recommendations",
                    "Employment",
                    "Review status",
                  ][i]
                }
              </option>
              {[...new Set(all.map(fn))].map((x) => (
                <option key={x} value={x}>
                  {label(x)}
                </option>
              ))}
            </select>
          ))}
          <label className="check">
            <input
              type="checkbox"
              checked={!!f.flagged}
              onChange={(e) => update("flagged", e.target.checked)}
            />
            Priority only
          </label>
        </div>
        <Table rows={list.slice(index * 10, index * 10 + 10)} runs={runs} />
        <Pager
          index={index}
          total={list.length}
          set={(i) => filterBy({ ...f, index: i })}
        />
      </section>
      <p>
        Risk filters use the document tier when available, then the form tier. A
        dash means no recorded value.
      </p>
    </>
  );
}
export function Audit() {
  const { rev, rows, review, openCase, filter: f, filterBy } = useApp();
  const [runs, loading] = useLoad("audit/runs?summary=true&limit=500", rev),
    [events, err] = useLoad(review ? "audit/reviews?limit=500" : "", rev);
  if (!runs || (review && !events)) return loading || err;
  const activity = [
    ...runs.map((r) => ({
      id: r.application_id,
      at: r.timestamp,
      type: "Assessment",
      who: "Underwriting workflow",
      status: r.pipeline_status,
      details: r,
    })),
    ...(events || []).map((r) => ({
      id: r.application_id,
      at: r.review_timestamp,
      type: "Review",
      who: r.reviewer_username || r.reviewer_id,
      status: r.action,
      details: r,
    })),
    ...rows
      .filter((r) => r.thread_id)
      .map((r) => ({
        id: r.applicant_id,
        at: r.updated_at,
        type: "Latest checkpoint",
        who: "Workflow",
        status: r.execution_status,
        details: {
          thread: r.thread_id,
          run: r.latest_run_id,
          review: r.human_review_status,
        },
      })),
  ]
    .filter(
      (a) =>
        (!f.kind || f.kind === a.type) &&
        [a.id, a.who, a.status, a.details.run_id, a.details.source_run_id]
          .join(" ")
          .toLowerCase()
          .includes((f.q || "").toLowerCase()),
    )
    .sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  const i = f.index || 0;
  return (
    <>
      <Head
        title="Audit history"
        sub="Latest 500 records per source in your scope. Open a case for individual agent events."
      />
      <section className="panel pad">
        <div className="filters">
          <input
            aria-label="Filter events"
            placeholder="Case, actor, action or run ID"
            value={f.q || ""}
            onChange={(e) => filterBy({ ...f, q: e.target.value, index: 0 })}
          />
          <select
            aria-label="Event type"
            value={f.kind || ""}
            onChange={(e) => filterBy({ ...f, kind: e.target.value, index: 0 })}
          >
            <option value="">All events</option>
            <option>Latest checkpoint</option>
            <option>Assessment</option>
            {review && <option>Review</option>}
          </select>
        </div>
        {activity
          .slice(i * 10, i * 10 + 10)
          .map(({ id, at, type, who, status, details }, j) => {
            const row = rows.find((r) => r.applicant_id === id);
            return (
              <details key={id + at + type + j} className="event">
                <summary>
                  {id} · {type} <Tag value={status} />
                  <small>
                    {date(at)} · {who}
                  </small>
                </summary>
                <Facts
                  items={Object.fromEntries(
                    Object.entries(details).filter(
                      ([k, v]) =>
                        v != null &&
                        typeof v !== "object" &&
                        !k.includes("user_id"),
                    ),
                  )}
                />
                {type === "Assessment" && <AuditRun id={details.run_id} />}
                {row && (
                  <Go onClick={() => openCase(row, "Activity")}>
                    Latest case activity
                  </Go>
                )}
              </details>
            );
          })}
        {!activity.length && <Empty>No matching events.</Empty>}
        <Pager
          index={i}
          total={activity.length}
          set={(index) => filterBy({ ...f, index })}
        />
      </section>
    </>
  );
}
export function Admin() {
  const { rev } = useApp(),
    [users, loading] = useLoad("users", rev),
    [services, error] = useLoad("integrations/status", rev),
    [health] = useLoad("health", rev);
  return (
    <>
      <Head
        title="Administration"
        sub="Read-only account and integration status"
      />
      <div className="two">
        <section className="panel pad">
          <h2>System status</h2>
          <p>API · {health?.status || "Unavailable"}</p>
          {error ||
            services.map((s) => (
              <details key={s.service_name}>
                <summary>
                  {label(s.service_name)} <Tag value={s.status} />
                </summary>
                <p>{s.details}</p>
                <small>
                  {label(s.mode)} · {date(s.checked_at)}
                </small>
              </details>
            ))}
        </section>
        <section className="panel pad">
          <h2>Workspace accounts</h2>
          {loading ||
            users.map((u) => (
              <div key={u.username} className="between line">
                <div>
                  {u.full_name || u.username}
                  <small>
                    {u.username} · {label(u.role)}
                  </small>
                </div>
                <Tag
                  value={
                    u.is_locked ? "Locked" : u.is_active ? "Active" : "Inactive"
                  }
                />
              </div>
            ))}
        </section>
      </div>
    </>
  );
}
function AuditRun({ id }) {
  const [open, set] = useState(false);
  const [c, loading] = useLoad(
    open ? "folio/run/" + encodeURIComponent(id) : "",
  );
  return (
    <div>
      <button onClick={() => set(!open)}>
        {open ? "Hide snapshot" : "Inspect stored assessment"}
      </button>
      {open &&
        (loading || (
          <>
            <p>Historical audit snapshot · {id}</p>
            <Facts
              items={{
                Recommendation: label(c.data.recommendation),
                "Form risk": label(c.data.risk_category),
                Policy: label(c.data.eligibility_status),
                Verification: label(c.data.document_verification_status),
              }}
            />
            {c.headlines.map((r, i) => (
              <p key={i}>{r.text}</p>
            ))}
          </>
        ))}
    </div>
  );
}

function Trends() {
  const { rev } = useApp();
  const [data, loading] = useLoad("audit/trends", rev);
  const [range, set] = useState(7);
  const days = data?.slice(-range) || [];
  return (
    <section className="panel pad">
      <div className="between">
        <h2>Assessment history</h2>
        <select
          style={{ width: "auto" }}
          aria-label="Activity dates"
          value={range}
          onChange={(e) => set(+e.target.value)}
        >
          {[7, 30, 90].map((n) => (
            <option key={n} value={n}>
              Last {n} active days
            </option>
          ))}
        </select>
      </div>
      <p>
        Recorded runs by day and recommendation. Paused cases may have no audit
        run yet.
      </p>
      {loading ||
        (!days.length ? (
          <Empty>No completed audit records.</Empty>
        ) : (
          <div className="scroll">
            <table>
              <thead>
                <tr>
                  {[
                    "Date",
                    "Runs",
                    "Approve",
                    "Manual review",
                    "Reject",
                    "Failed",
                  ].map((x) => (
                    <th key={x}>{x}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {days.map((r) => (
                  <tr key={r.run_date}>
                    <td>{r.run_date}</td>
                    <td>{r.total_runs}</td>
                    <td>{r.approved}</td>
                    <td>{r.manual_review}</td>
                    <td>{r.rejected}</td>
                    <td>{r.failed}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ))}
    </section>
  );
}
