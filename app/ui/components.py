"""Dual-Theme Design System, Shared Components & Safe Formatters."""

from __future__ import annotations

import html
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import streamlit as st

from app.schemas.applicant import EligibilityResult
from app.ui.state import STATE_UI_THEME

THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "light": {
        "bg": "#F4F6F2",
        "surface": "#FFFFFF",
        "surface_alt": "#F7F9F6",
        "surface_hover": "#EDF3EF",
        "border": "#DEE6DF",
        "border_strong": "#B8C8BC",
        "text": "#182922",
        "text_secondary": "#3C5146",
        "muted": "#50655A",
        "primary": "#16654C",
        "primary_hover": "#104E3A",
        "primary_soft": "#E2F1E8",
        "primary_text": "#15533F",
        "teal": "#24798C",
        "teal_soft": "#E1F3F6",
        "amber": "#D97706",
        "coral": "#E11D48",
        "purple": "#7C3AED",
        "success_bg": "#ECFDF5",
        "success_border": "#A7F3D0",
        "success_fg": "#065F46",
        "warning_bg": "#FFFBEB",
        "warning_border": "#FDE68A",
        "warning_fg": "#92400E",
        "danger_bg": "#FEF2F2",
        "danger_border": "#FECACA",
        "danger_fg": "#991B1B",
        "info_bg": "#E2F1E8",
        "info_border": "#AFD1BF",
        "info_fg": "#15533F",
        "purple_bg": "#F5F3FF",
        "purple_border": "#DDD6FE",
        "purple_fg": "#5B21B6",
        "teal_bg": "#F0FDFA",
        "teal_border": "#99F6E4",
        "teal_fg": "#115E59",
        "neutral_bg": "#EDF2EE",
        "neutral_border": "#CAD8CE",
        "neutral_fg": "#3C5146",
        "shadow": "0 1px 2px rgba(15, 23, 42, 0.05)",
        "input_bg": "#FFFFFF",
        "color_scheme": "light",
    },
    "dark": {
        "bg": "#111C17",
        "surface": "#192721",
        "surface_alt": "#20332A",
        "surface_hover": "#283D32",
        "border": "#344B3E",
        "border_strong": "#556F60",
        "text": "#EDF5EF",
        "text_secondary": "#CFDED4",
        "muted": "#A8C0B0",
        "primary": "#227859",
        "primary_hover": "#1A684C",
        "primary_soft": "#243D31",
        "primary_text": "#A1E6BE",
        "teal": "#82CCDA",
        "teal_soft": "#244148",
        "amber": "#FBBF24",
        "coral": "#FB7185",
        "purple": "#A78BFA",
        "success_bg": "rgba(16, 185, 129, 0.15)",
        "success_border": "rgba(16, 185, 129, 0.35)",
        "success_fg": "#6EE7B7",
        "warning_bg": "rgba(245, 158, 11, 0.15)",
        "warning_border": "rgba(245, 158, 11, 0.35)",
        "warning_fg": "#FCD34D",
        "danger_bg": "rgba(244, 63, 94, 0.16)",
        "danger_border": "rgba(244, 63, 94, 0.38)",
        "danger_fg": "#FDA4AF",
        "info_bg": "#243D31",
        "info_border": "#46745F",
        "info_fg": "#ADE8C7",
        "purple_bg": "rgba(167, 139, 250, 0.16)",
        "purple_border": "rgba(167, 139, 250, 0.36)",
        "purple_fg": "#DDD6FE",
        "teal_bg": "rgba(45, 212, 191, 0.15)",
        "teal_border": "rgba(45, 212, 191, 0.36)",
        "teal_fg": "#5EEAD4",
        "neutral_bg": "#24352D",
        "neutral_border": "#516C5C",
        "neutral_fg": "#D0E4D9",
        "shadow": "0 2px 6px rgba(2, 6, 23, 0.45)",
        "input_bg": "#16251D",
        "color_scheme": "dark",
    },
}


def _esc(val: Any) -> str:
    """Safely HTML-escape any dynamic text rendered inside custom markup."""
    return html.escape("" if val is None else str(val), quote=True)


def get_ui_theme() -> str:
    """Return active normalized UI theme ('light' or 'dark')."""
    raw = str(st.session_state.get(STATE_UI_THEME, "light")).strip().lower()
    return "dark" if raw == "dark" else "light"


def get_theme_tokens(theme: Optional[str] = None) -> Dict[str, str]:
    """Return active CSS token dictionary for Light or Dark mode."""
    resolved = theme if theme in THEME_PALETTES else get_ui_theme()
    return THEME_PALETTES[resolved]


