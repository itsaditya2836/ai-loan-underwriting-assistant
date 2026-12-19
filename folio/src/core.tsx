import { useEffect, useRef, useState, createContext, useContext } from "react";
import { X, ArrowRight, AlertCircle, LoaderCircle } from "lucide-react";
export type Dict = Record<string, any>;
export interface Row {
  applicant_id: string;
  name: string;
  source: string;
  loan_amount: number;
  loan_tenure: number;
  employment_type: string;
  created_at?: string;
  updated_at?: string;
  latest_run_id?: string;
  thread_id?: string;
  execution_status?: string;
  human_review_status?: string;
  recommendation?: string;
  doc_risk?: string;
  risk_category?: string;
  fraud_severity?: string;
  document_verification_status?: string;
  blocking?: number;
  follow?: boolean;
}
export const AppContext = createContext<Dict>({});
export const useApp = () => useContext(AppContext);
export const money = (x?: number) =>
  x == null
    ? "—"
    : "₹" + Number(x).toLocaleString("en-IN", { maximumFractionDigits: 2 });
export const pct = (n?: number) =>
  n == null ? "—" : Number(n.toFixed(2)) + "%";
export const label = (s?: string) =>
  s
    ? String(s)
        .replaceAll("_", " ")
        .toLowerCase()
        .replace(/^./, (x) => x.toUpperCase())
        .replace(/\b(emi|ml|llm|ai|ocr|id)\b/gi, (x) => x.toUpperCase())
    : "—";
export const date = (s?: string) =>
  s
    ? new Date(s).toLocaleString("en-IN", {
        day: "numeric",
        month: "short",
        year: "numeric",
        hour: "numeric",
        minute: "2-digit",
      })
    : "—";
export const enc = encodeURIComponent;
export const endpoint = (r: Row) =>
  r?.thread_id
    ? "thread/" + enc(r.thread_id)
    : r?.latest_run_id
      ? "run/" + enc(r.latest_run_id)
      : "profile/" + enc(r.applicant_id);
export const employment = (r: Row) =>
  label(r.employment_type?.replaceAll("-", " "));
export const risk = (r: Row) => r.doc_risk || r.risk_category || "Unscored";
export const terminal = (s?: string) => s === "APPROVED" || s === "REJECTED";
export function stage(r: Row) {
  if (!r.latest_run_id && !r.thread_id) return "Not started";
  if (
    /Running|Failed|interrupt|Recovery|Not started/i.test(
      r.execution_status || "",
    )
  )
    return r.execution_status!;
  if (terminal(r.human_review_status)) return "Decided";
  if (
    r.follow ||
    ["ADDITIONAL_INFO_REQUESTED", "INVESTIGATION_REQUIRED"].includes(
      r.human_review_status || "",
    )
  )
    return "Follow-up";
  return r.human_review_status ? "With reviewer" : label(r.execution_status);
}
export const pending = (r: Row) =>
  ["With reviewer", "Follow-up"].includes(stage(r));
export const active = (r: Row) =>
  r.source !== "synthetic" || !!r.latest_run_id || !!r.thread_id;
export const urgent = (r: Row) =>
  !!r.blocking ||
  r.fraud_severity === "HIGH" ||
  risk(r) === "HIGH" ||
  !!r.follow;
export const priority = (r: Row) =>
  (r.follow ? 8 : 0) +
  (r.fraud_severity === "HIGH" ? 4 : 0) +
  (risk(r) === "HIGH" ? 2 : 0) +
  (r.blocking ? 1 : 0);
export const matches = (r: Row, q: string) =>
  (r.name + " " + r.applicant_id)
    .toLowerCase()
    .includes(q.trim().toLowerCase());
let tokens: Dict | null = null,
  renew: Promise<any> | null = null;
