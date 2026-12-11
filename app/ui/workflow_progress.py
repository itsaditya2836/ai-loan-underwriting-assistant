"""Run an underwriting workflow from the UI with a live progress panel.

``POST .../start`` runs every agent, AI calls included, before it answers, so
the page used to sit behind a bare spinner (and, with a slow provider, time
out). Here the request runs in a worker thread while this script polls the
thread's state and lists each agent step as it finishes. Errors are turned
into plain messages that say what happened and what to do next.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Dict, Optional, Tuple

import streamlit as st

from app.ui.api_client import ApiClientError
from app.ui.components import _esc
from app.ui.viewmodels import evaluation_progress

_POLL_SECONDS = 1.5
_ICONS = {"done": "&#10003;", "failed": "!", "running": "&#9679;", "todo": "&#9675;"}


def workflow_error_message(exc: ApiClientError) -> Tuple[str, str]:
    """(title, message) for a failed workflow request, written for the user."""
    kind = getattr(exc, "kind", "")
    if kind == "connection_error":
        return (
            "The underwriting server is not reachable",
            "The API server did not answer, so nothing was evaluated or recorded. "
            "Start the API server and run the evaluation again.",
        )
    if kind == "timeout":
        return (
            "The evaluation is taking longer than expected",
            "The server is still working on it. This page shows the result when it "
            "finishes.",
        )
    if kind == "auth_error":
        return (
            "Your session has expired",
            "Sign in again, then re-run the evaluation.",
        )
    if kind == "forbidden":
        return (
            "You cannot run this evaluation",
            "Your role does not allow starting an underwriting evaluation.",
        )
    if kind in {"server_error", "unavailable"}:
        return (
            "The evaluation failed on the server",
            f"{exc.message} No recommendation was recorded. Open the Activity tab "
            "for the recorded failure, or run the evaluation again.",
        )
    return ("The evaluation could not start", exc.message)


def _steps_html(rows) -> str:
    items = "".join(
        f'<div class="bank-progress-step {state}"><span>{_ICONS[state]}</span>'
        f"<span>{_esc(label)}</span></div>"
        for label, state in rows
    )
    return f'<div class="bank-progress">{items}</div>'


def start_workflow_with_progress(
    client: Any,
    applicant_id: str,
    *,
    thread_id: str,
    use_existing_documents: Optional[bool] = None,
) -> Dict[str, Any]:
    """Start the workflow and show each agent step until the server answers.

    Returns the start response. Raises ``ApiClientError`` exactly like
    ``client.start_workflow`` so callers keep their conflict/timeout handling.
    """
    outcome: Dict[str, Any] = {}

    def run() -> None:
        try:
            outcome["response"] = client.start_workflow(
                applicant_id,
                thread_id=thread_id,
                use_existing_documents=use_existing_documents,
            )
        except BaseException as exc:  # handed back to the script thread
            outcome["error"] = exc

    worker = threading.Thread(target=run, name=f"workflow-{applicant_id}", daemon=True)
    try:
        from streamlit.runtime.scriptrunner import add_script_run_ctx

        add_script_run_ctx(worker)
    except Exception:  # pragma: no cover - outside a Streamlit runtime
        pass

    started = time.monotonic()
    with st.status(
        f"Evaluating {applicant_id}: the agents and AI advisors are working…",
        expanded=True,
    ) as status:
        panel = st.empty()
        panel.markdown(_steps_html(evaluation_progress({})), unsafe_allow_html=True)
        worker.start()
        while worker.is_alive():
            worker.join(_POLL_SECONDS)
            if not worker.is_alive():
                break
            try:
                state = client.get_thread_state(thread_id)
                statuses = (state.get("state_summary") or {}).get("agent_statuses")
            except ApiClientError:
                statuses = None  # thread not created yet, or a transient read error
            if statuses is not None:
                panel.markdown(
                    _steps_html(evaluation_progress(statuses)), unsafe_allow_html=True
                )
            elapsed = int(time.monotonic() - started)
            if elapsed >= 20:
                status.update(
                    label=f"Evaluating {applicant_id}: still working ({elapsed} s). "
                    "Live AI calls can take a minute or two."
                )

        if "error" in outcome:
            exc = outcome["error"]
            if isinstance(exc, ApiClientError) and exc.kind in {"conflict", "timeout"}:
                status.update(label="Evaluation still in progress", state="running")
            else:
                title = (
                    workflow_error_message(exc)[0]
                    if isinstance(exc, ApiClientError)
                    else "The evaluation failed"
                )
                status.update(label=title, state="error")
            raise exc
        response = outcome["response"]
        summary = (response or {}).get("state_summary") or {}
        panel.markdown(
            _steps_html(evaluation_progress(summary.get("agent_statuses") or {})),
            unsafe_allow_html=True,
        )
        rec = str(summary.get("recommendation") or "").replace("_", " ").title()
        status.update(
            label=f"Evaluation complete{f': AI recommends {rec}' if rec else ''}",
            state="complete",
            expanded=False,
        )
    return response


__all__ = ["start_workflow_with_progress", "workflow_error_message"]