def apply_fintech_styles(theme: Optional[str] = None) -> None:
    """Inject dual-theme CSS variables, native widget overrides, and reusable design primitives."""
    t = get_theme_tokens(theme)
    st.markdown(
        f"""
        <style>
        :root {{
            --bank-bg: {t["bg"]};
            --bank-surface: {t["surface"]};
            --bank-surface-alt: {t["surface_alt"]};
            --bank-surface-hover: {t["surface_hover"]};
            --bank-border: {t["border"]};
            --bank-border-strong: {t["border_strong"]};
            --bank-text: {t["text"]};
            --bank-text-secondary: {t["text_secondary"]};
            --bank-muted: {t["muted"]};
            --bank-primary: {t["primary"]};
            --bank-primary-hover: {t["primary_hover"]};
            --bank-primary-soft: {t["primary_soft"]};
            --bank-primary-text: {t["primary_text"]};
            --bank-teal: {t["teal"]};
            --bank-amber: {t["amber"]};
            --bank-coral: {t["coral"]};
            --bank-purple: {t["purple"]};
            --bank-success-bg: {t["success_bg"]};
            --bank-success-border: {t["success_border"]};
            --bank-success-fg: {t["success_fg"]};
            --bank-warning-bg: {t["warning_bg"]};
            --bank-warning-border: {t["warning_border"]};
            --bank-warning-fg: {t["warning_fg"]};
            --bank-danger-bg: {t["danger_bg"]};
            --bank-danger-border: {t["danger_border"]};
            --bank-danger-fg: {t["danger_fg"]};
            --bank-info-bg: {t["info_bg"]};
            --bank-info-border: {t["info_border"]};
            --bank-info-fg: {t["info_fg"]};
            --bank-purple-bg: {t["purple_bg"]};
            --bank-purple-border: {t["purple_border"]};
            --bank-purple-fg: {t["purple_fg"]};
            --bank-teal-bg: {t["teal_bg"]};
            --bank-teal-border: {t["teal_border"]};
            --bank-teal-fg: {t["teal_fg"]};
            --bank-neutral-bg: {t["neutral_bg"]};
            --bank-neutral-border: {t["neutral_border"]};
            --bank-neutral-fg: {t["neutral_fg"]};
            --bank-shadow: {t["shadow"]};
            --bank-input-bg: {t["input_bg"]};
            color-scheme: {t["color_scheme"]};
        }}

        /* App canvas, header & sidebar */
        .stApp,
        [data-testid="stAppViewContainer"],
        [data-testid="stMain"] {{
            background-color: var(--bank-bg) !important;
            color: var(--bank-text) !important;
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
        }}
        [data-testid="stHeader"] {{
            background-color: var(--bank-bg) !important;
        }}
        [data-testid="stExpandSidebarButton"] span {{
            color: var(--bank-text) !important;
        }}
        [data-testid="stExpandSidebarButton"]:hover {{
            background: var(--bank-surface-hover);
        }}
        [data-testid="stSidebar"] {{
            background-color: #142923 !important;
            border-right: 1px solid rgba(148, 163, 184, 0.18);
            color: #E7F3EB !important;
        }}
        [data-testid="stSidebar"] > div:first-child {{
            background-color: #142923 !important;
        }}
        .block-container {{
            max-width: 1320px;
            padding-top: 3.5rem;
            padding-bottom: 2.5rem;
        }}

        /* Typography & Markdown consistency across both themes */
        .stApp p, .stApp li, .stApp label, .stApp h1, .stApp h2, .stApp h3, .stApp h4 {{
            color: var(--bank-text);
        }}
        [data-testid="stCaptionContainer"],
        [data-testid="stCaptionContainer"] p {{
            color: var(--bank-muted) !important;
        }}
        .stApp code {{
            background-color: var(--bank-surface-alt);
            color: var(--bank-primary-text);
            border: 1px solid var(--bank-border);
            border-radius: 4px;
            padding: 0.08rem 0.32rem;
        }}
        hr {{
            border-color: var(--bank-border) !important;
        }}

        /* Native bordered containers & metrics */
        [data-testid="stVerticalBlockBorderWrapper"] {{
            background-color: var(--bank-surface);
            border-color: var(--bank-border) !important;
            border-radius: 10px !important;
            box-shadow: var(--bank-shadow);
        }}
        [data-testid="stMetric"] {{
            background-color: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-radius: 8px;
            padding: 0.75rem 0.9rem;
            box-shadow: var(--bank-shadow);
        }}
        [data-testid="stMetricLabel"] p {{
            font-size: 0.78rem !important;
            color: var(--bank-muted) !important;
            font-weight: 600 !important;
        }}
        [data-testid="stMetricValue"] {{
            font-size: 1.3rem !important;
            color: var(--bank-text) !important;
            font-weight: 700 !important;
        }}

        /* Inputs, Selectboxes, Textareas, Expanders & File Uploader */
        .stTextInput input,
        .stNumberInput input,
        .stTextArea textarea,
        .stDateInput input,
        [data-testid="stTextInputRootElement"],
        [data-testid="stTextInputRootElement"] > div,
        [data-testid="stTextInputRootElement"] button,
        [data-baseweb="input"],
        [data-baseweb="input"] > div,
        [data-baseweb="base-input"],
        [data-baseweb="base-input"] > div,
        [data-baseweb="textarea"],
        [data-baseweb="textarea"] > div {{
            background-color: var(--bank-input-bg) !important;
            color: var(--bank-text) !important;
            border-color: var(--bank-border-strong) !important;
            border-radius: 7px !important;
        }}
        .stTextInput input::placeholder,
        .stNumberInput input::placeholder,
        .stTextArea textarea::placeholder {{
            color: var(--bank-muted) !important;
            opacity: 1 !important;
        }}
        [data-baseweb="select"],
        [data-baseweb="select"] div,
        [data-testid="stSelectbox"] .react-aria-ComboBox [role="group"],
        [data-testid="stSelectbox"] .react-aria-ComboBox input,
        [data-testid="stSelectbox"] .react-aria-ComboBox button {{
            background-color: var(--bank-input-bg) !important;
            color: var(--bank-text) !important;
            border-color: var(--bank-border-strong) !important;
        }}
        [data-baseweb="select"] > div,
        [data-testid="stSelectbox"] .react-aria-ComboBox [role="group"] {{
            border-radius: 7px !important;
        }}
        [data-baseweb="select"] span,
        [data-baseweb="select"] input,
        [data-baseweb="select"] svg,
        [data-testid="stSelectbox"] .react-aria-ComboBox svg,
        [data-testid="stTextInputRootElement"] svg {{
            color: var(--bank-text) !important;
            fill: var(--bank-text) !important;
        }}
        [data-testid="stNumberInputContainer"],
        [data-testid="stNumberInputContainer"] > div {{
            background-color: var(--bank-input-bg) !important;
            border-color: var(--bank-border-strong) !important;
            border-radius: 7px !important;
        }}
        [data-baseweb="popover"],
        [data-baseweb="menu"],
        [data-testid="stSelectboxVirtualDropdown"],
        [role="listbox"] {{
            background-color: var(--bank-surface) !important;
            color: var(--bank-text) !important;
            border: 1px solid var(--bank-border-strong) !important;
            border-radius: 8px !important;
        }}
        [data-baseweb="menu"] li,
        [data-baseweb="menu"] [role="option"],
        [role="listbox"] [role="option"] {{
            background-color: var(--bank-surface) !important;
            color: var(--bank-text) !important;
        }}
        [data-baseweb="menu"] [role="option"]:hover,
        [role="listbox"] [role="option"]:hover,
        [role="listbox"] [role="option"][aria-selected="true"] {{
            background-color: var(--bank-surface-hover) !important;
        }}
        .stNumberInput button,
        [data-testid="stNumberInputStepDown"],
        [data-testid="stNumberInputStepUp"] {{
            background-color: var(--bank-surface-alt) !important;
            color: var(--bank-text) !important;
            border-color: var(--bank-border) !important;
        }}
        [data-testid="stNumberInputStepDown"] svg,
        [data-testid="stNumberInputStepUp"] svg,
        [data-testid="stTooltipHoverTarget"] svg {{
            color: var(--bank-muted) !important;
            fill: var(--bank-muted) !important;
        }}
        [data-baseweb="radio"] > div:first-child {{
            background-color: var(--bank-surface-alt) !important;
            border: 2px solid var(--bank-border-strong) !important;
        }}
        [data-baseweb="radio"][aria-checked="true"] > div:first-child {{
            border-color: var(--bank-primary) !important;
            background-color: var(--bank-primary) !important;
        }}
        [data-testid="stFileUploader"] section {{
            background-color: var(--bank-surface-alt) !important;
            border: 1px dashed var(--bank-border-strong) !important;
            color: var(--bank-text) !important;
            border-radius: 8px !important;
        }}
        .st-key-intake_pdf_dropzone [data-testid="stFileUploaderDropzoneInstructions"] {{
            display: none;
        }}
        [data-testid="stExpander"] {{
            background-color: var(--bank-surface) !important;
            border: 1px solid var(--bank-border) !important;
            border-radius: 8px !important;
        }}
        [data-testid="stExpander"] summary,
        [data-testid="stExpander"] summary p {{
            color: var(--bank-text) !important;
        }}

        /* Tabs */
        button[role="tab"],
        [role="tab"] {{
            color: var(--bank-muted) !important;
            font-weight: 500 !important;
        }}
        button[role="tab"][aria-selected="true"],
        [role="tab"][aria-selected="true"] {{
            color: var(--bank-primary-text) !important;
            font-weight: 600 !important;
            border-bottom-color: var(--bank-primary) !important;
        }}

        /* Buttons */
        :is(.stButton button[kind="primary"], .stFormSubmitButton button[kind="primaryFormSubmit"]) {{
            background-color: var(--bank-primary) !important;
            border-color: var(--bank-primary) !important;
            color: #FFFFFF !important;
            border-radius: 7px !important;
            font-weight: 600 !important;
        }}
        :is(.stButton button[kind="primary"], .stFormSubmitButton button[kind="primaryFormSubmit"]) p,
        :is(.stButton button[kind="primary"], .stFormSubmitButton button[kind="primaryFormSubmit"]) span {{
            color: #FFFFFF !important;
        }}
        :is(.stButton button[kind="primary"], .stFormSubmitButton button[kind="primaryFormSubmit"]):hover {{
            background-color: var(--bank-primary-hover) !important;
            border-color: var(--bank-primary-hover) !important;
        }}
        .stButton button[kind="secondary"] {{
            background-color: var(--bank-surface) !important;
            border: 1px solid var(--bank-border-strong) !important;
            color: var(--bank-text) !important;
            border-radius: 7px !important;
            font-weight: 500 !important;
        }}
        .stButton button[kind="secondary"]:hover {{
            background-color: var(--bank-surface-hover) !important;
            border-color: var(--bank-primary) !important;
        }}

        /* Alerts & Interactive Controls in both themes */
        [data-testid="stAlert"] {{
            background-color: var(--bank-surface-alt) !important;
            border: 1px solid var(--bank-border-strong) !important;
            color: var(--bank-text) !important;
            border-radius: 8px !important;
        }}
        [data-testid="stAlert"] p,
        [data-testid="stAlert"] span,
        [data-testid="stAlert"] li {{
            color: var(--bank-text) !important;
        }}
        [data-testid="stCheckbox"] label p,
        [data-testid="stRadio"] label p,
        [data-baseweb="tag"] {{
            color: var(--bank-text) !important;
        }}
        [data-baseweb="tag"] {{
            background-color: var(--bank-primary-soft) !important;
            border: 1px solid var(--bank-border-strong) !important;
        }}

        /* ---------------- Custom Reusable Banking Primitives ---------------- */
        .banking-brand {{
            display: flex;
            align-items: center;
            gap: 0.6rem;
            padding-bottom: 0.8rem;
            margin-bottom: 0.75rem;
            border-bottom: 1px solid rgba(148, 163, 184, 0.18);
        }}
        .banking-brand-mark {{
            width: 38px;
            height: 38px;
            border-radius: 10px;
            background-color: #227859;
            color: #FFFFFF;
            font-weight: 700;
            font-size: 0.85rem;
            display: flex;
            align-items: center;
            justify-content: center;
            flex-shrink: 0;
            letter-spacing: 0.03em;
        }}
        .banking-brand-title {{
            font-size: 0.98rem;
            font-weight: 700;
            color: #F8FAFC;
            line-height: 1.2;
        }}
        .banking-sidebar-section {{
            font-size: 0.68rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.07em;
            color: #A6C0B3;
            margin: 0.45rem 0 0.35rem 0;
        }}
        .banking-session-card {{
            background-color: rgba(255, 255, 255, 0.055);
            border: 1px solid rgba(148, 163, 184, 0.16);
            border-radius: 8px;
            padding: 0.6rem 0.75rem;
            margin-bottom: 0.45rem;
        }}
        .banking-session-name {{
            font-size: 0.85rem;
            font-weight: 600;
            color: #F8FAFC;
            overflow-wrap: anywhere;
        }}
        .banking-session-role {{
            font-size: 0.74rem;
            color: #A6C0B3;
            margin-top: 0.15rem;
            overflow-wrap: anywhere;
        }}
        [data-testid="stSidebar"] :is(.stButton button[kind="primary"], .stFormSubmitButton button[kind="primaryFormSubmit"]) {{
            background-color: #227859 !important;
            border-color: #227859 !important;
        }}
        [data-testid="stSidebar"] .stButton button[kind="secondary"] {{
            background-color: rgba(255, 255, 255, 0.055) !important;
            border-color: rgba(148, 163, 184, 0.24) !important;
            color: #E7F3EB !important;
        }}
        [data-testid="stSidebar"] [data-baseweb="radio"] + div {{
            color: #DDECE2 !important;
            font-size: 0.82rem;
        }}
        [data-testid="stSidebar"] [data-baseweb="radio"] > div:first-child {{
            background-color: transparent !important;
            border-color: #668578 !important;
        }}
        [data-testid="stSidebar"] [data-baseweb="radio"][aria-checked="true"] > div:first-child {{
            background-color: #58BF91 !important;
            border-color: #58BF91 !important;
        }}

        /* Page Header & Breadcrumbs */
        .banking-breadcrumbs {{
            font-size: 0.76rem;
            font-weight: 500;
            color: var(--bank-muted);
            margin-bottom: 0.25rem;
        }}
        .banking-header {{
            margin-bottom: 1rem;
            padding-bottom: 0.75rem;
            border-bottom: 1px solid var(--bank-border);
        }}
        .banking-eyebrow {{
            font-size: 0.71rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.08em;
            color: var(--bank-primary-text);
            margin-bottom: 0.18rem;
        }}
        .stApp h1.banking-title {{
            font-size: clamp(1.9rem, 3vw, 2.5rem);
            font-weight: 700;
            color: var(--bank-text);
            letter-spacing: -0.04em;
            line-height: 1.12;
            margin: 0;
            padding: 0;
            overflow-wrap: anywhere;
        }}
        .banking-subtitle {{
            font-size: 0.9rem;
            color: var(--bank-text-secondary);
            margin-top: 0.25rem;
            overflow-wrap: anywhere;
        }}
        .banking-case-context {{
            display: flex;
            flex-wrap: wrap;
            align-items: center;
            gap: 0.5rem;
            background: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-left: 3px solid var(--bank-primary);
            border-radius: 8px;
            padding: 0.7rem 0.85rem;
            margin: 0 0 1rem 0;
            box-shadow: var(--bank-shadow);
        }}
        .banking-case-id {{
            font-size: 0.78rem;
            color: var(--bank-primary-text);
            font-weight: 700;
            letter-spacing: 0.03em;
            overflow-wrap: anywhere;
        }}
        .banking-case-name {{
            font-size: 0.9rem;
            color: var(--bank-text);
            font-weight: 650;
            margin-right: 0.2rem;
            overflow-wrap: anywhere;
        }}
        .banking-case-meta {{
            color: var(--bank-muted);
            font-size: 0.76rem;
        }}
        .stApp h2.banking-section-title {{
            font-size: 1.12rem;
            padding: 0;
            font-weight: 600;
            color: var(--bank-text);
            margin: 0.1rem 0 0.12rem 0;
        }}
        .banking-section-sub {{
            font-size: 0.8rem;
            color: var(--bank-muted);
            margin-bottom: 0.65rem;
        }}

        /* KPI Row */
        .banking-kpi-grid {{
            display: grid;
            gap: 0.8rem;
            margin-bottom: 1rem;
        }}
        .banking-kpi-card {{
            background-color: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-radius: 10px;
            padding: 0.85rem 1rem;
            box-shadow: var(--bank-shadow);
            border-left: 3px solid var(--bank-border-strong);
        }}
        .banking-kpi-card.accent-indigo {{ border-left-color: var(--bank-primary); }}
        .banking-kpi-card.accent-teal {{ border-left-color: var(--bank-teal); }}
        .banking-kpi-card.accent-amber {{ border-left-color: var(--bank-amber); }}
        .banking-kpi-card.accent-coral {{ border-left-color: var(--bank-coral); }}
        .banking-kpi-label {{
            font-size: 0.85rem;
            font-weight: 600;
            color: var(--bank-text-secondary);
        }}
        .banking-kpi-value {{
            font-size: clamp(1.8rem, 3vw, 2.25rem);
            font-weight: 700;
            color: var(--bank-text);
            font-variant-numeric: tabular-nums;
            margin: 0.25rem 0 0.15rem 0;
            line-height: 1.15;
        }}
        .banking-kpi-value.status-value {{
            font-size: clamp(1.06rem, 2vw, 1.4rem);
            overflow-wrap: normal;
        }}
        .banking-kpi-meta {{
            font-size: 0.76rem;
            color: var(--bank-text-secondary);
        }}

        /* Key-Value Definition Grid */
        .banking-kv-grid {{
            display: grid;
            gap: 0.75rem 1rem;
            background-color: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-radius: 9px;
            padding: 0.9rem 1rem;
            margin-bottom: 0.85rem;
            box-shadow: var(--bank-shadow);
        }}
        .banking-kv-item {{ min-width: 0; }}
        .banking-kv-label {{
            font-size: 0.73rem;
            font-weight: 600;
            color: var(--bank-muted);
            margin-bottom: 0.18rem;
        }}
        .banking-kv-val {{
            font-size: 0.94rem;
            font-weight: 600;
            color: var(--bank-text);
            line-height: 1.35;
            word-break: break-word;
            font-variant-numeric: tabular-nums;
        }}
        .banking-kv-sub {{
            font-size: 0.73rem;
            color: var(--bank-muted);
            margin-top: 0.14rem;
        }}

        /* Badges / Pills */
        .banking-pill {{
            display: inline-block;
            padding: 0.16rem 0.55rem;
            border-radius: 5px;
            font-size: 0.73rem;
            font-weight: 600;
            line-height: 1.35;
            border: 1px solid transparent;
            white-space: nowrap;
        }}
        .pill-success {{
            background-color: var(--bank-success-bg);
            border-color: var(--bank-success-border);
            color: var(--bank-success-fg);
        }}
        .pill-warning {{
            background-color: var(--bank-warning-bg);
            border-color: var(--bank-warning-border);
            color: var(--bank-warning-fg);
        }}
        .pill-danger {{
            background-color: var(--bank-danger-bg);
            border-color: var(--bank-danger-border);
            color: var(--bank-danger-fg);
        }}
        .pill-info {{
            background-color: var(--bank-info-bg);
            border-color: var(--bank-info-border);
            color: var(--bank-info-fg);
        }}
        .pill-teal {{
            background-color: var(--bank-teal-bg);
            border-color: var(--bank-teal-border);
            color: var(--bank-teal-fg);
        }}
        .pill-purple {{
            background-color: var(--bank-purple-bg);
            border-color: var(--bank-purple-border);
            color: var(--bank-purple-fg);
        }}
        .pill-neutral {{
            background-color: var(--bank-neutral-bg);
            border-color: var(--bank-neutral-border);
            color: var(--bank-neutral-fg);
        }}

        /* Pipeline Visual Track */
        .banking-pipeline-bar {{
            display: flex;
            width: 100%;
            height: 12px;
            border-radius: 6px;
            overflow: hidden;
            background-color: var(--bank-surface-alt);
            border: 1px solid var(--bank-border);
            margin: 0.5rem 0 0.85rem 0;
        }}
        .banking-pipeline-seg {{
            height: 100%;
            min-width: 4px;
        }}
        .banking-pipeline-grid {{
            display: grid;
            gap: 0.55rem;
        }}
        .banking-pipeline-stage {{
            background-color: var(--bank-surface-alt);
            border: 1px solid var(--bank-border);
            border-radius: 8px;
            padding: 0.55rem 0.7rem;
        }}
        .banking-pipeline-stage-top {{
            display: flex;
            align-items: center;
            gap: 0.35rem;
            font-size: 0.72rem;
            color: var(--bank-text-secondary);
            font-weight: 600;
        }}
        .banking-dot {{
            width: 8px;
            height: 8px;
            border-radius: 50%;
            display: inline-block;
            flex-shrink: 0;
        }}
        .banking-pipeline-count {{
            font-size: 1.25rem;
            font-weight: 700;
            color: var(--bank-text);
            font-variant-numeric: tabular-nums;
            margin-top: 0.2rem;
        }}

        /* Wizard Progress Stepper */
        .banking-stepper {{
            display: grid;
            grid-template-columns: repeat(4, minmax(0, 1fr));
            gap: 0.65rem;
            margin-bottom: 1rem;
        }}
        .banking-step {{
            background-color: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-radius: 8px;
            padding: 0.6rem 0.75rem;
        }}
        .banking-step.is-active {{
            border-color: var(--bank-primary);
            background-color: var(--bank-primary-soft);
        }}
        .banking-step.is-done {{
            border-color: var(--bank-success-border);
            background-color: var(--bank-success-bg);
        }}
        .banking-step-num {{
            font-size: 0.68rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.06em;
            color: var(--bank-muted);
        }}
        .banking-step.is-active .banking-step-num {{ color: var(--bank-primary-text); }}
        .banking-step.is-done .banking-step-num {{ color: var(--bank-success-fg); }}
        .banking-step-title {{
            font-size: 0.84rem;
            font-weight: 600;
            color: var(--bank-text);
            margin-top: 0.12rem;
        }}

        /* Responsive Themed Banking Data Table */
        .banking-table-wrap {{
            width: 100%;
            overflow-x: auto;
            border: 1px solid var(--bank-border);
            border-radius: 8px;
            background-color: var(--bank-surface);
        }}
        .banking-table {{
            width: 100%;
            border-collapse: collapse;
            font-size: 0.83rem;
            color: var(--bank-text);
        }}
        .banking-table th {{
            text-align: left;
            padding: 0.58rem 0.75rem;
            font-size: 0.72rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.04em;
            color: var(--bank-muted);
            background-color: var(--bank-surface-alt);
            border-bottom: 1px solid var(--bank-border);
            white-space: nowrap;
        }}
        .banking-table td {{
            padding: 0.58rem 0.75rem;
            border-bottom: 1px solid var(--bank-border);
            color: var(--bank-text);
            vertical-align: middle;
            font-variant-numeric: tabular-nums;
            overflow-wrap: break-word;
            word-break: normal;
        }}
        .banking-table-wrap[aria-label="Document package inventory"] .banking-table {{
            min-width: 640px;
        }}
        .banking-table-wrap[aria-label="Document package inventory"] th {{
            white-space: normal;
        }}
        .banking-table-wrap[aria-label="Document package inventory"] th,
        .banking-table-wrap[aria-label="Document package inventory"] td {{
            padding-inline: 0.55rem;
        }}
        .banking-table th:first-child,
        .banking-table td:first-child {{
            min-width: 112px;
        }}
        .banking-table tbody tr:last-child td {{
            border-bottom: none;
        }}
        .banking-table tbody tr:hover {{
            background-color: var(--bank-surface-hover);
        }}

        /* Recommendation & Advisory Cards */
        .banking-rec-card {{
            border-radius: 8px;
            padding: 0.75rem 0.9rem;
            border: 1px solid var(--bank-border);
            background-color: var(--bank-surface);
        }}
        .banking-rec-label {{
            font-size: 0.7rem;
            font-weight: 700;
            text-transform: uppercase;
            letter-spacing: 0.05em;
            opacity: 0.85;
            margin-bottom: 0.18rem;
        }}
        .banking-rec-value {{
            font-size: 1.15rem;
            font-weight: 700;
            line-height: 1.25;
        }}
        .rec-approve {{
            background-color: var(--bank-success-bg);
            border-color: var(--bank-success-border);
            color: var(--bank-success-fg);
        }}
        .rec-reject {{
            background-color: var(--bank-danger-bg);
            border-color: var(--bank-danger-border);
            color: var(--bank-danger-fg);
        }}
        .rec-manual {{
            background-color: var(--bank-warning-bg);
            border-color: var(--bank-warning-border);
            color: var(--bank-warning-fg);
        }}
        .banking-banner {{
            border-radius: 8px;
            padding: 0.65rem 0.9rem;
            margin-bottom: 0.9rem;
            font-size: 0.84rem;
            line-height: 1.45;
            border: 1px solid var(--bank-border);
            background-color: var(--bank-surface);
        }}
        .banner-info {{
            background-color: var(--bank-info-bg);
            border-color: var(--bank-info-border);
            color: var(--bank-info-fg);
        }}
        .banner-warning {{
            background-color: var(--bank-warning-bg);
            border-color: var(--bank-warning-border);
            color: var(--bank-warning-fg);
        }}
        .banner-danger {{
            background-color: var(--bank-danger-bg);
            border-color: var(--bank-danger-border);
            color: var(--bank-danger-fg);
        }}
        .banking-factor {{
            background-color: var(--bank-surface-alt);
            border: 1px solid var(--bank-border);
            border-left-width: 3px;
            border-radius: 6px;
            padding: 0.5rem 0.75rem;
            margin-bottom: 0.45rem;
            font-size: 0.83rem;
            color: var(--bank-text);
            line-height: 1.4;
        }}
        .factor-positive {{ border-left-color: #10B981; }}
        .factor-negative {{ border-left-color: var(--bank-amber); }}
        .factor-blocking {{
            border-left-color: var(--bank-coral);
            background-color: var(--bank-danger-bg);
        }}
        .banking-empty {{
            background-color: var(--bank-surface-alt);
            border: 1px dashed var(--bank-border-strong);
            border-radius: 10px;
            padding: 1.35rem 1.25rem;
            text-align: center;
            color: var(--bank-text-secondary);
        }}
        .banking-empty-title {{
            font-size: 0.96rem;
            font-weight: 600;
            color: var(--bank-text);
            margin-bottom: 0.25rem;
        }}
        .banking-empty-sub {{
            font-size: 0.82rem;
            color: var(--bank-muted);
        }}

        /* Dark sidebar overrides (placed after global rules) */
        [data-testid="stSidebar"] p,
        [data-testid="stSidebar"] span,
        [data-testid="stSidebar"] label,
        [data-testid="stSidebar"] small,
        [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p,
        [data-testid="stSidebar"] [data-testid="stCheckbox"] label p,
        [data-testid="stSidebar"] [data-testid="stRadio"] label,
        [data-testid="stSidebar"] [data-testid="stRadio"] label p,
        [data-testid="stSidebar"] [data-testid="stRadio"] div[data-testid="stMarkdownContainer"] p,
        [data-testid="stSidebar"] [data-baseweb="radio"] + div {{
            color: #E7F3EB !important;
        }}
        [data-testid="stSidebar"] [data-testid="stCaptionContainer"],
        [data-testid="stSidebar"] [data-testid="stCaptionContainer"] p {{
            color: #B7CDC0 !important;
        }}
        [data-testid="stSidebar"] [data-testid="stExpander"],
        [data-testid="stSidebar"] [data-testid="stExpander"] details {{
            background-color: #1A332B !important;
            border: 1px solid rgba(148, 163, 184, 0.28) !important;
            border-radius: 8px !important;
        }}
        [data-testid="stSidebar"] [data-testid="stExpander"] details > summary,
        [data-testid="stSidebar"] [data-testid="stExpander"] summary {{
            background-color: #1F3A31 !important;
            color: #F8FAFC !important;
            border-radius: 7px !important;
        }}
        [data-testid="stSidebar"] [data-testid="stExpander"] details > summary:hover,
        [data-testid="stSidebar"] [data-testid="stExpander"] summary:hover {{
            background-color: #2A483D !important;
        }}
        [data-testid="stSidebar"] [data-testid="stExpander"] summary p,
        [data-testid="stSidebar"] [data-testid="stExpander"] summary span {{
            color: #F8FAFC !important;
        }}
        [data-testid="stSidebar"] [data-testid="stExpander"] svg,
        [data-testid="stSidebar"] [data-baseweb="select"] svg,
        [data-testid="stSidebar"] .react-aria-ComboBox svg,
        [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] svg,
        [data-testid="stSidebar"] .stTextInput button svg {{
            color: #D2E7D9 !important;
            fill: #D2E7D9 !important;
        }}
        [data-testid="stSidebar"] .stTextInput input,
        [data-testid="stSidebar"] [data-testid="stTextInputRootElement"],
        [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] > div,
        [data-testid="stSidebar"] [data-testid="stTextInputRootElement"] button,
        [data-testid="stSidebar"] [data-baseweb="input"],
        [data-testid="stSidebar"] [data-baseweb="input"] > div,
        [data-testid="stSidebar"] [data-baseweb="base-input"],
        [data-testid="stSidebar"] [data-baseweb="base-input"] > div,
        [data-testid="stSidebar"] .stTextInput button,
        [data-testid="stSidebar"] [data-baseweb="select"],
        [data-testid="stSidebar"] [data-baseweb="select"] > div,
        [data-testid="stSidebar"] [data-baseweb="select"] div,
        [data-testid="stSidebar"] .react-aria-ComboBox,
        [data-testid="stSidebar"] .react-aria-ComboBox [role="group"],
        [data-testid="stSidebar"] .react-aria-ComboBox input,
        [data-testid="stSidebar"] .react-aria-ComboBox button {{
            background-color: #203A31 !important;
            color: #F8FAFC !important;
            border-color: rgba(148, 163, 184, 0.34) !important;
        }}
        [data-testid="stSidebar"] [data-baseweb="select"] span,
        [data-testid="stSidebar"] [data-baseweb="select"] input,
        [data-testid="stSidebar"] .react-aria-ComboBox input {{
            color: #F8FAFC !important;
        }}
        [data-testid="stSidebar"] [data-testid="stRadio"] > div {{
            gap: 0.22rem !important;
        }}

        /* Workspace shell */
        [data-testid="stSidebar"] [role="radiogroup"] {{
            align-items: stretch;
        }}
        [data-testid="stSidebar"] [data-testid="stRadioOption"] > div > div:first-child:not([data-testid]) {{
            display: none;
        }}
        [data-testid="stSidebar"] [data-testid="stRadioOption"] {{
            width: 100%;
            border-radius: 8px;
            margin: 0;
            padding: 0.42rem 0.6rem;
        }}
        [data-testid="stSidebar"] [data-testid="stRadioOption"]:hover {{
            background: #203B31;
        }}
        [data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:checked) {{
            background: #2B4B3E;
            box-shadow: inset 3px 0 #71C9A1;
        }}
        [data-testid="stSidebar"] [data-testid="stRadioOption"]:has(input:focus-visible) {{
            outline: 2px solid #A1E6BE;
            outline-offset: -2px;
        }}
        [data-testid="stSidebar"] [data-testid="stRadio"] [data-testid="stMarkdownContainer"] p {{
            font-size: 0.86rem;
        }}
        .st-key-case_search {{
            max-width: 36rem;
        }}
        .st-key-overview_header .banking-header {{
            border: 0;
            padding: 0;
            margin: 0;
        }}
        .st-key-overview_header {{
            padding: 0.75rem 0 0.75rem;
        }}
        :is(.st-key-priority_tasks, .st-key-application_pipeline, .st-key-recent_applications) {{
            background: var(--bank-surface);
            border-color: var(--bank-border);
            border-radius: 12px;
        }}
        .st-key-priority_tasks [class*="st-key-priority_task_"] {{
            border-top: 1px solid var(--bank-border);
            padding: 0.75rem 0 0.25rem;
        }}
        .banking-task-title {{
            font-size: 0.95rem;
            font-weight: 650;
            margin-bottom: 0.25rem;
            overflow-wrap: anywhere;
        }}
        .banking-task-title span {{
            display: inline-block;
            color: var(--bank-muted);
            font-size: 0.76rem;
            font-weight: 500;
            margin-inline-start: 0.55rem;
        }}
        .banking-task-reason {{
            color: var(--bank-muted);
            font-size: 0.8rem;
            overflow-wrap: anywhere;
        }}

        /* Sign-in */
        .st-key-sign_in {{
            width: min(100%, 30rem);
            margin: clamp(1rem, 8vh, 5rem) auto 0;
            padding: clamp(0.65rem, 3vw, 1.5rem);
            background: var(--bank-surface);
            border: 1px solid var(--bank-border);
            border-radius: 16px;
            box-shadow: var(--bank-shadow);
        }}
        .st-key-sign_in .banking-brand {{
            border: 0;
            padding: 0;
            margin: 0;
        }}
        .st-key-sign_in .banking-brand-title {{
            color: var(--bank-text);
        }}
        .st-key-sign_in h1 {{
            font-size: 2rem;
            letter-spacing: -0.035em;
            padding: 0;
        }}

        /* Responsive tablet / narrow viewport rules (768px - 960px) */
        @media (max-width: 960px) {{
            .block-container {{
                padding-top: 2.9rem;
                padding-left: 1rem;
                padding-right: 1rem;
            }}
            .banking-kpi-grid,
            .banking-kv-grid,
            .banking-stepper,
            .banking-pipeline-grid {{
                grid-template-columns: repeat(2, minmax(0, 1fr)) !important;
            }}
        }}
        @media (max-width: 640px) {{
            .banking-kpi-grid,
            .banking-kv-grid,
            .banking-stepper,
            .banking-pipeline-grid {{
                grid-template-columns: minmax(0, 1fr) !important;
            }}
        }}
        </style>
        """,
        unsafe_allow_html=True,
    )


