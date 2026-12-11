"""Design tokens and stylesheet for the underwriting workbench (Midnight Indigo).

One place for colour, type and spacing. Components reference the CSS
variables defined here (``--bank-*``) and never hard-code colours, so the
light and dark themes stay in step.
"""

from __future__ import annotations

from typing import Dict, Optional

import streamlit as st

from app.ui.state import STATE_UI_THEME

# Semantic colours are shared by both palettes' meaning: green = approve /
# verified, red = reject / blocking, amber = manual review / warning,
# blue = in progress / info, grey = pending. The brand indigo is used only for
# navigation, primary actions and selection, never for a decision outcome.
THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "light": {
        "bg": "#F7F8FB",
        "surface": "#FFFFFF",
        "surface_alt": "#F9FAFC",
        "surface_hover": "#F1F3F9",
        "border": "#E2E8F0",
        "border_strong": "#CBD5E1",
        "text": "#0F172A",
        "text_secondary": "#334155",
        "muted": "#64748B",
        "primary": "#3730A3",
        "primary_hover": "#312E81",
        "primary_soft": "#EEF0FF",
        "primary_text": "#3730A3",
        "teal": "#0E7490",
        "teal_soft": "#ECFEFF",
        "amber": "#B54708",
        "coral": "#B42318",
        "purple": "#6941C6",
        "success_bg": "#ECFDF3",
        "success_border": "#ABEFC6",
        "success_fg": "#067647",
        "warning_bg": "#FFFAEB",
        "warning_border": "#FEDF89",
        "warning_fg": "#B54708",
        "danger_bg": "#FEF3F2",
        "danger_border": "#FECDCA",
        "danger_fg": "#B42318",
        "info_bg": "#EFF8FF",
        "info_border": "#B2DDFF",
        "info_fg": "#175CD3",
        "purple_bg": "#F4F3FF",
        "purple_border": "#D9D6FE",
        "purple_fg": "#5925DC",
        "teal_bg": "#ECFDFF",
        "teal_border": "#A5F0FC",
        "teal_fg": "#0E7090",
        "neutral_bg": "#F2F4F7",
        "neutral_border": "#E4E7EC",
        "neutral_fg": "#475467",
        "shadow": "0 1px 2px rgba(15, 23, 42, 0.04)",
        "input_bg": "#FFFFFF",
        "grid_filter": "none",
        "color_scheme": "light",
    },
    "dark": {
        "bg": "#0B1020",
        "surface": "#121829",
        "surface_alt": "#161D31",
        "surface_hover": "#1B2340",
        "border": "#232C45",
        "border_strong": "#33405F",
        "text": "#E6E9F2",
        "text_secondary": "#C3C9D9",
        "muted": "#8D96AD",
        "primary": "#6366F1",
        "primary_hover": "#4F46E5",
        "primary_soft": "#1E2350",
        "primary_text": "#A5B4FC",
        "teal": "#67E8F9",
        "teal_soft": "#123040",
        "amber": "#FDB022",
        "coral": "#F97066",
        "purple": "#BDB4FE",
        "success_bg": "rgba(23, 178, 106, 0.14)",
        "success_border": "rgba(23, 178, 106, 0.38)",
        "success_fg": "#75E0A7",
        "warning_bg": "rgba(247, 144, 9, 0.14)",
        "warning_border": "rgba(247, 144, 9, 0.38)",
        "warning_fg": "#FEC84B",
        "danger_bg": "rgba(240, 68, 56, 0.14)",
        "danger_border": "rgba(240, 68, 56, 0.40)",
        "danger_fg": "#FDA29B",
        "info_bg": "rgba(46, 144, 250, 0.14)",
        "info_border": "rgba(46, 144, 250, 0.38)",
        "info_fg": "#84CAFF",
        "purple_bg": "rgba(122, 90, 248, 0.16)",
        "purple_border": "rgba(122, 90, 248, 0.40)",
        "purple_fg": "#BDB4FE",
        "teal_bg": "rgba(6, 174, 212, 0.14)",
        "teal_border": "rgba(6, 174, 212, 0.38)",
        "teal_fg": "#67E3F9",
        "neutral_bg": "#1A2136",
        "neutral_border": "#2B3550",
        "neutral_fg": "#C3C9D9",
        "shadow": "0 1px 2px rgba(0, 0, 0, 0.4)",
        "input_bg": "#0F1526",
        # st.dataframe draws on a canvas with the static (light) config theme,
        # which CSS colours cannot reach; invert it in the dark theme.
        "grid_filter": "invert(0.88) hue-rotate(180deg)",
        "color_scheme": "dark",
    },
}


def get_ui_theme() -> str:
    """Return the active theme name ('light' or 'dark')."""
    raw = str(st.session_state.get(STATE_UI_THEME, "light")).strip().lower()
    return "dark" if raw == "dark" else "light"


