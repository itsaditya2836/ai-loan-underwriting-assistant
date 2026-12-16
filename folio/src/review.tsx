import { useState } from "react";
import {
  useApp,
  useLoad,
  api,
  label,
  enc,
  date,
  terminal,
  ErrorBox,
  Empty,
  Facts,
  Notes,
  Modal,
  Dict,
  Go,
  endpoint,
} from "./core";
import { Comparison } from "./financial";
export function filesBody(files: File[]) {
  const data = new FormData();
  files.forEach((f) => data.append("files", f));
  return data;
}
export function FilePicker({ files, change }) {
  return (
    <>
      <label className="file">
        Add supporting PDFs
        <input
          type="file"
          accept=".pdf,application/pdf"
          multiple
          onChange={(e) => {
            change([...files, ...Array.from(e.target.files || [])]);
            e.target.value = "";
          }}
        />
        <small>Up to 10 files · 25 MB each</small>
      </label>
      {files.map((f, i) => (
        <div key={i} className="between line">
          {f.name} · {Math.ceil(f.size / 1024)} KB
          <button
            type="button"
            onClick={() => change(files.filter((_, j) => j !== i))}
          >
            Remove
          </button>
        </div>
      ))}
    </>
  );
}
export function EvidenceUpload({ c }) {
  const { lock, working, refresh, create, notify, review } = useApp();
  const [files, change] = useState<File[]>([]),
    [error, err] = useState(""),
    [saved, set] = useState(false);
  const [key, rekey] = useState(crypto.randomUUID()),
    t = c.thread;
  async function submit(e) {
    e.preventDefault();
    lock(true);
    err("");
    try {
      if (files.length && !saved) {
        await api(
          "applicants/" + enc(c.profile.applicant_id) + "/documents",
          filesBody(files),
          { "Idempotency-Key": key },
        );
        set(true);
      }
      if (c.follow)
        await api("workflows/threads/" + enc(t.thread_id) + "/reprocess", {
          return_to_pending: false,
        });
      notify(
        c.follow
          ? "Evidence reprocessed. Check the updated review status."
          : "Evidence uploaded. Start the assessment when ready.",
      );
      await refresh();
    } catch (e: any) {
      err(e.message);
    } finally {
      lock(false);
    }
  }
  const pending = c.data.unincorporated_supplementary_count;
  if (!create && (!review || !pending)) return null;
  return (
    <section className="panel pad stack">
      <h2>{c.follow ? "Supplementary evidence" : "Upload evidence"}</h2>
      <p>
        {c.follow
          ? "Reprocessing updates the dossier. A reviewer controls the return to pending."
          : "Files are saved to this application."}
      </p>
      {pending > 0 && <p>{pending} files awaiting incorporation.</p>}
      {saved && <p>Upload complete. Reprocessing still needs confirmation.</p>}
      <form className="stack" onSubmit={submit}>
        <fieldset disabled={working}>
          <div className="stack">
            {create && !saved && (
              <FilePicker
                files={files}
                change={(f) => {
                  change(f);
                  rekey(crypto.randomUUID());
                }}
              />
            )}
            <label className="check" key={key}>
              <input type="checkbox" required />I confirm this evidence belongs
              to {c.profile.applicant_id}.
            </label>
            <button className="primary" disabled={!files.length && !pending}>
              {working
                ? "Processing…"
                : saved || !files.length
                  ? "Reprocess evidence"
                  : c.follow
                    ? "Upload and reprocess"
                    : "Upload files"}
            </button>
          </div>
        </fieldset>
        <ErrorBox message={error} />
      </form>
    </section>
  );
}
function Reconcile({ c }) {
  const { user, working, lock, notify, refresh } = useApp(),
    [error, err] = useState(""),
    [old, pick] = useState("");
  const docs = c.package.documents_found || [];
  if (
    docs.length < 2 ||
    c.data.document_verification_status !== "CONFLICT" ||
    !c.thread.thread_id ||
    terminal(c.status)
  )
    return null;
  async function submit(e) {
    e.preventDefault();
    const data = new FormData(e.currentTarget);
    lock(true);
    try {
      await api(
        "workflows/threads/" + enc(c.thread.thread_id) + "/conflicts/resolve",
        {
          superseded_filename: old,
          corrective_filename: data.get("replacement"),
          field_ids: [data.get("field")],
          reason: data.get("reason"),
          confirmed: true,
        },
      );
      notify("Reconciliation submitted. Check the updated evidence.");
      await refresh();
    } catch (e: any) {
      err(e.message);
    } finally {
      lock(false);
    }
  }
  return (
    <details>
      <summary>Resolve a historical document conflict</summary>
      <form onSubmit={submit} className="stack">
        <label>
          Earlier file
          <select required value={old} onChange={(e) => pick(e.target.value)}>
            <option value="">Choose file</option>
            {docs.map((d) => (
              <option key={d.filename}>{d.filename}</option>
            ))}
          </select>
        </label>
        <label>
          Corrective file
          <select key={old} name="replacement" required>
            <option value="">Choose processed file</option>
            {docs
              .filter(
                (d) =>
                  d.filename !== old && d.processing_status === "PROCESSED",
              )
              .map((d) => (
                <option key={d.filename}>{d.filename}</option>
              ))}
          </select>
        </label>
        <label>
          Field
          <select name="field" required>
            <option value="">Choose field</option>
            {[
              ...new Set<string>([
                ...user.fields,
                ...Object.keys(c.package.field_conflicts || {}),
              ]),
            ].map((x) => (
              <option key={x}>{x}</option>
            ))}
          </select>
        </label>
        <label>
          Rationale
          <textarea name="reason" minLength={5} maxLength={500} required />
        </label>
        <label className="check" key={old}>
          <input required type="checkbox" />
          Supersede this field and retain both files in the audit record.
        </label>
        <button disabled={working}>Resolve conflict</button>
        <ErrorBox message={error} />
      </form>
    </details>
  );
}
export function Review({ c }) {
  const { review, create, setTab, tab } = useApp(),
    s = c.data;
  const [legacy, loading] = useLoad(
    !c.thread.thread_id && c.run && review
      ? "reviews/history/" + enc(c.run)
      : "",
  );
  const events = [...(s.review_history || legacy || [])].sort(
    (a, b) => Date.parse(b.review_timestamp) - Date.parse(a.review_timestamp),
  );
  const allowed =
    review &&
    c.actions.length &&
    c.run &&
    !["Running", "Failed", "Recoverable interruption"].includes(
      c.execution.execution_status,
    ) &&
    !c.thread.legacy_sync_recoverable;
  return (
    <div className="two">
      <div className="stack">
        <section className="panel pad stack">
          <div className="between">
            <h2>Review evidence</h2>
            <Go onClick={() => setTab("Documents")}>View sources</Go>
          </div>
          <Comparison c={c} />
          <Notes items={s.blocking_factors} title="Blocking findings" />
          <Notes items={s.review_reasons} title="Review requirements" />
          <Notes items={s.consistency_conflicts} title="Conflicts" />
          {!!allowed && <Reconcile c={c} />}
        </section>
        {tab === "Review" && c.follow && (create || review) && (
          <EvidenceUpload c={c} />
        )}
      </div>
      <div className="stack">
        {!!allowed ? (
          <Decision c={c} last={events[0]} />
        ) : (
          <section className="panel pad">
            <h2>Human review</h2>
            <p>
              {c.maker
                ? "Another authorised reviewer must handle your submission."
                : terminal(c.status)
                  ? "A human decision is recorded."
                  : review
                    ? "No decision is available at this stage."
                    : "An authorised reviewer handles this step."}
            </p>
          </section>
        )}
        <section className="panel pad">
          <h2>Decision history</h2>
          {!c.thread.thread_id && c.run && review && loading}
          {events.map((a) => (
            <details key={a.review_id} className="event">
              <summary>
                {label(a.action)} {a.is_correction && " · Correction"}
                <small>
                  {a.reviewer_username || a.reviewer_id} ·{" "}
                  {date(a.review_timestamp)}
                </small>
              </summary>
              <Facts
                items={{
                  From: label(a.previous_review_status),
                  To: label(a.new_review_status),
                  Reason: a.decision_reason,
                  Request:
                    a.additional_info_request || a.investigation_instructions,
                  Response: a.additional_info_response,
                  Comments: a.comments,
                  Correction: a.correction_explanation,
                  Verified: a.verified_fields?.map(label).join(", "),
                  Reference: a.review_id,
                }}
              />
            </details>
          ))}
          {!events.length && <Empty>No visible review events.</Empty>}
        </section>
      </div>
    </div>
  );
}
function Decision({ c, last }) {
  const { user, lock, working, refresh, notify } = useApp(),
    [action, choose] = useState(""),
    [error, err] = useState(""),
    [pending, confirm] = useState<Dict>();
  const correction = terminal(c.status),
    id = c.profile.applicant_id,
    rec = c.data.recommendation;
  const override =
    (action === "APPROVE" && rec === "REJECT") ||
    (action === "REJECT" && rec === "APPROVE");
  function prepare(e) {
    e.preventDefault();
    const data = new FormData(e.currentTarget),
      fields = data.getAll("field");
    data.delete("field");
    confirm({
      ...Object.fromEntries(data),
      action,
      application_id: id,
      source_run_id: c.run,
      expected_previous_status: c.status,
      confirmed: true,
      is_correction: correction,
      parent_review_id: correction ? last?.review_id : undefined,
      verified_fields: fields.length ? fields : undefined,
    });
  }
  async function save() {
    lock(true);
    err("");
    confirm(undefined);
    try {
      const fresh = await api(
        "folio/" +
          endpoint({
            thread_id: c.thread.thread_id,
            latest_run_id: c.run,
          } as any),
      );
      if (JSON.stringify(c) !== JSON.stringify(fresh))
        throw Error(
          "This assessment changed. Refresh and review the latest evidence.",
        );
      const res = await api("reviews/submit", pending);
      if (!res.saved)
        throw Error(
          "No receipt returned. Check decision history before retrying.",
        );
      notify(
        "Review recorded · " +
          id +
          " · " +
          label(
            res.human_review_status ||
              res.event?.new_review_status ||
              pending?.action,
          ),
      );
      await refresh();
    } catch (e: any) {
      err(e.message);
    } finally {
      lock(false);
    }
  }
  return (
    <section className="panel pad stack">
      <h2>{correction ? "Linked correction" : "Human decision"}</h2>
      <p>
        Reviewer · {user.name}. Notes stay while you inspect this case and clear
        when you leave or refresh.
      </p>
      <form onSubmit={prepare}>
        <fieldset disabled={working}>
          <div className="stack">
            <label>
              Action
              <select
                aria-label="Action"
                required
                value={action}
                onChange={(e) => choose(e.target.value)}
              >
                <option value="">Choose an action</option>
                {c.actions.map((a) => (
                  <option
                    key={a}
                    value={a}
                    disabled={
                      a === "APPROVE" &&
                      c.data.unincorporated_supplementary_count > 0
                    }
                  >
                    {label(a)}
                  </option>
                ))}
              </select>
            </label>
            {c.data.unincorporated_supplementary_count > 0 && (
              <p className="note warn">
                Reprocess pending evidence before approval.
              </p>
            )}
            {action && (
              <div key={action} className="stack">
                {override && (
                  <p className="note warn">
                    This overrides the AI recommendation. Explain why in at
                    least {user.override_min} characters.
                  </p>
                )}
                {correction && (
                  <label>
                    Correction explanation
                    <textarea
                      required
                      minLength={5}
                      maxLength={500}
                      name="correction_explanation"
                    />
                  </label>
                )}
                <label>
                  Decision reason
                  <textarea
                    required
                    minLength={override ? user.override_min : 5}
                    maxLength={500}
                    name="decision_reason"
                  />
                </label>
                {action === "REQUEST_ADDITIONAL_INFO" && (
                  <label>
                    Requested evidence
                    <textarea
                      name="additional_info_request"
                      required
                      minLength={5}
                      maxLength={1000}
                    />
                  </label>
                )}
                {action === "RETURN_FOR_INVESTIGATION" && (
                  <label>
                    Investigation instructions
                    <textarea
                      required
                      name="investigation_instructions"
                      minLength={5}
                      maxLength={1000}
                    />
                  </label>
                )}
                {action === "RETURN_TO_PENDING" && (
                  <label>
                    Follow-up response
                    <textarea
                      name="additional_info_response"
                      required
                      minLength={5}
                      maxLength={1000}
                    />
                  </label>
                )}
                {action === "APPROVE" && (
                  <details>
                    <summary>Independently verified fields</summary>
                    <p>Select only fields verified against primary evidence.</p>
                    {user.fields.map((f) => (
                      <label key={f} className="check">
                        <input type="checkbox" name="field" value={f} />
                        {label(f)}
                      </label>
                    ))}
                  </details>
                )}
                <label>
                  Reviewer notes (optional)
                  <textarea name="comments" maxLength={2000} />
                </label>
                <button className="primary" disabled={correction && !last}>
                  {working ? "Saving…" : "Check decision"}
                </button>
              </div>
            )}
          </div>
        </fieldset>
      </form>
      <ErrorBox message={error} />
      {pending && (
        <Modal
          title={correction ? "Confirm linked correction" : "Confirm review"}
          close={() => confirm(undefined)}
        >
          <Facts
            items={{
              Case: c.profile.name + " · " + id,
              Action: label(action),
              Recommendation: label(rec),
              Reason: pending.decision_reason,
              Instructions:
                pending.additional_info_request ||
                pending.investigation_instructions ||
                pending.additional_info_response,
              Verified: pending.verified_fields?.join(", "),
              Correction: pending.correction_explanation,
            }}
          />
          <form
            className="stack"
            onSubmit={(e) => {
              e.preventDefault();
              save();
            }}
          >
            <label className="check">
              <input type="checkbox" required />I reviewed the evidence and
              requirements and confirm this {override ? "override" : "action"}{" "}
              for {id}.
            </label>
            <button className={action === "REJECT" ? "destructive" : "primary"}>
              Record {label(action).toLowerCase()}
            </button>
          </form>
        </Modal>
      )}
    </section>
  );
}