def format_inr(val: Optional[float]) -> str:
    """Format numeric value in INR notation, preserving valid zero (0.0)."""
    if val is None:
        return "N/A"
    return f"₹{float(val):,.2f}"


def format_compact_status(raw: Optional[str]) -> str:
    """Format uppercase domain/review tokens into readable compact title labels."""
    val = str(raw or "").strip().upper()
    mapping = {
        "APPROVE": "Approve",
        "APPROVED": "Approved",
        "REJECT": "Reject",
        "REJECTED": "Rejected",
        "MANUAL_REVIEW": "Manual Review",
        "NOT_EVALUATED": "Not Evaluated",
        "AI_MANUAL_REVIEW": "AI Review",
        "AWAITING_HUMAN_DECISION": "Awaiting Decision",
        "MISSING_DOCUMENTS": "Missing Docs",
        "INCOMPLETE_DOCS": "Incomplete Docs",
        "PIPELINE_FAILURE": "Pipeline Failed",
        "CROSS_AGENT_CONFLICT": "Conflict",
        "HIGH_RISK": "High Risk",
        "BORDERLINE_RISK": "Borderline Risk",
        "PENDING": "Pending",
        "IN_REVIEW": "In Review",
        "ADDITIONAL_INFO_REQUESTED": "Info Requested",
        "INVESTIGATION_REQUIRED": "Investigation",
        "SUCCESS": "Completed",
        "PARTIAL_SUCCESS": "Partial",
        "FAILED": "Failed",
        "UNDERWRITTEN": "Underwritten",
        "INCOMPLETE": "Incomplete",
        "SYNTHETIC_CATALOG": "Catalog",
        "UNAVAILABLE": "Unavailable",
        "CONSISTENT": "Consistent",
        "CONFLICT": "Conflict",
        "HUMAN_VERIFIED": "Human Verified",
        "ORIGINAL": "Original",
        "SUPPLEMENTARY": "Supplementary",
        "PROCESSED": "Processed",
        "UPLOADED": "Uploaded",
        "DUPLICATE_SKIPPED": "Duplicate Skipped",
        "PENDING_REPROCESSING": "Pending Reprocessing",
        "PENDING REPROCESSING": "Pending Reprocessing",
        "ON_DISK": "On Disk",
        "PRESENT (EXTRACTED)": "Present (Extracted)",
    }
    if val in mapping:
        return mapping[val]
    return val.replace("_", " ").title() if val else "—"