def get_theme_tokens(theme: Optional[str] = None) -> Dict[str, str]:
    """Return the token dictionary for a theme (defaults to the active one)."""
    resolved = theme if theme in THEME_PALETTES else get_ui_theme()
    return THEME_PALETTES[resolved]


def _variables(t: Dict[str, str]) -> str:
    names = {
        "bg": "bg",
        "surface": "surface",
        "surface_alt": "surface-alt",
        "surface_hover": "surface-hover",
        "border": "border",
        "border_strong": "border-strong",
        "text": "text",
        "text_secondary": "text-secondary",
        "muted": "muted",
        "primary": "primary",
        "primary_hover": "primary-hover",
        "primary_soft": "primary-soft",
        "primary_text": "primary-text",
        "input_bg": "input-bg",
        "grid_filter": "grid-filter",
    }
    lines = [f"--bank-{css}: {t[key]};" for key, css in names.items()]
    for tone in ("success", "warning", "danger", "info", "purple", "teal", "neutral"):
        for part in ("bg", "border", "fg"):
            lines.append(f"--bank-{tone}-{part}: {t[f'{tone}_{part}']};")
    return "\n".join(lines)


_STYLESHEET = """
html, body, [data-testid="stAppViewContainer"], [data-testid="stMain"] {
  background: var(--bank-bg) !important;
  color: var(--bank-text);
  color-scheme: COLOR_SCHEME;
  font-feature-settings: "cv11", "ss01";
}
[data-testid="stHeader"] { background: transparent !important; height: 0; }
[data-testid="stMainBlockContainer"], .block-container {
  padding-top: 1.6rem !important; padding-bottom: 3rem !important; max-width: 1320px;
}
h1, h2, h3, h4 { color: var(--bank-text) !important; letter-spacing: -0.01em; }
p, li, label, span, div { font-variant-numeric: tabular-nums; }
a { color: var(--bank-primary-text); }
[data-testid="stCaptionContainer"], .stCaption, small { color: var(--bank-muted) !important; }
hr { border-color: var(--bank-border) !important; }

/* Sidebar: white rail with a quiet list navigation */
[data-testid="stSidebar"] {
  background: var(--bank-surface) !important;
  border-right: 1px solid var(--bank-border);
  min-width: 248px !important; max-width: 248px !important;
}
[data-testid="stSidebar"] [data-testid="stSidebarContent"] { padding-top: 0.25rem; }
[data-testid="stSidebar"] * { color: var(--bank-text-secondary); }
[data-testid="stSidebar"] [data-testid="stRadio"] > div[role="radiogroup"] { gap: 2px; }
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"] {
  padding: 8px 10px; border-radius: 6px; margin: 0; width: 100%;
  transition: background 120ms ease;
}
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:hover { background: var(--bank-surface-hover); }
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"] > div:first-child { display: none; }
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) {
  background: var(--bank-primary-soft);
}
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) p {
  color: var(--bank-primary-text) !important; font-weight: 600;
}
[data-testid="stSidebar"] [data-testid="stRadio"] p { font-size: 0.9rem; }
/* Streamlit's own borders follow the active theme, not config.toml. */
[data-testid="stVerticalBlock"], [data-testid="stExpander"] details, [data-testid="stExpanderDetails"],
[data-testid="stPopoverBody"], [data-testid="stDataFrame"] { border-color: var(--bank-border) !important; }
/* Streamlit >= 1.50 renders radios with react-aria: hide the dot, style the row. */
[data-testid="stSidebar"] [data-testid="stRadio"] > label[data-testid="stWidgetLabel"] { display: none; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] {
  padding: 7px 10px; border-radius: 6px; margin: 0; width: 100%; cursor: pointer;
  transition: background 120ms ease;
}
[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover { background: var(--bank-surface-hover); }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] > div > div:first-child:not([data-testid]) { display: none; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] { background: var(--bank-primary-soft); }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p {
  color: var(--bank-primary-text) !important; font-weight: 600;
}
[data-testid="stSidebar"] label[data-testid="stRadioOption"] p [role="img"] { margin-right: 6px; font-size: 1.1rem; opacity: .8; }
.bank-brand { display: flex; align-items: center; gap: 10px; padding: 6px 4px 18px; }
.bank-brand-mark {
  width: 30px; height: 30px; border-radius: 7px; background: var(--bank-primary);
  color: #fff !important; font-weight: 700; font-size: 0.78rem; display: flex;
  align-items: center; justify-content: center; letter-spacing: 0.02em;
}
.bank-brand-name { font-weight: 650; color: var(--bank-text) !important; font-size: 0.95rem; line-height: 1.15; }
.bank-brand-sub { font-size: 0.72rem; color: var(--bank-muted) !important; }
.bank-side-label { font-size: 0.72rem; color: var(--bank-muted) !important; margin: 10px 4px 6px; font-weight: 600; }
.bank-account { border-top: 1px solid var(--bank-border); padding: 14px 4px 4px; margin-top: 18px; }
.bank-account-name { font-weight: 600; color: var(--bank-text) !important; font-size: 0.88rem; }
.bank-account-role { font-size: 0.76rem; color: var(--bank-muted) !important; }
.bank-avatar {
  width: 32px; height: 32px; border-radius: 50%; background: var(--bank-neutral-bg);
  border: 1px solid var(--bank-border); display: inline-flex; align-items: center;
  justify-content: center; font-weight: 600; font-size: 0.75rem; color: var(--bank-text-secondary) !important;
}

/* Buttons */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button,
[data-testid="stPopover"] > div > button {
  border-radius: 6px !important; font-weight: 550 !important; min-height: 38px;
  border: 1px solid var(--bank-border-strong) !important; background: var(--bank-surface) !important;
  color: var(--bank-text) !important; box-shadow: var(--bank-shadow);
}
.stButton > button:hover, [data-testid="stPopover"] > div > button:hover {
  border-color: var(--bank-primary) !important; color: var(--bank-primary-text) !important;
  background: var(--bank-surface-hover) !important;
}
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] {
  background: var(--bank-primary) !important; border-color: var(--bank-primary) !important; color: #fff !important;
}
.stButton > button[kind="primary"] p, [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] p { color: #fff !important; }
.stButton > button[kind="primary"]:hover { background: var(--bank-primary-hover) !important; color: #fff !important; }
.stButton > button[kind="tertiary"] {
  border: 0 !important; background: transparent !important; box-shadow: none; color: var(--bank-primary-text) !important;
  min-height: 0; padding: 2px 0 !important;
}
.stButton > button:disabled { opacity: 0.55; }

/* Inputs */
[data-baseweb="input"], [data-baseweb="base-input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] {
  background: var(--bank-input-bg) !important; border-color: var(--bank-border-strong) !important; border-radius: 6px !important;
}
[data-baseweb="input"] input, [data-baseweb="textarea"] textarea, [data-baseweb="select"] div { color: var(--bank-text) !important; }
/* Typed values: Streamlit paints them with the static config textColor
   (light), so every text-like control is set from the active theme. */
[data-testid="stMain"] input:not([type="checkbox"]):not([type="radio"]):not([type="range"]),
[data-testid="stMain"] textarea, [data-testid="stSidebar"] input[type="text"],
.st-key-sign_in input {
  color: var(--bank-text) !important; -webkit-text-fill-color: var(--bank-text) !important;
  caret-color: var(--bank-text) !important;
}
[data-testid="stMain"] input::placeholder, [data-testid="stMain"] textarea::placeholder, .st-key-sign_in input::placeholder {
  color: var(--bank-muted) !important; -webkit-text-fill-color: var(--bank-muted) !important; opacity: 1;
}
[data-testid="stMain"] input:disabled, [data-testid="stMain"] textarea:disabled {
  color: var(--bank-muted) !important; -webkit-text-fill-color: var(--bank-muted) !important;
}
[data-testid="stTextArea"] textarea, [data-testid="stDateInput"] [data-baseweb="input"],
[data-testid="stTimeInput"] [data-baseweb="input"], [data-testid="stMultiSelect"] [data-baseweb="select"] > div {
  background-color: var(--bank-input-bg) !important;
}
[data-testid="stDataFrame"] { filter: var(--bank-grid-filter); }
[role="listbox"] [role="option"], [role="listbox"] [role="option"] * { color: var(--bank-text) !important; }
[role="listbox"] [role="option"][aria-selected="true"], [role="listbox"] [role="option"]:hover,
[role="listbox"] [role="option"][data-focused="true"] { background: var(--bank-surface-hover) !important; }
[data-testid="stMarkdownContainer"] p > code, [data-testid="stMarkdownContainer"] li > code {
  background: var(--bank-neutral-bg) !important; color: var(--bank-text) !important; border: 1px solid var(--bank-neutral-border);
}
[data-testid="stFileUploaderDropzone"] button { background: var(--bank-surface) !important; color: var(--bank-text) !important; border-color: var(--bank-border-strong) !important; }
[data-testid="stTooltipContent"], [data-baseweb="tooltip"] > div { background: var(--bank-surface) !important; color: var(--bank-text) !important; }
[data-testid="stFileUploaderDropzone"] { background: var(--bank-surface-alt) !important; border-color: var(--bank-border-strong) !important; }
[data-testid="stFileUploaderDropzone"] *, [data-testid="stFileUploaderFile"] * { color: var(--bank-text-secondary) !important; }
[data-testid="stMarkdownContainer"] table td, [data-testid="stMarkdownContainer"] table th,
[data-testid="stTable"] td, [data-testid="stTable"] th { color: var(--bank-text) !important; border-color: var(--bank-border) !important; }
[data-testid="stExpander"] summary, [data-testid="stExpander"] summary p { color: var(--bank-text) !important; }
[data-testid="stExpander"] summary { background: var(--bank-surface) !important; }
[data-testid="stExpander"] summary:hover { background: var(--bank-surface-hover) !important; }
[data-testid="stText"], [data-testid="stText"] *, [data-testid="stMetricValue"], [data-testid="stMetricValue"] *,
[data-testid="stJson"] *, [data-testid="stMarkdownContainer"] { color: var(--bank-text); }
[data-testid="stText"], [data-testid="stText"] *, [data-testid="stMetricValue"] * { color: var(--bank-text) !important; }
[data-testid="stMetricLabel"] * { color: var(--bank-muted) !important; }
[data-testid="stCheckbox"] label p, [data-testid="stRadio"] label p { color: var(--bank-text) !important; }
[data-testid="stWidgetLabel"] p { font-size: 0.8rem !important; color: var(--bank-text-secondary) !important; font-weight: 550; }
[data-baseweb="popover"] [role="listbox"], [data-baseweb="menu"] { background: var(--bank-surface) !important; }
[data-baseweb="popover"] [role="option"] { color: var(--bank-text) !important; }
[data-baseweb="tag"] { background: var(--bank-primary-soft) !important; color: var(--bank-primary-text) !important; }
[data-testid="stTextInputRootElement"], [data-testid="stTextInputRootElement"] > div,
[data-testid="stNumberInputContainer"], [data-testid="stNumberInputContainer"] > div,
[data-testid="stMultiSelect"] .react-aria-ComboBox > div, [data-testid="stMultiSelect"] .react-aria-ComboBox button,
[data-testid="stSelectbox"] .react-aria-ComboBox [role="group"],
[data-testid="stSelectbox"] .react-aria-ComboBox input,
[data-testid="stSelectbox"] .react-aria-ComboBox button {
  background-color: var(--bank-input-bg) !important; color: var(--bank-text) !important;
  border-color: var(--bank-border-strong) !important;
}
[data-testid="stSelectbox"] .react-aria-ComboBox [role="group"], [data-testid="stTextInputRootElement"] { border-radius: 6px !important; }
[data-testid="stSelectbox"] .react-aria-ComboBox svg, [data-testid="stTextInputRootElement"] svg { color: var(--bank-muted) !important; fill: var(--bank-muted) !important; }
[data-testid="stNumberInputStepDown"], [data-testid="stNumberInputStepUp"] { background: var(--bank-surface-alt) !important; color: var(--bank-text) !important; }
[data-testid="stSelectboxVirtualDropdown"], [role="listbox"] { background: var(--bank-surface) !important; color: var(--bank-text) !important; border: 1px solid var(--bank-border) !important; border-radius: 8px !important; }
[role="listbox"] [role="option"]:hover, [role="listbox"] [role="option"][aria-selected="true"] { background: var(--bank-surface-hover) !important; }

/* Containers, expanders, tabs */
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"]) { border-radius: 8px; }
div[data-testid="stVerticalBlockBorderWrapper"][style*="border"] , .st-emotion-cache-bordered {
  background: var(--bank-surface);
}
[data-testid="stExpander"] details {
  border: 1px solid var(--bank-border) !important; border-radius: 8px !important; background: var(--bank-surface);
}
[data-testid="stExpander"] summary { padding: 0.7rem 1rem !important; }
[data-testid="stExpander"] summary p { font-weight: 550; color: var(--bank-text) !important; font-size: 0.9rem; }
[data-testid="stExpander"] summary:hover p { color: var(--bank-primary-text) !important; }
[data-testid="stTabs"] [role="tablist"] { gap: 22px; border-bottom: 1px solid var(--bank-border); }
[data-testid="stTabs"] [role="tab"] { padding: 10px 2px !important; background: transparent !important; }
[data-testid="stTabs"] [role="tab"] p { font-size: 0.9rem; color: var(--bank-muted) !important; font-weight: 550; }
[data-testid="stTabs"] [role="tab"][aria-selected="true"] p { color: var(--bank-primary-text) !important; }
[data-testid="stTabs"] [data-baseweb="tab-highlight"] { background: var(--bank-primary) !important; height: 2px; }
[data-testid="stTabs"] [data-baseweb="tab-border"] { display: none; }
[data-testid="stAlert"] { border-radius: 8px; }
[data-testid="stMetric"] { background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: 8px; padding: 14px 16px; }
[data-testid="stMetricLabel"] p { color: var(--bank-muted) !important; font-size: 0.78rem !important; }
[data-testid="stMetricValue"] { color: var(--bank-text) !important; font-size: 1.55rem !important; font-weight: 650; }
[data-testid="stFileUploader"] section { border: 1px dashed var(--bank-border-strong) !important; background: var(--bank-surface-alt) !important; border-radius: 8px; }

/* Page header */
.bank-crumbs { font-size: 0.78rem; color: var(--bank-muted); margin-bottom: 4px; }
.bank-crumbs b { color: var(--bank-text-secondary); font-weight: 550; }
.bank-page-title { font-size: 1.55rem; font-weight: 680; margin: 0; line-height: 1.2; color: var(--bank-text); }
.bank-page-sub { color: var(--bank-muted); font-size: 0.9rem; margin-top: 4px; }
.banking-header { margin-bottom: 14px; }
.banking-eyebrow { display: none; }
.banking-title { font-size: 1.55rem !important; font-weight: 680 !important; margin: 0 !important; padding: 0 !important; }
.banking-subtitle { color: var(--bank-muted); font-size: 0.9rem; margin-top: 4px; }
.banking-breadcrumbs { font-size: 0.78rem; color: var(--bank-muted); margin-bottom: 4px; }
.banking-section-title { font-size: 1rem !important; font-weight: 650 !important; margin: 4px 0 2px !important; padding: 0 !important; }
.banking-section-sub { color: var(--bank-muted); font-size: 0.82rem; margin-bottom: 10px; }

/* Pills / chips */
.banking-pill, .bank-chip {
  display: inline-flex; align-items: center; gap: 6px; padding: 2px 9px; border-radius: 999px;
  font-size: 0.75rem; font-weight: 600; line-height: 1.5; border: 1px solid transparent; white-space: nowrap;
}
.banking-pill::before, .bank-chip::before { content: ""; width: 6px; height: 6px; border-radius: 50%; background: currentColor; opacity: 0.85; }
.pill-success { background: var(--bank-success-bg); color: var(--bank-success-fg); border-color: var(--bank-success-border); }
.pill-danger { background: var(--bank-danger-bg); color: var(--bank-danger-fg); border-color: var(--bank-danger-border); }
.pill-warning { background: var(--bank-warning-bg); color: var(--bank-warning-fg); border-color: var(--bank-warning-border); }
.pill-info { background: var(--bank-info-bg); color: var(--bank-info-fg); border-color: var(--bank-info-border); }
.pill-teal { background: var(--bank-teal-bg); color: var(--bank-teal-fg); border-color: var(--bank-teal-border); }
.pill-purple { background: var(--bank-purple-bg); color: var(--bank-purple-fg); border-color: var(--bank-purple-border); }
.pill-neutral { background: var(--bank-neutral-bg); color: var(--bank-neutral-fg); border-color: var(--bank-neutral-border); }
.bank-id { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 0.8rem; color: var(--bank-text-secondary); background: var(--bank-neutral-bg); border: 1px solid var(--bank-border); border-radius: 4px; padding: 1px 6px; }

/* Definition grid and KPI tiles */
.banking-kv-grid { display: grid; gap: 0; border: 1px solid var(--bank-border); border-radius: 8px; background: var(--bank-surface); overflow: hidden; margin: 6px 0 12px; }
.banking-kv-item { padding: 12px 14px; border-right: 1px solid var(--bank-border); border-bottom: 1px solid var(--bank-border); margin: 0 -1px -1px 0; }
.banking-kv-label { font-size: 0.74rem; color: var(--bank-muted); margin-bottom: 3px; }
.banking-kv-val { font-weight: 600; color: var(--bank-text); font-size: 0.92rem; overflow-wrap: anywhere; }
.banking-kv-sub { font-size: 0.74rem; color: var(--bank-muted); margin-top: 2px; }
.banking-kpi-grid { display: grid; gap: 12px; margin: 4px 0 16px; }
.banking-kpi-card { background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: 8px; padding: 14px 16px; }
.banking-kpi-label { font-size: 0.78rem; color: var(--bank-muted); }
.banking-kpi-value { font-size: 1.6rem; font-weight: 680; color: var(--bank-text); margin-top: 2px; line-height: 1.2; }
.banking-kpi-value.status-value { font-size: 1.1rem; }
.banking-kpi-meta { font-size: 0.76rem; color: var(--bank-muted); margin-top: 4px; }

/* Tables */
.banking-table-wrap { border: 1px solid var(--bank-border); border-radius: 8px; overflow-x: auto; background: var(--bank-surface); margin: 6px 0 12px; }
.banking-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
.banking-table thead th { text-align: left; font-weight: 600; font-size: 0.75rem; color: var(--bank-muted); background: var(--bank-surface-alt); padding: 9px 12px; border-bottom: 1px solid var(--bank-border); white-space: nowrap; }
.banking-table tbody td { padding: 10px 12px; border-bottom: 1px solid var(--bank-border); color: var(--bank-text); vertical-align: top; }
.banking-table tbody tr:last-child td { border-bottom: 0; }
.banking-table tbody tr:hover td { background: var(--bank-surface-hover); }
[data-testid="stDataFrame"] { border: 1px solid var(--bank-border); border-radius: 8px; overflow: hidden; }

/* Empty state and banners */
.banking-empty { border: 1px dashed var(--bank-border-strong); border-radius: 8px; padding: 22px; text-align: center; background: var(--bank-surface); margin: 6px 0 12px; }
.banking-empty-title { font-weight: 600; color: var(--bank-text); }
.banking-empty-sub { color: var(--bank-muted); font-size: 0.86rem; margin-top: 4px; }
.banking-banner { border-radius: 8px; padding: 10px 14px; font-size: 0.86rem; margin: 6px 0 12px; border: 1px solid; }
.banner-info { background: var(--bank-info-bg); border-color: var(--bank-info-border); color: var(--bank-info-fg); }
.banner-warning { background: var(--bank-warning-bg); border-color: var(--bank-warning-border); color: var(--bank-warning-fg); }
.banner-danger { background: var(--bank-danger-bg); border-color: var(--bank-danger-border); color: var(--bank-danger-fg); }
.banking-banner strong { color: inherit; }

/* Stepper (wizard) */
.banking-stepper { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0; margin: 4px 0 18px; border: 1px solid var(--bank-border); border-radius: 8px; overflow: hidden; background: var(--bank-surface); }
.banking-step { padding: 10px 14px; border-right: 1px solid var(--bank-border); }
.banking-step:last-child { border-right: 0; }
.banking-step-num { font-size: 0.72rem; color: var(--bank-muted); }
.banking-step-title { font-weight: 600; font-size: 0.88rem; color: var(--bank-text-secondary); }
.banking-step.is-active { background: var(--bank-primary-soft); }
.banking-step.is-active .banking-step-title, .banking-step.is-active .banking-step-num { color: var(--bank-primary-text); }
.banking-step.is-done .banking-step-num { color: var(--bank-success-fg); }

/* Pipeline distribution */
.banking-pipeline-bar { display: flex; height: 8px; border-radius: 999px; overflow: hidden; background: var(--bank-neutral-bg); margin: 8px 0 12px; }
.banking-pipeline-seg { height: 100%; }
.banking-pipeline-grid { display: grid; gap: 10px; }
.banking-pipeline-stage { border: 1px solid var(--bank-border); border-radius: 8px; padding: 10px 12px; background: var(--bank-surface); }
.banking-pipeline-stage-top { display: flex; align-items: center; gap: 6px; font-size: 0.76rem; color: var(--bank-muted); }
.banking-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.banking-pipeline-count { font-size: 1.25rem; font-weight: 650; color: var(--bank-text); margin-top: 2px; }

/* Factors and recommendation */
.banking-factor { padding: 7px 10px; border-radius: 6px; margin: 4px 0; font-size: 0.85rem; border: 1px solid var(--bank-border); background: var(--bank-surface); color: var(--bank-text); }
.factor-positive::before { content: "+"; color: var(--bank-success-fg); font-weight: 700; margin-right: 8px; }
.factor-negative::before { content: "\\2212"; color: var(--bank-warning-fg); font-weight: 700; margin-right: 8px; }
.factor-blocking { border-color: var(--bank-danger-border); background: var(--bank-danger-bg); color: var(--bank-danger-fg); }
.banking-rec-card { border-radius: 8px; padding: 12px 14px; border: 1px solid; }
.banking-rec-label { font-size: 0.74rem; opacity: 0.85; }
.banking-rec-value { font-size: 1.15rem; font-weight: 700; }
.rec-approve { background: var(--bank-success-bg); border-color: var(--bank-success-border); color: var(--bank-success-fg); }
.rec-reject { background: var(--bank-danger-bg); border-color: var(--bank-danger-border); color: var(--bank-danger-fg); }
.rec-manual { background: var(--bank-warning-bg); border-color: var(--bank-warning-border); color: var(--bank-warning-fg); }
.banking-task-title { font-weight: 600; color: var(--bank-text); }
.banking-task-title span { margin-left: 8px; font-family: ui-monospace, Menlo, monospace; font-size: 0.78rem; color: var(--bank-muted); font-weight: 500; }
.banking-task-reason { color: var(--bank-muted); font-size: 0.84rem; margin-left: 6px; }
[class*="st-key-priority_task_"] { padding: 10px 0; border-top: 1px solid var(--bank-border); }
[class*="st-key-priority_task_"] button { min-height: 34px; padding: 4px 12px; }
.banking-case-context { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 2px 0 10px; }
.banking-case-id { font-family: ui-monospace, Menlo, monospace; font-size: 0.82rem; color: var(--bank-text-secondary); }
.banking-case-name { font-weight: 650; color: var(--bank-text); }
.banking-case-meta { font-size: 0.78rem; color: var(--bank-muted); }

/* Case page */
.bank-case-head { display: flex; flex-wrap: wrap; align-items: flex-end; justify-content: space-between; gap: 12px; }
.bank-case-title { font-size: 1.5rem; font-weight: 680; color: var(--bank-text); margin: 0; line-height: 1.2; }
.bank-case-meta { color: var(--bank-muted); font-size: 0.86rem; margin-top: 5px; display: flex; flex-wrap: wrap; gap: 6px 14px; }
.bank-case-meta b { color: var(--bank-text-secondary); font-weight: 600; }
.bank-chips { display: flex; flex-wrap: wrap; gap: 6px; }
.bank-path { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); margin: 14px 0 6px; border: 1px solid var(--bank-border); border-radius: 8px; overflow: hidden; background: var(--bank-surface); }
.bank-path-step { padding: 9px 12px 9px 14px; font-size: 0.8rem; color: var(--bank-muted); position: relative; border-right: 1px solid var(--bank-border); display: flex; align-items: center; gap: 8px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.bank-path-step:last-child { border-right: 0; }
.bank-path-mark { width: 18px; height: 18px; border-radius: 50%; border: 1.5px solid var(--bank-border-strong); display: inline-flex; align-items: center; justify-content: center; font-size: 0.66rem; font-weight: 700; flex: none; }
.bank-path-step.done { color: var(--bank-text-secondary); }
.bank-path-step.done .bank-path-mark { background: var(--bank-success-fg); border-color: var(--bank-success-fg); color: var(--bank-surface); }
.bank-path-step.current { background: var(--bank-primary-soft); color: var(--bank-primary-text); font-weight: 600; }
.bank-path-step.current .bank-path-mark { border-color: var(--bank-primary); color: var(--bank-primary-text); }
.bank-path-step.blocked { background: var(--bank-danger-bg); color: var(--bank-danger-fg); font-weight: 600; }
.bank-path-step.blocked .bank-path-mark { border-color: var(--bank-danger-fg); }
.bank-label { font-size: 0.74rem; color: var(--bank-muted); margin-bottom: 4px; }
.bank-outcome { display: inline-flex; align-items: center; gap: 8px; font-weight: 700; font-size: 1.05rem; padding: 5px 12px; border-radius: 6px; border: 1px solid; }
.bank-outcome.success { background: var(--bank-success-bg); border-color: var(--bank-success-border); color: var(--bank-success-fg); }
.bank-outcome.danger { background: var(--bank-danger-bg); border-color: var(--bank-danger-border); color: var(--bank-danger-fg); }
.bank-outcome.warning { background: var(--bank-warning-bg); border-color: var(--bank-warning-border); color: var(--bank-warning-fg); }
.bank-outcome.neutral { background: var(--bank-neutral-bg); border-color: var(--bank-neutral-border); color: var(--bank-neutral-fg); }
.bank-outcome.info { background: var(--bank-info-bg); border-color: var(--bank-info-border); color: var(--bank-info-fg); }
.bank-sub { font-size: 0.8rem; color: var(--bank-muted); margin-top: 6px; }
.bank-reasons { list-style: none; margin: 0; padding: 0; }
.bank-reasons li { display: grid; grid-template-columns: 112px minmax(0, 1fr); gap: 10px; padding: 7px 0; border-bottom: 1px solid var(--bank-border); font-size: 0.88rem; color: var(--bank-text); }
.bank-reasons li:last-child { border-bottom: 0; }
.bank-reasons code { font-family: ui-monospace, Menlo, monospace; font-size: 0.74rem; color: var(--bank-muted); background: transparent; padding: 0; }
.bank-flagline { font-size: 0.84rem; margin-top: 8px; display: flex; gap: 8px; align-items: center; }
.bank-flagline.ok { color: var(--bank-success-fg); }
.bank-flagline.warn { color: var(--bank-warning-fg); }
.bank-flagline.bad { color: var(--bank-danger-fg); }
.bank-progress { display: flex; flex-direction: column; gap: 6px; font-size: 0.9rem; }
.bank-progress-step { display: flex; gap: 10px; align-items: center; }
.bank-progress-step span:first-child { width: 1.1em; text-align: center; }
.bank-progress-step.done { color: var(--bank-success-fg); }
.bank-progress-step.failed { color: var(--bank-danger-fg); }
.bank-progress-step.running { font-weight: 600; }
.bank-progress-step.todo { opacity: 0.55; }
.bank-compare { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
.bank-compare th { text-align: left; font-weight: 600; color: var(--bank-muted); padding: 4px 6px; }
.bank-compare td { padding: 5px 6px; border-top: 1px solid var(--bank-border); }
.bank-compare td:first-child { color: var(--bank-muted); }
.bank-compare tr.bank-mismatch td:last-child { color: var(--bank-danger-fg); font-weight: 620; }
.bank-tile { min-height: 92px; }
.bank-tile-head { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; margin-top: 2px; }
.bank-tile-num { font-weight: 700; font-size: 1.05rem; color: var(--bank-text); }
.bank-tile .bank-sub { margin-top: 6px; line-height: 1.35; }
.bank-reason-lines { margin: 2px 0 4px; }
.bank-reason-lines details { border-bottom: 1px solid var(--bank-border); padding: 5px 0; font-size: 0.88rem; color: var(--bank-text); }
.bank-reason-lines details:last-child { border-bottom: 0; }
.bank-reason-lines summary { cursor: pointer; display: flex; gap: 10px; align-items: baseline; list-style: none; }
.bank-reason-lines summary::-webkit-details-marker { display: none; }
.bank-reason-lines summary::before { content: "\\25B8"; color: var(--bank-muted); font-size: 0.75rem; }
.bank-reason-lines details[open] summary::before { content: "\\25BE"; }
.bank-reason-lines code { font-family: ui-monospace, Menlo, monospace; font-size: 0.74rem; color: var(--bank-muted); background: transparent; padding: 0; white-space: nowrap; }
.bank-reason-lines details .bank-sub { margin: 4px 0 2px 18px; }
.bank-ai-summary { font-size: 0.98rem; line-height: 1.55; margin: 4px 0 6px; }
.bank-notice { font-size: 0.78rem; color: var(--bank-muted); margin-top: 6px; }
.bank-meter { margin-top: 8px; }
.bank-meter-track { position: relative; height: 8px; border-radius: 999px; background: linear-gradient(90deg, var(--bank-success-border) 0 33%, var(--bank-warning-border) 33% 66%, var(--bank-danger-border) 66% 100%); }
.bank-meter-pin { position: absolute; top: -4px; width: 4px; height: 16px; border-radius: 2px; background: var(--bank-text); transform: translateX(-2px); }
.bank-meter-scale { display: flex; justify-content: space-between; font-size: 0.7rem; color: var(--bank-muted); margin-top: 4px; }
.bank-checks { list-style: none; margin: 0; padding: 0; }
.bank-checks li { display: flex; align-items: flex-start; gap: 9px; padding: 6px 0; font-size: 0.86rem; color: var(--bank-text); border-bottom: 1px dashed var(--bank-border); }
.bank-checks li:last-child { border-bottom: 0; }
.bank-check-icon { width: 18px; height: 18px; border-radius: 50%; flex: none; display: inline-flex; align-items: center; justify-content: center; font-size: 0.7rem; font-weight: 800; margin-top: 1px; }
.bank-check-icon.pass { background: var(--bank-success-bg); color: var(--bank-success-fg); border: 1px solid var(--bank-success-border); }
.bank-check-icon.fail { background: var(--bank-danger-bg); color: var(--bank-danger-fg); border: 1px solid var(--bank-danger-border); }
.bank-check-icon.warn { background: var(--bank-warning-bg); color: var(--bank-warning-fg); border: 1px solid var(--bank-warning-border); }
.bank-check-icon.na { background: var(--bank-neutral-bg); color: var(--bank-neutral-fg); border: 1px solid var(--bank-neutral-border); }
.bank-facts { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px 16px; }
.bank-fact-val { font-weight: 620; color: var(--bank-text); font-size: 0.95rem; }
.bank-card-title { display: flex; justify-content: space-between; align-items: center; gap: 8px; font-weight: 650; color: var(--bank-text); margin-bottom: 10px; font-size: 0.92rem; }
.bank-task { display: flex; align-items: center; gap: 12px; padding: 4px 0; }
.bank-task-main { min-width: 0; }
.bank-task-name { font-weight: 600; color: var(--bank-text); }
.bank-task-why { color: var(--bank-muted); font-size: 0.82rem; margin-top: 2px; }

/* Narrow screens */
@media (max-width: 960px) {
  .bank-path { grid-auto-flow: row; }
  .bank-path-step { border-right: 0; border-bottom: 1px solid var(--bank-border); }
  .banking-kpi-grid, .banking-pipeline-grid, .banking-kv-grid { grid-template-columns: repeat(2, minmax(0, 1fr)) !important; }
  .banking-stepper { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 640px) {
  .banking-kpi-grid, .banking-pipeline-grid, .banking-kv-grid, .bank-facts { grid-template-columns: minmax(0, 1fr) !important; }
  .bank-reasons li { grid-template-columns: minmax(0, 1fr); gap: 2px; }
  .bank-case-title, .bank-page-title { font-size: 1.25rem; }
}

/* Sign-in */
.st-key-sign_in { max-width: 420px; margin: 8vh auto 0; background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: 10px; padding: 28px 28px 18px; }
"""


def apply_fintech_styles(theme: Optional[str] = None) -> None:
    """Inject the design tokens and stylesheet for the active theme."""
    t = get_theme_tokens(theme)
    css = _STYLESHEET.replace("COLOR_SCHEME", t["color_scheme"])
    st.markdown(
        f"<style>:root {{ {_variables(t)} }}\n{css}</style>",
        unsafe_allow_html=True,
    )


__all__ = [
    "THEME_PALETTES",
    "apply_fintech_styles",
    "get_theme_tokens",
    "get_ui_theme",
]
