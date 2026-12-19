"""Authenticated FastAPI backend client for the Streamlit UI layer."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, urlparse

import httpx
import streamlit as st

from config.settings import get_settings

_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]+", re.IGNORECASE)
_JWT_RE = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{4,}\b")

# Optional test hook for injecting an ASGI/TestClient-backed httpx.Client factory.
_CUSTOM_CLIENT_FACTORY: Optional[Callable[..., httpx.Client]] = None


def sanitize_api_error_message(
    text: str, extra_secrets: Sequence[Optional[str]] = ()
) -> str:
    """Scrub Bearer tokens, JWT strings, and explicit secrets from error messages."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return "Backend API request failed."
    for secret in extra_secrets:
        if secret and len(str(secret)) >= 6:
            cleaned = cleaned.replace(str(secret), "[REDACTED]")
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _JWT_RE.sub("[REDACTED_TOKEN]", cleaned)
    return cleaned


class ApiClientError(RuntimeError):
    """Structured, token-safe API error raised by UnderwritingApiClient."""

    def __init__(
        self,
        message: str,
        *,
        status_code: Optional[int] = None,
        kind: str = "api_error",
        error_code: Optional[str] = None,
        retryable: bool = False,
    ) -> None:
        self.message = sanitize_api_error_message(message)
        self.status_code = status_code
        self.kind = kind
        self.error_code = error_code
        self.retryable = retryable
        super().__init__(self.message)


def _classify_http_status(status_code: int) -> str:
    """Map HTTP status codes into consistent client error categories."""
    if status_code == 401:
        return "auth_error"
    if status_code == 403:
        return "forbidden"
    if status_code == 404:
        return "not_found"
    if status_code == 409:
        return "conflict"
    if status_code in {400, 422}:
        return "validation_error"
    if status_code == 503:
        return "unavailable"
    if status_code >= 500:
        return "server_error"
    return "api_error"


def _extract_error_detail(
    response: httpx.Response, secrets: Sequence[Optional[str]]
) -> Tuple[str, Optional[str]]:
    """Extract safe detail message and optional error_code from FastAPI JSON error."""
    error_code: Optional[str] = None
    message = f"Backend API returned HTTP {response.status_code}."
    try:
        payload = response.json()
    except ValueError:
        raw_text = response.text.strip()
        if raw_text:
            message = f"HTTP {response.status_code}: {raw_text[:240]}"
        return sanitize_api_error_message(message, secrets), error_code

    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            message = detail.strip()
        elif isinstance(detail, dict):
            error_code = detail.get("error_code")
            msg_val = detail.get("message") or detail.get("detail")
            if msg_val:
                message = str(msg_val)
        elif isinstance(detail, list) and detail:
            formatted: List[str] = []
            for item in detail[:4]:
                if isinstance(item, dict):
                    loc = ".".join(str(x) for x in item.get("loc", []))
                    msg = str(item.get("msg", "Invalid input"))
                    formatted.append(f"{loc}: {msg}" if loc else msg)
                else:
                    formatted.append(str(item))
            message = "; ".join(formatted)
        elif payload.get("message"):
            message = str(payload["message"])
        error_code = error_code or payload.get("error_code")

    return sanitize_api_error_message(message, secrets), error_code


def get_configured_api_base_url() -> Optional[str]:
    """Return configured API base URL string when API mode is active, else None."""
    return get_settings().get_normalized_api_base_url()


def is_api_mode_enabled() -> bool:
    """Return True when API_BASE_URL is configured and Streamlit must use FastAPI."""
    return get_configured_api_base_url() is not None