def status_variant_for(raw: Optional[str]) -> str:
    """Map an underwriting or review status string to a restrained semantic tone."""
    val = str(raw or "").strip().upper()
    if val in {
        "APPROVE",
        "APPROVED",
        "ELIGIBLE",
        "LOW",
        "NONE",
        "VALID",
        "SUCCESS",
        "COMPLETE",
        "COMPLETED",
        "PROCESSED",
        "HUMAN_VERIFIED",
        "HUMAN VERIFIED",
        "VERIFIED",
        "INCORPORATED",
    }:
        return "success"
    if val in {
        "REJECT",
        "REJECTED",
        "INELIGIBLE",
        "HIGH",
        "FAILED",
        "INVALID",
        "BLOCKING",
        "PIPELINE FAILED",
        "EXTRACTION FAILED",
        "CONFLICT",
    }:
        return "danger"
    if val in {
        "MANUAL_REVIEW",
        "MANUAL REVIEW",
        "BORDERLINE",
        "MEDIUM",
        "PENDING",
        "UPLOADED",
        "DUPLICATE_SKIPPED",
        "DUPLICATE SKIPPED",
        "PENDING_REPROCESSING",
        "PENDING REPROCESSING",
        "ADDITIONAL_INFO_REQUESTED",
        "INFO REQUESTED",
        "INVESTIGATION_REQUIRED",
        "INVESTIGATION",
        "PARTIAL_SUCCESS",
        "INCOMPLETE",
        "INCOMPLETE DOCS",
        "MISSING DOCS",
        "PARTIAL",
        "UNAVAILABLE",
        "REVIEW_REQUIRED",
    }:
        return "warning"
    if val in {
        "IN_REVIEW",
        "IN REVIEW",
        "UNDERWRITTEN",
        "CONSISTENT",
        "SUPPLEMENTARY",
        "AWAITING HUMAN VERIFICATION",
        "AWAITING VERIFICATION",
    }:
        return "info"
    if val in {"SYNTHETIC_CATALOG", "CATALOG", "SUBMITTED", "PRESENT (EXTRACTED)"}:
        return "teal"
    return "neutral"