export function session(t: Dict | null) {
  tokens = t;
  renew = null;
}
export async function api(
  path: string,
  body?: any,
  extra: Dict = {},
  retry = true,
): Promise<any> {
  const current = tokens,
    headers: Dict = { ...extra };
  if (current) headers.Authorization = "Bearer " + current.access_token;
  const form = body instanceof FormData;
  if (body && !form) headers["Content-Type"] = "application/json";
  const res = await fetch("/api/v1/" + path, {
    method: body ? "POST" : "GET",
    headers,
    body: form ? body : JSON.stringify(body),
    cache: "no-store",
  }).catch(() => {
    throw Error(
      "Connection lost. Refresh and check the case before retrying a submission.",
    );
  });
  if (current && current.generation !== tokens?.generation)
    throw Error("Your session changed. Open the case again.");
  if (res.status === 401 && current && retry) {
    if (current === tokens) {
      renew ??= api(
        "auth/refresh",
        { refresh_token: current.refresh_token },
        {},
        false,
      ).finally(() => (renew = null));
      try {
        const t = await renew;
        if (tokens === current)
          session({ ...t, generation: current.generation });
      } catch {
        if (tokens === current) {
          session(null);
          window.dispatchEvent(new Event("expired"));
        }
        throw Error("Session expired. Sign in again.");
      }
    }
    if (
      tokens &&
      tokens !== current &&
      current.generation === tokens.generation
    )
      return api(path, body, extra, false);
  }
  if (!res.ok) {
    const d = (await res.json().catch(() => ({}))).detail;
    const detail = Array.isArray(d)
      ? d.map((e) => e.loc?.at(-1) + " · " + e.msg).join(" ")
      : d;
    throw Error(
      res.status === 403
        ? "Your account does not have access to this action or case."
        : res.status === 401
          ? "Check your username and password."
          : res.status >= 500
            ? "Service unavailable. Refresh to verify the saved state."
            : typeof detail === "string" &&
                !/traceback|api.key|secret|token|\/(Users|home|tmp)\//i.test(
                  detail,
                )
              ? detail.slice(0, 500)
              : "Request unsuccessful. Check your inputs and refresh.",
    );
  }
  return res.status === 204
    ? null
    : res.headers.get("content-type")?.includes("application/pdf")
      ? res.blob()
      : res.json();
}
export function useLoad(path: string, revision = 0) {
  const key = path + "#" + revision;
  const [data, set] = useState<Dict>({}),
    [count, retry] = useState(0);
  useEffect(() => {
    let live = true;
    if (path) {
      set({});
      api(path).then(
        (value) => live && set({ key, value }),
        (e) => live && set({ key, error: e.message }),
      );
    }
    return () => {
      live = false;
    };
  }, [key, count]);
  return data.key === key && data.value != null
    ? [data.value, null]
    : [
        null,
        data.key === key && data.error ? (
          <ErrorBox message={data.error} retry={() => retry(count + 1)} />
        ) : (
          <Loading />
        ),
      ];
}
export function ErrorBox({
  message,
  retry,
}: {
  message?: string;
  retry?: () => void;
}) {
  return message ? (
    <div className="note danger" role="alert">
      <AlertCircle />
      {message}
      {retry && <button onClick={retry}>Retry</button>}
    </div>
  ) : null;
}
export function Loading({ text = "Loading workspace…" }) {
  return (
    <div role="status" className="loading">
      <LoaderCircle />
      {text}
    </div>
  );
}
export function Tag({ value }: { value?: string }) {
  return (
    <span
      className={
        "tag " +
        (/high|reject|fail|conflict|block|error|invalid|mismatch|severe/i.test(
          value || "",
        )
          ? "red"
          : /^low$|approv|^complete|pass|^ok$|verified$|eligible$|active/i.test(
                value || "",
              ) &&
              !/unverified|ineligible|inactive|incomplete/i.test(value || "")
            ? "green"
            : /medium|review|pending|border|request|investigat|partial|warning|follow/i.test(
                  value || "",
                )
              ? "gold"
              : "")
      }
    >
      {label(value)}
    </span>
  );
}
export function Avatar({ name }: { name: string }) {
  return (
    <span aria-hidden className={"avatar a" + (name.charCodeAt(0) % 5)}>
      {name
        .split(" ")
        .slice(0, 2)
        .map((s) => s[0])}
    </span>
  );
}
export function Modal({ title, children, close }) {
  let ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const d = ref.current!;
    d.showModal();
    return () => d.close();
  }, []);
  return (
    <dialog
      ref={ref}
      aria-label={title}
      onCancel={close}
      onClick={(e) => {
        if (e.target === ref.current) close();
      }}
    >
      <div className="pad stack">
        <div className="between">
          <h2>{title}</h2>
          <button aria-label="Close" onClick={close}>
            <X />
          </button>
        </div>
        {children}
      </div>
    </dialog>
  );
}
export function Head({ title, sub = "", children = null as any }) {
  return (
    <div className="between heading">
      <div>
        <h1 tabIndex={-1}>{title}</h1>
        {sub && <p>{sub}</p>}
      </div>
      {children}
    </div>
  );
}
export function Go({ children, onClick }) {
  const { working } = useApp();
  return (
    <button disabled={working} className="link" onClick={onClick}>
      {children}
      <ArrowRight />
    </button>
  );
}
export function Empty({ children }) {
  return <p className="empty">{children}</p>;
}
export function Facts({ items }) {
  return (
    <dl>
      {Object.entries(items).map(([k, v]: [string, any]) => (
        <div key={k}>
          <dt>{k.includes("_") ? label(k) : k}</dt>
          <dd>{v ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}
export function ApplicantFacts({ profile }: { profile: Dict }) {
  return (
    <Facts
      items={{
        "Applicant ID": profile.applicant_id,
        "Full name": profile.name,
        Age: profile.age,
        Employment: profile.employment_type,
        "Years employed": profile.employment_years,
        "Monthly income": money(profile.monthly_income),
        "Existing EMI": money(profile.existing_emi),
        "Loan amount": money(profile.loan_amount),
        "Loan tenure":
          profile.loan_tenure == null ? null : profile.loan_tenure + " months",
        "Credit score": profile.credit_score,
        "Bank balance": money(profile.bank_balance),
        "Monthly expenses": money(profile.monthly_expenses),
        Dependents: profile.number_of_dependents,
      }}
    />
  );
}
export function Notes({ items, title, open = false }) {
  if (!items?.length) return null;
  return (
    <details open={open}>
      <summary>
        {title} · {items.length}
      </summary>
      {items.map((n, i) => (
        <div key={i} className="line">
          {typeof n === "string" ? (
            n
          ) : (
            <>
              <small>
                {[
                  n.severity,
                  n.code || n.conflict_id,
                  n.source_agent || n.authoritative_source,
                ]
                  .filter(Boolean)
                  .join(" · ")}
              </small>
              {n.description ||
                n.summary ||
                n.message ||
                n.reason ||
                n.title ||
                (n.field_id
                  ? label(n.field_id) +
                    " · " +
                    n.superseded_filename +
                    " → " +
                    n.corrective_filename
                  : label(n.rule_id))}
            </>
          )}
        </div>
      ))}
    </details>
  );
}
export function Waves() {
  return (
    <svg
      className="waves"
      viewBox="0 0 500 320"
      preserveAspectRatio="none"
      aria-hidden
    >
      {Array.from({ length: 44 }, (_, i) => (
        <path
          key={i}
          d={`M-25 ${300 + i * 4} C155 ${300 - i * 8} 200 ${410 - i * 2} 330 ${195 - i * 4} S460 ${55 + i * 3} 530 ${-30 + i * 6}`}
          fill="none"
          stroke="currentColor"
          strokeWidth="1"
        />
      ))}
    </svg>
  );
}