class UnderwritingApiClient:
    """Thin, synchronous typed HTTP client for Phase 2E-B2 FastAPI endpoints."""

    def __init__(
        self,
        base_url: str,
        *,
        access_token: Optional[str] = None,
        refresh_token: Optional[str] = None,
        connect_timeout_seconds: float = 5.0,
        read_timeout_seconds: float = 30.0,
        workflow_read_timeout_seconds: float = 300.0,
        on_tokens_updated: Optional[Callable[[str, str], None]] = None,
        on_auth_invalidated: Optional[Callable[[], None]] = None,
        client_factory: Optional[Callable[..., httpx.Client]] = None,
    ) -> None:
        normalized = str(base_url or "").strip().rstrip("/")
        parsed = urlparse(normalized)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(
                "API_BASE_URL must be an absolute http:// or https:// URL."
            )

        self.base_url = normalized
        self.access_token = access_token
        self.refresh_token = refresh_token
        self.connect_timeout_seconds = max(0.5, float(connect_timeout_seconds))
        self.read_timeout_seconds = max(1.0, float(read_timeout_seconds))
        # Starting or resuming a workflow runs every specialist synchronously,
        # LLM calls included, so it gets its own, longer read timeout. With the
        # 30 s default a live run that waits on a slow provider timed out in the
        # browser while the server finished the evaluation (APP9601).
        self.workflow_read_timeout_seconds = max(
            self.read_timeout_seconds, float(workflow_read_timeout_seconds)
        )
        self._on_tokens_updated = on_tokens_updated
        self._on_auth_invalidated = on_auth_invalidated
        self._client_factory = client_factory

    def _build_client(self, read_timeout: Optional[float] = None) -> httpx.Client:
        """Instantiate configured httpx.Client with connect/read timeouts."""
        timeout = httpx.Timeout(
            timeout=read_timeout or self.read_timeout_seconds,
            connect=self.connect_timeout_seconds,
        )
        factory = self._client_factory or _CUSTOM_CLIENT_FACTORY
        if factory is not None:
            return factory(base_url=self.base_url, timeout=timeout)
        return httpx.Client(base_url=self.base_url, timeout=timeout)

    def _secrets(self) -> Tuple[Optional[str], Optional[str]]:
        return (self.access_token, self.refresh_token)

    def _request(
        self,
        method: str,
        path: str,
        *,
        json: Optional[Any] = None,
        params: Optional[Dict[str, Any]] = None,
        files: Optional[Any] = None,
        require_auth: bool = True,
        allow_token_refresh: bool = True,
        long_running: bool = False,
    ) -> Any:
        """Execute HTTP request cleanly with token scrubbing and 401 refresh handling.

        Non-idempotent POST/PATCH/DELETE calls are never retried on timeout,
        network, or 5xx responses to prevent duplicate workflow or review writes.
        """
        headers: Dict[str, str] = {"Accept": "application/json"}
        if require_auth:
            if not self.access_token:
                raise ApiClientError(
                    "Authentication required to access the backend API.",
                    status_code=401,
                    kind="auth_error",
                )
            headers["Authorization"] = f"Bearer {self.access_token}"

        clean_params = (
            {k: v for k, v in params.items() if v is not None}
            if params is not None
            else None
        )
        secrets = self._secrets()

        try:
            with self._build_client(
                self.workflow_read_timeout_seconds if long_running else None
            ) as client:
                response = client.request(
                    method=method.upper(),
                    url=path,
                    json=json,
                    params=clean_params,
                    files=files,
                    headers=headers,
                )
        except httpx.TimeoutException as exc:
            raise ApiClientError(
                f"Backend API request timed out ({method.upper()} {path}): "
                f"{sanitize_api_error_message(str(exc), secrets)}",
                kind="timeout",
            ) from exc
        except httpx.RequestError as exc:
            raise ApiClientError(
                f"Unable to connect to backend API at {self.base_url}: "
                f"{sanitize_api_error_message(str(exc), secrets)}",
                kind="connection_error",
            ) from exc

        if response.status_code == 401 and require_auth and allow_token_refresh:
            if self.refresh_token:
                try:
                    token_pair = self.refresh(self.refresh_token)
                except ApiClientError:
                    if self._on_auth_invalidated is not None:
                        self._on_auth_invalidated()
                    raise ApiClientError(
                        "Your API session has expired. Please sign in again.",
                        status_code=401,
                        kind="auth_error",
                    )
                new_access = (
                    token_pair.get("access_token")
                    if isinstance(token_pair, dict)
                    else None
                )
                new_refresh = (
                    token_pair.get("refresh_token")
                    if isinstance(token_pair, dict)
                    else None
                )
                if (
                    isinstance(new_access, str)
                    and new_access.strip()
                    and isinstance(new_refresh, str)
                    and new_refresh.strip()
                ):
                    self.access_token = new_access
                    self.refresh_token = new_refresh
                    if self._on_tokens_updated is not None:
                        self._on_tokens_updated(self.access_token, self.refresh_token)
                    return self._request(
                        method,
                        path,
                        json=json,
                        params=params,
                        files=files,
                        require_auth=require_auth,
                        allow_token_refresh=False,
                        long_running=long_running,
                    )
            if self._on_auth_invalidated is not None:
                self._on_auth_invalidated()

        if response.status_code >= 400:
            detail_msg, error_code = _extract_error_detail(response, secrets)
            raise ApiClientError(
                detail_msg,
                status_code=response.status_code,
                kind=_classify_http_status(response.status_code),
                error_code=error_code,
                retryable=False,
            )

        if response.status_code == 204 or not response.content:
            return None

        try:
            return response.json()
        except ValueError as exc:
            raise ApiClientError(
                f"Backend API returned invalid JSON payload ({method.upper()} {path}).",
                status_code=response.status_code,
                kind="server_error",
            ) from exc

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------

    def login(self, username: str, password: str) -> Dict[str, Any]:
        """Authenticate against FastAPI and return TokenPair dictionary."""
        return self._request(
            "POST",
            "/api/v1/auth/login",
            json={"username": username, "password": password},
            require_auth=False,
            allow_token_refresh=False,
        )

    def refresh(self, refresh_token: str) -> Dict[str, Any]:
        """Exchange refresh token for a fresh access/refresh TokenPair."""
        return self._request(
            "POST",
            "/api/v1/auth/refresh",
            json={"refresh_token": refresh_token},
            require_auth=False,
            allow_token_refresh=False,
        )

    def logout(self) -> None:
        """Revoke active refresh tokens on FastAPI."""
        self._request(
            "POST",
            "/api/v1/auth/logout",
            require_auth=True,
            allow_token_refresh=False,
        )

    def get_me(self) -> Dict[str, Any]:
        """Return authenticated caller public profile from /api/v1/auth/me."""
        return self._request("GET", "/api/v1/auth/me")

    # ------------------------------------------------------------------
    # Applicants & Documents
    # ------------------------------------------------------------------

    def list_applicants(self, limit: int = 200) -> List[Dict[str, Any]]:
        """Return RBAC-scoped list of submitted and synthetic applicants."""
        return self._request("GET", "/api/v1/applicants", params={"limit": limit})

    def get_applicant(self, applicant_id: str) -> Dict[str, Any]:
        """Return one applicant profile by ID."""
        return self._request("GET", f"/api/v1/applicants/{applicant_id}")

    def create_applicant(self, applicant_payload: Dict[str, Any]) -> Dict[str, Any]:
        """Create or update a submitted applicant profile on FastAPI."""
        return self._request("POST", "/api/v1/applicants", json=applicant_payload)

    def upload_documents(
        self, applicant_id: str, files: List[Tuple[str, bytes]]
    ) -> Dict[str, Any]:
        """Upload one or more validated PDFs for an applicant."""
        multipart = [
            ("files", (filename, raw_bytes, "application/pdf"))
            for filename, raw_bytes in files
        ]
        return self._request(
            "POST",
            f"/api/v1/applicants/{applicant_id}/documents",
            files=multipart,
        )

    def list_documents(self, applicant_id: str) -> List[Dict[str, Any]]:
        """List stored documents for an applicant."""
        return self._request("GET", f"/api/v1/applicants/{applicant_id}/documents")

    def get_document_page(
        self, applicant_id: str, filename: str, page: int = 1
    ) -> Dict[str, Any]:
        """One stored PDF page rendered by the server as a base64 PNG."""
        safe_name = quote(str(filename), safe="")
        return self._request(
            "GET",
            f"/api/v1/applicants/{applicant_id}/documents/{safe_name}/pages/{int(page)}",
        )

    # ------------------------------------------------------------------
    # LangGraph Workflows
    # ------------------------------------------------------------------

    def start_workflow(
        self,
        applicant_id: str,
        *,
        thread_id: Optional[str] = None,
        interrupt_on_review: Optional[bool] = None,
        use_existing_documents: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Start a persistent LangGraph underwriting workflow via FastAPI."""
        body: Dict[str, Any] = {}
        if thread_id is not None:
            body["thread_id"] = thread_id
        if interrupt_on_review is not None:
            body["interrupt_on_review"] = interrupt_on_review
        if use_existing_documents is not None:
            body["use_existing_documents"] = use_existing_documents
        return self._request(
            "POST",
            f"/api/v1/workflows/applications/{applicant_id}/start",
            json=body,
            long_running=True,
        )

    def list_threads(
        self,
        *,
        application_id: Optional[str] = None,
        workflow_status: Optional[str] = None,
        human_review_status: Optional[str] = None,
        limit: int = 200,
    ) -> Dict[str, Any]:
        """List persisted workflow threads scoped cleanly by caller RBAC."""
        return self._request(
            "GET",
            "/api/v1/workflows/threads",
            params={
                "application_id": application_id,
                "workflow_status": workflow_status,
                "human_review_status": human_review_status,
                "limit": limit,
            },
        )

    def get_thread_state(self, thread_id: str) -> Dict[str, Any]:
        """Fetch allowlisted, masked state summary for one workflow thread."""
        return self._request("GET", f"/api/v1/workflows/threads/{thread_id}")

    def get_thread_history(self, thread_id: str) -> Dict[str, Any]:
        """Fetch sanitized execution history and timeline events for a thread."""
        return self._request("GET", f"/api/v1/workflows/threads/{thread_id}/history")

    def get_application_budget(self, applicant_id: str) -> Dict[str, Any]:
        """Fetch credential-free LLM budget telemetry for an applicant."""
        return self._request(
            "GET", f"/api/v1/workflows/applications/{applicant_id}/budget"
        )

    def resume_thread(self, thread_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Resume an interrupted workflow thread using authoritative JWT identity."""
        return self._request(
            "POST",
            f"/api/v1/workflows/threads/{thread_id}/resume",
            json=payload,
            long_running=True,
        )

    def recover_thread(self, thread_id: str) -> Dict[str, Any]:
        """Recover a failed/unsynced workflow thread legacy projection."""
        return self._request(
            "POST", f"/api/v1/workflows/threads/{thread_id}/recover", long_running=True
        )

    def reprocess_thread(
        self,
        thread_id: str,
        *,
        return_to_pending: bool = False,
        reason: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Trigger incremental supplementary document OCR/extraction and workflow cycle."""
        body: Dict[str, Any] = {"return_to_pending": bool(return_to_pending)}
        if reason is not None:
            body["reason"] = reason
        return self._request(
            "POST",
            f"/api/v1/workflows/threads/{thread_id}/reprocess",
            json=body,
            long_running=True,
        )

    def resolve_document_conflict(
        self,
        thread_id: str,
        *,
        superseded_filename: str,
        corrective_filename: str,
        field_ids: List[str],
        reason: str,
        return_to_pending: bool = False,
        confirmed: bool = True,
    ) -> Dict[str, Any]:
        """Authorized Underwriter/Supervisor request reconciling a historical conflict."""
        return self._request(
            "POST",
            f"/api/v1/workflows/threads/{thread_id}/conflicts/resolve",
            json={
                "superseded_filename": superseded_filename,
                "corrective_filename": corrective_filename,
                "field_ids": field_ids,
                "reason": reason,
                "return_to_pending": bool(return_to_pending),
                "confirmed": bool(confirmed),
            },
        )

    # ------------------------------------------------------------------
    # Unified Human Review & Governance Telemetry
    # ------------------------------------------------------------------

    def get_review_queue(
        self,
        *,
        application_id: Optional[str] = None,
        ai_recommendation: Optional[str] = None,
        pipeline_status: Optional[str] = None,
        risk_category: Optional[str] = None,
        review_status: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch scoped review queue items and counts."""
        return self._request(
            "GET",
            "/api/v1/reviews/queue",
            params={
                "application_id": application_id,
                "ai_recommendation": ai_recommendation,
                "pipeline_status": pipeline_status,
                "risk_category": risk_category,
                "review_status": review_status,
                "start_date": start_date,
                "end_date": end_date,
            },
        )

    def get_case_review_summary(
        self, application_id: str, run_id: Optional[str] = None
    ) -> Dict[str, Any]:
        """Fetch review summary for a specific application."""
        return self._request(
            "GET",
            f"/api/v1/reviews/case/{application_id}",
            params={"run_id": run_id},
        )

    def submit_review(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Submit human review via unified /api/v1/reviews/submit coordination."""
        return self._request("POST", "/api/v1/reviews/submit", json=payload)

    def list_audit_runs(
        self,
        *,
        application_id: Optional[str] = None,
        recommendation: Optional[str] = None,
        pipeline_status: Optional[str] = None,
        risk_category: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 200,
        summary: bool = False,
    ) -> List[Dict[str, Any]]:
        """List scoped audit underwriting runs."""
        return self._request(
            "GET",
            "/api/v1/audit/runs",
            params={
                "application_id": application_id,
                "recommendation": recommendation,
                "pipeline_status": pipeline_status,
                "risk_category": risk_category,
                "start_date": start_date,
                "end_date": end_date,
                "limit": limit,
                "summary": True if summary else None,
            },
        )

    def get_audit_run(self, run_id: str) -> Dict[str, Any]:
        """Fetch single audit run snapshot."""
        return self._request("GET", f"/api/v1/audit/runs/{run_id}")

    def list_audit_reviews(
        self,
        *,
        application_id_prefix: Optional[str] = None,
        reviewer_id: Optional[str] = None,
        new_review_status: Optional[str] = None,
        human_decision: Optional[str] = None,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        """List human review audit events."""
        return self._request(
            "GET",
            "/api/v1/audit/reviews",
            params={
                "application_id_prefix": application_id_prefix,
                "reviewer_id": reviewer_id,
                "new_review_status": new_review_status,
                "human_decision": human_decision,
                "start_date": start_date,
                "end_date": end_date,
                "limit": limit,
            },
        )

    def get_audit_summary(self) -> Dict[str, Any]:
        """Fetch aggregate audit analytics summary."""
        return self._request("GET", "/api/v1/audit/summary")

    def get_audit_trends(self) -> List[Dict[str, Any]]:
        """Fetch daily audit trend data."""
        return self._request("GET", "/api/v1/audit/trends")

    def get_integration_statuses(self) -> List[Dict[str, Any]]:
        """Fetch integration health records."""
        return self._request("GET", "/api/v1/integrations/status")

    def list_users(self) -> List[Dict[str, Any]]:
        """Fetch user access directory (Admin/Supervisor)."""
        return self._request("GET", "/api/v1/users")


def build_ui_api_client(
    *,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
) -> Optional[UnderwritingApiClient]:
    """Instantiate UnderwritingApiClient wired to Streamlit session tokens."""
    settings = get_settings()
    base_url = settings.get_normalized_api_base_url()
    if not base_url:
        return None

    from app.ui.state import (
        STATE_API_CURRENT_USER,
        STATE_AUTH_ACCESS_TOKEN,
        STATE_AUTH_REFRESH_TOKEN,
        clear_authenticated_ui_session,
    )

    resolved_access = (
        access_token
        if access_token is not None
        else st.session_state.get(STATE_AUTH_ACCESS_TOKEN)
    )
    resolved_refresh = (
        refresh_token
        if refresh_token is not None
        else st.session_state.get(STATE_AUTH_REFRESH_TOKEN)
    )

    def _on_tokens_updated(new_access: str, new_refresh: str) -> None:
        st.session_state[STATE_AUTH_ACCESS_TOKEN] = new_access
        st.session_state[STATE_AUTH_REFRESH_TOKEN] = new_refresh
        st.session_state.pop(STATE_API_CURRENT_USER, None)

    return UnderwritingApiClient(
        base_url=base_url,
        access_token=resolved_access,
        refresh_token=resolved_refresh,
        connect_timeout_seconds=settings.api_connect_timeout_seconds,
        read_timeout_seconds=settings.api_read_timeout_seconds,
        workflow_read_timeout_seconds=settings.api_workflow_read_timeout_seconds,
        on_tokens_updated=_on_tokens_updated,
        on_auth_invalidated=clear_authenticated_ui_session,
    )