def format_structured_conflicts(raw_items: Any) -> str:
    """Format dict/list conflict or invalid-field payloads cleanly for human display."""
    if not raw_items:
        return "None reported."
    if isinstance(raw_items, str):
        return raw_items
    if isinstance(raw_items, Mapping):
        parts: List[str] = []
        for field_name, detail in raw_items.items():
            if isinstance(detail, list):
                summary_bits: List[str] = []
                for entry in detail[:4]:
                    if isinstance(entry, Mapping):
                        src = entry.get("source") or entry.get("document") or "doc"
                        val = entry.get("value")
                        summary_bits.append(f"{src}: {val}")
                    else:
                        summary_bits.append(str(entry))
                parts.append(f"{field_name} ({'; '.join(summary_bits)})")
            elif isinstance(detail, Mapping):
                msg = detail.get("message") or detail.get("reason") or str(detail)
                parts.append(f"{field_name}: {msg}")
            else:
                parts.append(f"{field_name}: {detail}")
        return " | ".join(parts)
    if isinstance(raw_items, list):
        return "; ".join(str(x) for x in raw_items[:6])
    return str(raw_items)


def _has_partial_specialist_issue(record: Mapping[str, Any]) -> bool:
    """Return True when a PARTIAL_SUCCESS record has missing docs or failed/skipped specialists."""
    missing_count = record.get("documents_missing_count")
    if missing_count is not None:
        try:
            if int(missing_count) > 0:
                return True
        except (TypeError, ValueError):
            pass
    if record.get("missing_documents") or record.get("documents_missing"):
        return True
    snap = record.get("details_snapshot") or {}
    snap_pkg = (
        (snap.get("document_package") if isinstance(snap, Mapping) else None)
        or record.get("document_package")
        or {}
    )
    if isinstance(snap_pkg, Mapping) and snap_pkg.get("documents_missing"):
        return True
    doc_ver = (
        str(
            record.get("document_verification_status")
            or (
                snap.get("document_verification_status")
                if isinstance(snap, Mapping)
                else ""
            )
            or ""
        )
        .strip()
        .upper()
    )
    if doc_ver == "INCOMPLETE":
        return True
    statuses = record.get("agent_statuses") or {}
    if not statuses and isinstance(snap, Mapping):
        statuses = snap.get("agent_execution_details") or {}
    if isinstance(statuses, Mapping):
        for st_val in statuses.values():
            raw = st_val.get("status") if isinstance(st_val, Mapping) else st_val
            if str(raw or "").strip().upper() in {"FAILED", "SKIPPED"}:
                return True
    return False


def is_clean_awaiting_verification(record: Mapping[str, Any]) -> bool:
    """Return True when PARTIAL_SUCCESS represents a clean pre-review pause."""
    if str(record.get("pipeline_status") or "").strip().upper() != "PARTIAL_SUCCESS":
        return False
    if _has_partial_specialist_issue(record):
        return False
    human_dec = (
        str(record.get("latest_human_decision") or record.get("human_decision") or "")
        .strip()
        .upper()
    )
    human_rev = str(record.get("human_review_status") or "").strip().upper()
    if human_dec in {"APPROVE", "APPROVED", "REJECT", "REJECTED"} or human_rev in {
        "APPROVED",
        "REJECTED",
    }:
        return False
    return True


def format_pipeline_status_display(record: Mapping[str, Any]) -> str:
    """Format pipeline status without labeling clean pre-review pauses as Partial."""
    raw_pipe = str(record.get("pipeline_status") or "").strip().upper()
    if raw_pipe != "PARTIAL_SUCCESS":
        return format_compact_status(raw_pipe)
    if _has_partial_specialist_issue(record):
        return "Partial"
    human_dec = (
        str(record.get("latest_human_decision") or record.get("human_decision") or "")
        .strip()
        .upper()
    )
    human_rev = str(record.get("human_review_status") or "").strip().upper()
    if human_dec in {"APPROVE", "APPROVED", "REJECT", "REJECTED"} or human_rev in {
        "APPROVED",
        "REJECTED",
    }:
        return "Completed"
    return "Awaiting Human Verification"


def render_status_pill(label: str, variant: Optional[str] = None) -> str:
    """Return safe HTML markup for a restrained status pill."""
    tone = variant or status_variant_for(label)
    return f'<span class="banking-pill pill-{_esc(tone)}">{_esc(label)}</span>'


def render_breadcrumbs(items: Sequence[str]) -> None:
    """Render clean breadcrumb trail above page titles."""
    if not items:
        return
    trail = "  /  ".join(_esc(item) for item in items)
    st.markdown(
        f'<div class="banking-breadcrumbs">{trail}</div>',
        unsafe_allow_html=True,
    )


def render_page_header(
    eyebrow: str,
    title: str,
    subtitle: str = "",
    breadcrumbs: Optional[Sequence[str]] = None,
) -> None:
    """Render a consistent enterprise page header with optional breadcrumbs and subtitle."""
    if breadcrumbs:
        render_breadcrumbs(breadcrumbs)
    sub_html = (
        f'<div class="banking-subtitle">{_esc(subtitle)}</div>' if subtitle else ""
    )
    eyebrow_html = (
        f'<div class="banking-eyebrow">{_esc(eyebrow)}</div>' if eyebrow else ""
    )
    st.markdown(
        f'<div class="banking-header">{eyebrow_html}'
        f'<h1 class="banking-title">{_esc(title)}</h1>{sub_html}</div>',
        unsafe_allow_html=True,
    )


def render_case_context_bar(
    application_id: str,
    applicant_name: str,
    *,
    ai_recommendation: Optional[str] = None,
    human_review_status: Optional[str] = None,
    source: Optional[str] = None,
) -> None:
    """Render the persistent visual identity for the active case workspace."""
    badges: List[str] = []
    if ai_recommendation:
        badges.append(
            render_status_pill(
                f"AI: {format_compact_status(ai_recommendation)}",
                variant=status_variant_for(ai_recommendation),
            )
        )
    if human_review_status:
        badges.append(
            render_status_pill(
                f"Review: {format_compact_status(human_review_status)}",
                variant=status_variant_for(human_review_status),
            )
        )
    source_text = f" · {_esc(source.title())}" if source else ""
    st.markdown(
        f"<div class='banking-case-context'>"
        f"<span class='banking-case-id'>{_esc(application_id)}</span>"
        f"<span class='banking-case-name'>{_esc(applicant_name)}</span>"
        f"{''.join(badges)}"
        f"<span class='banking-case-meta'>Active case{source_text}</span>"
        f"</div>",
        unsafe_allow_html=True,
    )


def render_section_heading(title: str, subtitle: str = "") -> None:
    """Render a clean section heading and optional muted descriptor."""
    sub_html = (
        f'<div class="banking-section-sub">{_esc(subtitle)}</div>' if subtitle else ""
    )
    st.markdown(
        f'<h2 class="banking-section-title">{_esc(title)}</h2>{sub_html}',
        unsafe_allow_html=True,
    )


def render_kpi_row(items: Sequence[Dict[str, Any]]) -> None:
    """Render compact, tabular-numeral KPI cards in a balanced horizontal grid."""
    if not items:
        return
    cols = len(items)
    cards = []
    for item in items:
        meta = item.get("meta")
        accent = item.get("accent", "indigo")
        meta_html = f'<div class="banking-kpi-meta">{_esc(meta)}</div>' if meta else ""
        cards.append(
            f'<div class="banking-kpi-card accent-{_esc(accent)}">'
            f'<div class="banking-kpi-label">{_esc(item.get("label", ""))}</div>'
            f'<div class="banking-kpi-value{" status-value" if item.get("status_value") else ""}">{_esc(item.get("value", "—"))}</div>'
            f"{meta_html}"
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-kpi-grid" style="grid-template-columns: repeat({cols}, minmax(0, 1fr));">'
        + "".join(cards)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_kv_grid(
    items: Sequence[Tuple[str, str] | Tuple[str, str, str]],
    columns: int = 4,
) -> None:
    """Render a bordered definition grid without metric truncation."""
    if not items:
        return
    cells: List[str] = []
    for entry in items:
        label = entry[0]
        value = entry[1]
        sub = entry[2] if len(entry) > 2 else ""
        sub_html = f'<div class="banking-kv-sub">{_esc(sub)}</div>' if sub else ""
        cells.append(
            f'<div class="banking-kv-item">'
            f'<div class="banking-kv-label">{_esc(label)}</div>'
            f'<div class="banking-kv-val">{_esc(value)}</div>'
            f"{sub_html}"
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-kv-grid" style="grid-template-columns: repeat({int(columns)}, minmax(0, 1fr));">'
        + "".join(cells)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_wizard_progress(
    current_step: int, steps: Sequence[Tuple[int, str, str]]
) -> None:
    """Render structured 4-step wizard progress stepper."""
    cards: List[str] = []
    for step_num, short_title, desc in steps:
        if step_num < current_step:
            cls = "is-done"
            prefix = f"Step {step_num} · Completed"
        elif step_num == current_step:
            cls = "is-active"
            prefix = f"Step {step_num} · Current"
        else:
            cls = ""
            prefix = f"Step {step_num}"
        cards.append(
            f'<div class="banking-step {cls}" title="{_esc(desc)}">'
            f'<div class="banking-step-num">{_esc(prefix)}</div>'
            f'<div class="banking-step-title">{_esc(short_title)}</div>'
            f"</div>"
        )
    st.markdown(
        '<div class="banking-stepper">' + "".join(cards) + "</div>",
        unsafe_allow_html=True,
    )


def render_pipeline_visual(stages: Sequence[Dict[str, Any]]) -> None:
    """Render clean proportional pipeline bar and stage cards adapting to Light & Dark mode."""
    total = sum(int(s.get("count", 0)) for s in stages)
    if total > 0:
        segs = []
        for s in stages:
            cnt = int(s.get("count", 0))
            if cnt <= 0:
                continue
            pct = (cnt / total) * 100.0
            color = _esc(s.get("color", "#3730A3"))
            segs.append(
                f'<div class="banking-pipeline-seg" style="width:{pct:.2f}%;background-color:{color};" '
                f'title="{_esc(s.get("label"))}: {cnt}"></div>'
            )
        st.markdown(
            '<div class="banking-pipeline-bar">' + "".join(segs) + "</div>",
            unsafe_allow_html=True,
        )

    stage_cards = []
    for s in stages:
        cnt = int(s.get("count", 0))
        color = _esc(s.get("color", "#3730A3"))
        stage_cards.append(
            f'<div class="banking-pipeline-stage">'
            f'<div class="banking-pipeline-stage-top">'
            f'<span class="banking-dot" style="background-color:{color};"></span>'
            f'<span>{_esc(s.get("label", ""))}</span>'
            f"</div>"
            f'<div class="banking-pipeline-count">{cnt}</div>'
            f"</div>"
        )
    st.markdown(
        f'<div class="banking-pipeline-grid" style="grid-template-columns: repeat({len(stages)}, minmax(0, 1fr));">'
        + "".join(stage_cards)
        + "</div>",
        unsafe_allow_html=True,
    )


def render_banking_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    pill_columns: Optional[set[int]] = None,
    empty_message: str = "No records match the current selection.",
    *,
    scroll_label: Optional[str] = None,
) -> None:
    """Render an HTML-escaped, theme-adaptive enterprise data table without canvas dark-mode glare."""
    if not rows:
        render_empty_state("No Records", empty_message)
        return
    pill_cols = pill_columns or set()
    th_html = "".join(f"<th>{_esc(h)}</th>" for h in headers)
    tr_list: List[str] = []
    for row in rows:
        tds: List[str] = []
        for idx, cell in enumerate(row):
            if idx in pill_cols and str(cell).strip() not in {"", "—", "N/A"}:
                tds.append(f"<td>{render_status_pill(str(cell))}</td>")
            else:
                tds.append(f"<td>{_esc(cell)}</td>")
        tr_list.append("<tr>" + "".join(tds) + "</tr>")

    scroll_region = ""
    if scroll_label:
        st.caption("Scroll horizontally to see additional columns.")
        scroll_region = f' role="region" tabindex="0" aria-label="{_esc(scroll_label)}"'
    st.markdown(
        f"""
        <div class="banking-table-wrap"{scroll_region}>
            <table class="banking-table">
                <thead><tr>{th_html}</tr></thead>
                <tbody>{''.join(tr_list)}</tbody>
            </table>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_empty_state(title: str, description: str) -> None:
    """Render restrained banking empty-state card."""
    st.markdown(
        f"""
        <div class="banking-empty">
            <div class="banking-empty-title">{_esc(title)}</div>
            <div class="banking-empty-sub">{_esc(description)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def render_alert_box(title: str, message: str, variant: str = "info") -> None:
    """Render styled notice/alert banner across Light and Dark themes."""
    tone = variant if variant in {"info", "warning", "danger"} else "info"
    st.markdown(
        f"""
        <div class="banking-banner banner-{tone}">
            <strong>{_esc(title)}:</strong> {_esc(message)}
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_eligibility_metrics_summary(elig_res: EligibilityResult) -> str:
    """Format max eligible loan amount and DTI summary line for display."""
    dti_str = (
        f"`{elig_res.dti_ratio:.1f}%`" if elig_res.dti_ratio is not None else "`N/A`"
    )
    return (
        f"**Max Permitted Loan:** {format_inr(elig_res.max_eligible_amount)} | "
        f"**Calculated DTI:** {dti_str}"
    )


def render_hitl_banner() -> None:
    """Display mandatory human-in-the-loop governance banner."""
    render_alert_box(
        "Human Review Required",
        "AI underwriting outputs provide advisory decision support only. Final credit approval or rejection remains with an authorized human underwriter.",
        variant="info",
    )


def render_recommendation_badge(raw_outcome: Optional[str]) -> None:
    """Render mapped categorical AI recommendation card cleanly without fabrication."""
    val = str(raw_outcome or "MANUAL_REVIEW").upper()
    if val == "APPROVE":
        cls = "rec-approve"
        text = "Approve"
    elif val == "REJECT":
        cls = "rec-reject"
        text = "Reject"
    else:
        cls = "rec-manual"
        text = "Manual Review"
    st.markdown(
        f"""
        <div class="banking-rec-card {_esc(cls)}">
            <div class="banking-rec-label">AI Recommendation</div>
            <div class="banking-rec-value">{_esc(text)}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def format_risk_score_display(risk_score: Optional[float]) -> str:
    """Never render an unavailable risk score as 0.0."""
    if risk_score is None:
        return "Unavailable"
    return f"{float(risk_score):.1f} / 100"


def format_fraud_status_display(fraud_status: Optional[str]) -> str:
    """Never equate an unavailable fraud assessment to NONE/clean."""
    if not fraud_status or str(fraud_status).upper() == "UNAVAILABLE":
        return "UNAVAILABLE (Inspection Required)"
    return str(fraud_status).upper()


def render_factor_cards(
    positive_factors: List[str],
    negative_factors: List[str],
    blocking_factors: List[str],
) -> None:
    """Render a balanced support-versus-attention factor breakdown."""
    # A three-column split leaves a large dead area when a case has one short
    # blocking factor next to dense supportive/adverse evidence. Combining
    # adverse factors and safeguards creates a clearer underwriting comparison.
    c1, c2 = st.columns(2, gap="medium")
    with c1:
        st.markdown("**Positive Factors**")
        if positive_factors:
            for item in positive_factors:
                st.markdown(
                    f'<div class="banking-factor factor-positive">{_esc(item)}</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.caption("No positive factors recorded.")
    with c2:
        st.markdown("**Negative Factors**")
        if negative_factors:
            for item in negative_factors:
                st.markdown(
                    f'<div class="banking-factor factor-negative">{_esc(item)}</div>',
                    unsafe_allow_html=True,
                )
        else:
            st.caption("No negative factors recorded.")
    if blocking_factors:
        with c2:
            st.markdown("**Blocking Safeguards**")
            for item in blocking_factors:
                st.markdown(
                    f'<div class="banking-factor factor-blocking">{_esc(item)}</div>',
                    unsafe_allow_html=True,
                )


def render_fraud_assessment_panel(
    anom: Optional[Dict[str, Any]],
    *,
    show_kv_grid: bool = True,
    show_clean_banner: bool = True,
    table_heading: Optional[str] = None,
) -> None:
    """Render FraudAnomalyAgent status, distinguishing unavailable, incomplete, flagged, and clean."""
    if not isinstance(anom, dict) or not anom:
        render_alert_box(
            "Fraud Assessment Unavailable",
            "FraudAnomalyAgent output is unavailable; never treated as clean.",
            variant="danger",
        )
        return

    sev = str(anom.get("severity") or "").upper()
    status = str(anom.get("status") or "").upper()
    if (
        anom.get("available") is False
        or sev in {"UNAVAILABLE", "FAILED"}
        or status == "UNAVAILABLE"
    ):
        render_alert_box(
            "Fraud Assessment Unavailable",
            "FraudAnomalyAgent output is unavailable; never treated as clean.",
            variant="danger",
        )
        return

    flags = list(anom.get("flags") or [])
    missing_ev = list(anom.get("missing_evidence") or [])
    unresolved = list(anom.get("unresolved_concerns") or [])

    if show_kv_grid:
        render_kv_grid(
            [
                (
                    "Anomaly Severity",
                    format_fraud_status_display(anom.get("severity")),
                ),
                (
                    "Anomaly Score",
                    f"{float(anom.get('anomaly_score') or 0.0):.1f} / 100",
                ),
                ("Detected Flags", str(len(flags))),
            ],
            columns=3,
        )

    if missing_ev:
        st.info(
            "Unverified due to missing documents (not treated as fraud): "
            + ", ".join(str(x) for x in missing_ev)
        )

    if flags:
        if table_heading:
            st.markdown(f"**{table_heading}**")
        render_banking_table(
            headers=[
                "Rule",
                "Type",
                "Severity",
                "Observed",
                "Expected",
                "Description",
            ],
            rows=[
                [
                    str(f.get("rule_id", "")),
                    str(f.get("anomaly_type", "")),
                    str(f.get("severity", "")),
                    str(f.get("observed_value", "")),
                    str(f.get("expected_value", "")),
                    str(f.get("description", "")),
                ]
                for f in flags
            ],
            pill_columns={2},
        )
        st.caption("Anomalies require human investigation and are NOT proof of fraud.")
    elif (
        status in {"PARTIAL", "REQUIRES_REVIEW", "INCOMPLETE"}
        or bool(missing_ev)
        or bool(unresolved)
    ):
        render_alert_box(
            "Fraud Screening Incomplete",
            "No anomalies fired on currently available files, but screening is incomplete due to missing or unverified evidence; NOT treated as verified clean.",
            variant="warning",
        )
    elif show_clean_banner:
        st.success(
            "No cross-document anomalies detected among complete available documents. "
            "Note: absence of flags is not independent proof of document authenticity."
        )


def render_conflicts_panel(conflicts: List[Any]) -> None:
    """Render cross-agent consistency conflicts explicitly (supports dicts or summary strings)."""
    if not conflicts:
        st.success("No cross-agent consistency contradictions detected.")
        return
    st.error(f"{len(conflicts)} cross-agent consistency conflict(s) detected:")
    for conflict in conflicts:
        if isinstance(conflict, dict):
            cid = conflict.get("conflict_id", "CONFLICT")
            sev = conflict.get("severity", "BLOCKING")
            desc = conflict.get("description", "")
            sources = ", ".join(conflict.get("conflicting_sources", [])) or "N/A"
            auth = conflict.get("authoritative_source", "N/A")
            st.markdown(
                f"- **`{cid}` ({sev})**: {desc}  \n"
                f"  *Sources:* `{sources}` | *Authoritative:* `{auth}`"
            )
        else:
            st.markdown(f"- **`CONFLICT` (BLOCKING)**: {_esc(conflict)}")


def render_human_vs_ai_summary_panel(case_summary: Dict[str, Any]) -> None:
    """Display AI recommendation, pipeline status, human review status, and human decision separately."""
    ai_rec = format_compact_status(
        case_summary.get("ai_recommendation", "NOT_EVALUATED")
    )
    pipe_st = case_summary.get("execution_status") or format_compact_status(
        case_summary.get("pipeline_status", "NOT_STARTED")
    )
    rev_st = format_compact_status(case_summary.get("human_review_status", "PENDING"))
    hum_dec = case_summary.get("human_decision")
    latest_rev = case_summary.get("latest_review")

    hum_dec_disp = format_compact_status(hum_dec) if hum_dec else "Not yet recorded"
    reviewer_note = (
        f"By {latest_rev['reviewer_id']} ({str(latest_rev.get('review_timestamp', ''))[:19].replace('T', ' ')} UTC)"
        if latest_rev
        else "Awaiting underwriter action"
    )

    render_kv_grid(
        [
            ("1. AI Recommendation", ai_rec, "Advisory decision support only"),
            (
                "2. Pipeline Execution",
                pipe_st,
                case_summary.get("execution_detail") or "Automated workflow health",
            ),
            ("3. Human Review Status", rev_st, "Current queue state"),
            ("4. Final Human Decision", hum_dec_disp, reviewer_note),
        ],
        columns=4,
    )

    if latest_rev and latest_rev.get("reviewer_user_id"):
        st.caption(
            f"Verified Reviewer: `{latest_rev.get('reviewer_username') or latest_rev['reviewer_id']}` "
            f"(ID `{latest_rev['reviewer_user_id']}`, Role `{latest_rev.get('reviewer_role') or 'N/A'}`)"
        )
    else:
        try:
            from app.ui.state import (
                get_authenticated_ui_user,
                is_api_mode_enabled,
            )

            api_mode = is_api_mode_enabled()
            auth_user = get_authenticated_ui_user()
        except Exception:
            api_mode = False
            auth_user = None
        if api_mode and auth_user is not None:
            st.caption(
                f"FastAPI JWT/RBAC session active as `{auth_user.username}` "
                f"(ID `{auth_user.user_id}`, Role `{auth_user.role.value}`)."
            )
        elif api_mode:
            st.caption(
                "FastAPI backend mode active. Sign in via the sidebar for verified JWT/RBAC reviewer attribution."
            )
        else:
            st.caption(
                "Local session attribution active. Sign in via the sidebar or use the FastAPI `/api/v1` backend for verified JWT/RBAC attribution."
            )
