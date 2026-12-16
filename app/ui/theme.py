"""Design tokens and stylesheet for the underwriting workbench (Soft bento).

One place for colour, type and spacing. Components reference the CSS
variables defined here (``--bank-*``) and never hard-code colours, so the
light and dark themes stay in step.

The look follows the "Loan Officer Dashboard" mockups (Ocean): a navy
sidebar, cool grey ground, white tiles of mixed sizes, ocean blue for
primary actions and selection, amber for counts that need the user, and
green, amber and coral washes for status. Dark mode is a soft graphite.
Type is Geist with Geist Mono for identifiers (set in config.toml).
"""

from __future__ import annotations

from typing import Any, Dict, Optional

import streamlit as st

from app.ui.state import STATE_UI_THEME

# Semantic colours keep one meaning in both palettes: green = approve /
# verified, coral = reject / blocking, amber = manual review / warning,
# blue = in progress / info, grey = pending. Ocean blue is used only for
# navigation, primary actions and selection, never for a decision outcome.
# The amber "badge" colour marks counts that need the user (sidebar badge).
THEME_PALETTES: Dict[str, Dict[str, str]] = {
    "light": {
        "bg": "#F3F5F8",
        "surface": "#FFFFFF",
        "surface_alt": "#F8F9FB",
        "surface_hover": "#EDF0F5",
        "border": "#DDE2EA",
        "border_strong": "#CBD2DD",
        "text": "#111827",
        "text_secondary": "#374151",
        "muted": "#5F6B7C",
        "primary": "#2453C9",
        "primary_hover": "#3464DB",
        "primary_soft": "#E6EDFB",
        "primary_text": "#1E47B0",
        "on_primary": "#FFFFFF",
        "accent": "#E6EDFB",
        "accent_text": "#1E47B0",
        "badge": "#F2B544",
        "on_badge": "#1A1406",
        "peach": "#F8ECD6",
        "hero_bg": "#0F1B33",
        "hero_text": "#EAF0FB",
        "hero_muted": "#9FB0CC",
        "hero_chip": "#1A2A4A",
        # Case hero tinted by the AI recommendation: a soft shade of the
        # verdict card's own hue, dark text on top.
        "hero_tone_success": "#E3F1EA",
        "hero_tone_warning": "#F8ECD6",
        "hero_tone_danger": "#FBE7E2",
        "hero_tone_neutral": "#EBEEF3",
        "hero_tone_text": "#111827",
        "hero_tone_muted": "#374151",
        "hero_tone_chip": "rgba(255,255,255,0.75)",
        "teal": "#1E6B5F",
        "teal_soft": "#E4F2EF",
        "amber": "#9A6213",
        "coral": "#B33F2C",
        "purple": "#5B4FC4",
        "success_bg": "#E3F1EA",
        "success_border": "#BFE0D1",
        "success_fg": "#1F6A4E",
        "warning_bg": "#F8ECD6",
        "warning_border": "#EDD3A4",
        "warning_fg": "#8A5A12",
        "danger_bg": "#FBE7E2",
        "danger_border": "#F2C5BA",
        "danger_fg": "#A33A27",
        "info_bg": "#E6EDFB",
        "info_border": "#C6D5F5",
        "info_fg": "#1E47B0",
        "purple_bg": "#EEEBFA",
        "purple_border": "#D7D1F4",
        "purple_fg": "#5B4FC4",
        "teal_bg": "#E4F2EF",
        "teal_border": "#BCDDD6",
        "teal_fg": "#1E6B5F",
        "neutral_bg": "#EBEEF3",
        "neutral_border": "#DDE2EA",
        "neutral_fg": "#374151",
        "shadow": "0 1px 2px rgba(17, 17, 17, 0.04)",
        "sidebar_bg": "#0F1B33",
        "sidebar_surface": "#16253F",
        "sidebar_hover": "#1C2E4E",
        "sidebar_line": "rgba(160, 190, 255, 0.12)",
        "sidebar_text": "#EAF0FB",
        "sidebar_muted": "#9FB0CC",
        "sidebar_active": "#2453C9",
        "toggle_on": "#2453C9",
        "toggle_off": "#D4DCEA",
        "input_bg": "#FFFFFF",
        "grid_filter": "none",
        "color_scheme": "light",
    },
    # Dark is a soft graphite, not near-black: surfaces step up in grey and
    # the accent turns to a light ocean blue with dark text on it.
    "dark": {
        "bg": "#3A3D43",
        "surface": "#464A51",
        "surface_alt": "#4B4F57",
        "surface_hover": "#545861",
        "border": "#595E67",
        "border_strong": "#6A6F79",
        "text": "#FFFFFF",
        "text_secondary": "#E6E7EA",
        "muted": "#C6C8CE",
        "primary": "#A3BFFF",
        "primary_hover": "#BCD1FF",
        "primary_soft": "rgba(163, 191, 255, 0.20)",
        "primary_text": "#B7CDFF",
        "on_primary": "#14181F",
        "accent": "rgba(163, 191, 255, 0.20)",
        "accent_text": "#B7CDFF",
        "badge": "#F2B544",
        "on_badge": "#1A1406",
        "peach": "#E7B865",
        "hero_bg": "#2E3238",
        "hero_text": "#FFFFFF",
        "hero_muted": "#C9CBD1",
        "hero_chip": "#4A5060",
        "hero_tone_success": "#3E5A4E",
        "hero_tone_warning": "#5C5138",
        "hero_tone_danger": "#61443F",
        "hero_tone_neutral": "#4B4F57",
        "hero_tone_text": "#FFFFFF",
        "hero_tone_muted": "#E6E7EA",
        "hero_tone_chip": "rgba(255,255,255,0.14)",
        "teal": "#7FD6C4",
        "teal_soft": "#3B5450",
        "amber": "#F8D894",
        "coral": "#FFBCAE",
        "purple": "#CDBDFF",
        "success_bg": "rgba(120, 220, 170, 0.18)",
        "success_border": "rgba(120, 220, 170, 0.45)",
        "success_fg": "#9AEBC6",
        "warning_bg": "rgba(245, 200, 110, 0.18)",
        "warning_border": "rgba(245, 200, 110, 0.45)",
        "warning_fg": "#F8D894",
        "danger_bg": "rgba(255, 150, 130, 0.18)",
        "danger_border": "rgba(255, 150, 130, 0.45)",
        "danger_fg": "#FFBCAE",
        "info_bg": "rgba(163, 191, 255, 0.18)",
        "info_border": "rgba(163, 191, 255, 0.45)",
        "info_fg": "#C2D5FF",
        "purple_bg": "rgba(205, 189, 255, 0.18)",
        "purple_border": "rgba(205, 189, 255, 0.45)",
        "purple_fg": "#D9CCFF",
        "teal_bg": "rgba(127, 214, 196, 0.16)",
        "teal_border": "rgba(127, 214, 196, 0.42)",
        "teal_fg": "#9BE3D3",
        "neutral_bg": "#50545C",
        "neutral_border": "#626770",
        "neutral_fg": "#E6E7EA",
        "shadow": "inset 0 0 0 1px rgba(255, 255, 255, 0.07)",
        "sidebar_bg": "#2D3035",
        "sidebar_surface": "#393C42",
        "sidebar_hover": "#43474E",
        "sidebar_line": "rgba(255, 255, 255, 0.10)",
        "sidebar_text": "#FFFFFF",
        "sidebar_muted": "#C6C8CE",
        "sidebar_active": "#3B66D6",
        "toggle_on": "#5F86E8",
        "toggle_off": "#6A6F79",
        "input_bg": "#3F4248",
        # st.dataframe draws on a canvas with the static (light) config theme,
        # which CSS colours cannot reach; invert it in the dark theme.
        "grid_filter": "invert(0.86) hue-rotate(180deg)",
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
        "on_primary": "on-primary",
        "accent": "accent",
        "accent_text": "accent-text",
        "badge": "badge",
        "on_badge": "on-badge",
        "peach": "peach",
        "hero_bg": "hero-bg",
        "hero_text": "hero-text",
        "hero_muted": "hero-muted",
        "hero_chip": "hero-chip",
        "hero_tone_success": "hero-tone-success",
        "hero_tone_warning": "hero-tone-warning",
        "hero_tone_danger": "hero-tone-danger",
        "hero_tone_neutral": "hero-tone-neutral",
        "hero_tone_text": "hero-tone-text",
        "hero_tone_muted": "hero-tone-muted",
        "hero_tone_chip": "hero-tone-chip",
        "input_bg": "input-bg",
        "sidebar_bg": "sidebar-bg",
        "sidebar_surface": "sidebar-surface",
        "sidebar_hover": "sidebar-hover",
        "sidebar_line": "sidebar-line",
        "sidebar_text": "sidebar-text",
        "sidebar_muted": "sidebar-muted",
        "sidebar_active": "sidebar-active",
        "toggle_on": "toggle-on",
        "toggle_off": "toggle-off",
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
h1, h2, h3, h4 { color: var(--bank-text) !important; letter-spacing: -0.025em; font-weight: 650 !important; }
p, li, label, span, div { font-variant-numeric: tabular-nums; }
a { color: var(--bank-primary-text); }
[data-testid="stCaptionContainer"], .stCaption, small { color: var(--bank-muted) !important; }
hr { border-color: var(--bank-border) !important; }

/* Sidebar: white rail with a quiet list navigation */
[data-testid="stSidebar"] {
  background: var(--bank-surface) !important;
  border-right: 1px solid var(--bank-border);
}
/* Fixed width only while open. A min-width on the collapsed sidebar kept
   its 248px in the layout, so collapsing left an empty column. */
[data-testid="stSidebar"][aria-expanded="true"] { min-width: 248px !important; max-width: 248px !important; }
[data-testid="stSidebar"][aria-expanded="false"] { min-width: 0 !important; max-width: 0 !important; width: 0 !important; overflow: hidden; }
[data-testid="stSidebar"] [data-testid="stSidebarContent"] { padding-top: 0.25rem; }
[data-testid="stSidebar"] * { color: var(--bank-text-secondary); }
[data-testid="stSidebar"] [data-testid="stRadio"] > div[role="radiogroup"] { gap: 2px; }
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"] {
  padding: 8px 10px; border-radius: var(--bank-r-md); margin: 0; width: 100%;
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
[data-testid="stPopoverBody"] { background: var(--bank-surface) !important; color: var(--bank-text) !important; }
/* Streamlit >= 1.50 renders radios with react-aria: hide the dot, style the row. */
[data-testid="stSidebar"] [data-testid="stRadio"] > label[data-testid="stWidgetLabel"] { display: none; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] {
  padding: 7px 10px; border-radius: var(--bank-r-md); margin: 0; width: 100%; cursor: pointer;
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
  color: var(--bank-on-primary) !important; font-weight: 700; font-size: 0.78rem; display: flex;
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
  border-radius: var(--bank-r-md) !important; font-weight: 550 !important; min-height: 38px;
  border: 1px solid var(--bank-border-strong) !important; background: var(--bank-surface) !important;
  color: var(--bank-text) !important; box-shadow: var(--bank-shadow);
}
.stButton > button:hover, [data-testid="stPopover"] > div > button:hover {
  border-color: var(--bank-primary) !important; color: var(--bank-primary-text) !important;
  background: var(--bank-surface-hover) !important;
}
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] {
  background: var(--bank-primary) !important; border-color: var(--bank-primary) !important; color: var(--bank-on-primary) !important;
}
.stButton > button[kind="primary"] p, [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] p { color: var(--bank-on-primary) !important; }
.stButton > button[kind="primary"]:hover { background: var(--bank-primary-hover) !important; color: var(--bank-on-primary) !important; }
.stButton > button[kind="tertiary"] {
  border: 0 !important; background: transparent !important; box-shadow: none; color: var(--bank-primary-text) !important;
  min-height: 0; padding: 2px 0 !important;
}
.stButton > button:disabled { opacity: 0.55; }

/* Inputs */
[data-baseweb="input"], [data-baseweb="base-input"], [data-baseweb="select"] > div, [data-baseweb="textarea"] {
  background: var(--bank-input-bg) !important; border-color: var(--bank-border-strong) !important; border-radius: var(--bank-r-md) !important;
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
[data-testid="stSelectbox"] .react-aria-ComboBox [role="group"], [data-testid="stTextInputRootElement"] { border-radius: var(--bank-r-md) !important; }
[data-testid="stSelectbox"] .react-aria-ComboBox svg, [data-testid="stTextInputRootElement"] svg { color: var(--bank-muted) !important; fill: var(--bank-muted) !important; }
[data-testid="stNumberInputStepDown"], [data-testid="stNumberInputStepUp"] { background: var(--bank-surface-alt) !important; color: var(--bank-text) !important; }
[data-testid="stSelectboxVirtualDropdown"], [role="listbox"] { background: var(--bank-surface) !important; color: var(--bank-text) !important; border: 1px solid var(--bank-border) !important; border-radius: var(--bank-r-lg) !important; }
[role="listbox"] [role="option"]:hover, [role="listbox"] [role="option"][aria-selected="true"] { background: var(--bank-surface-hover) !important; }

/* Containers, expanders, tabs */
[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [data-testid="stVerticalBlock"]) { border-radius: var(--bank-r-lg); }
div[data-testid="stVerticalBlockBorderWrapper"][style*="border"] , .st-emotion-cache-bordered {
  background: var(--bank-surface);
}
[data-testid="stExpander"] details {
  border: 1px solid var(--bank-border) !important; border-radius: var(--bank-r-lg) !important; background: var(--bank-surface);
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
[data-testid="stAlert"] { border-radius: var(--bank-r-lg); }
[data-testid="stMetric"] { background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); padding: 14px 16px; }
[data-testid="stMetricLabel"] p { color: var(--bank-muted) !important; font-size: 0.78rem !important; }
[data-testid="stMetricValue"] { color: var(--bank-text) !important; font-size: 1.55rem !important; font-weight: 650; }
[data-testid="stFileUploader"] section { border: 1px dashed var(--bank-border-strong) !important; background: var(--bank-surface-alt) !important; border-radius: var(--bank-r-lg); }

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
.bank-id { font-family: ui-monospace, "SF Mono", Menlo, Consolas, monospace; font-size: 0.8rem; color: var(--bank-text-secondary); background: var(--bank-neutral-bg); border: 1px solid var(--bank-border); border-radius: var(--bank-r-sm); padding: 1px 6px; }

/* Definition grid and KPI tiles */
.banking-kv-grid { display: grid; gap: 0; border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); background: var(--bank-surface); overflow: hidden; margin: 6px 0 12px; }
.banking-kv-item { padding: 12px 14px; border-right: 1px solid var(--bank-border); border-bottom: 1px solid var(--bank-border); margin: 0 -1px -1px 0; }
.banking-kv-label { font-size: 0.74rem; color: var(--bank-muted); margin-bottom: 3px; }
.banking-kv-val { font-weight: 600; color: var(--bank-text); font-size: 0.92rem; overflow-wrap: anywhere; }
.banking-kv-sub { font-size: 0.74rem; color: var(--bank-muted); margin-top: 2px; }
.banking-kpi-grid { display: grid; gap: 12px; margin: 4px 0 16px; }
.banking-kpi-card { background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); padding: 14px 16px; }
.banking-kpi-label { font-size: 0.78rem; color: var(--bank-muted); }
.banking-kpi-value { font-size: 1.6rem; font-weight: 680; color: var(--bank-text); margin-top: 2px; line-height: 1.2; }
.banking-kpi-value.status-value { font-size: 1.1rem; }
.banking-kpi-meta { font-size: 0.76rem; color: var(--bank-muted); margin-top: 4px; }

/* Tables */
.banking-table-wrap { border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); overflow-x: auto; background: var(--bank-surface); margin: 6px 0 12px; }
.banking-table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
.banking-table thead th { text-align: left; font-weight: 600; font-size: 0.75rem; color: var(--bank-muted); background: var(--bank-surface-alt); padding: 9px 12px; border-bottom: 1px solid var(--bank-border); white-space: nowrap; }
.banking-table tbody td { padding: 10px 12px; border-bottom: 1px solid var(--bank-border); color: var(--bank-text); vertical-align: top; }
.banking-table tbody tr:last-child td { border-bottom: 0; }
.banking-table tbody tr:hover td { background: var(--bank-surface-hover); }
[data-testid="stDataFrame"] { border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); overflow: hidden; }

/* Empty state and banners */
.banking-empty { border: 1px dashed var(--bank-border-strong); border-radius: var(--bank-r-lg); padding: 22px; text-align: center; background: var(--bank-surface); margin: 6px 0 12px; }
.banking-empty-title { font-weight: 600; color: var(--bank-text); }
.banking-empty-sub { color: var(--bank-muted); font-size: 0.86rem; margin-top: 4px; }
.banking-banner { border-radius: var(--bank-r-lg); padding: 10px 14px; font-size: 0.86rem; margin: 6px 0 12px; border: 1px solid; }
.banner-info { background: var(--bank-info-bg); border-color: var(--bank-info-border); color: var(--bank-info-fg); }
.banner-warning { background: var(--bank-warning-bg); border-color: var(--bank-warning-border); color: var(--bank-warning-fg); }
.banner-danger { background: var(--bank-danger-bg); border-color: var(--bank-danger-border); color: var(--bank-danger-fg); }
.banking-banner strong { color: inherit; }

/* Stepper (wizard) */
.banking-stepper { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 0; margin: 4px 0 18px; border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); overflow: hidden; background: var(--bank-surface); }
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
.banking-pipeline-stage { border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); padding: 10px 12px; background: var(--bank-surface); }
.banking-pipeline-stage-top { display: flex; align-items: center; gap: 6px; font-size: 0.76rem; color: var(--bank-muted); }
.banking-dot { width: 8px; height: 8px; border-radius: 50%; display: inline-block; }
.banking-pipeline-count { font-size: 1.25rem; font-weight: 650; color: var(--bank-text); margin-top: 2px; }

/* Factors and recommendation */
.banking-factor { padding: 7px 10px; border-radius: var(--bank-r-md); margin: 4px 0; font-size: 0.85rem; border: 1px solid var(--bank-border); background: var(--bank-surface); color: var(--bank-text); }
.banking-factor { display: flex; gap: 10px; align-items: baseline; border-color: transparent; background: var(--bank-surface-alt); border-radius: var(--bank-r-md); padding: 9px 12px; }
.factor-positive::before, .factor-negative::before { content: ""; flex: none; width: 8px; height: 8px; border-radius: 50%; transform: translateY(-1px); }
.factor-positive::before { background: var(--bank-success-fg); }
.factor-negative::before { background: var(--bank-warning-fg); }
.factor-blocking { border-color: var(--bank-danger-border); background: var(--bank-danger-bg); color: var(--bank-danger-fg); }
.banking-rec-card { border-radius: var(--bank-r-lg); padding: 12px 14px; border: 1px solid; }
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
.bank-path { display: grid; grid-auto-flow: column; grid-auto-columns: minmax(0, 1fr); margin: 14px 0 6px; border: 1px solid var(--bank-border); border-radius: var(--bank-r-lg); overflow: hidden; background: var(--bank-surface); }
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
.bank-outcome { display: inline-flex; align-items: center; gap: 8px; font-weight: 700; font-size: 1.05rem; padding: 5px 12px; border-radius: var(--bank-r-md); border: 1px solid; }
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
.bank-check-icon { width: 18px; height: 18px; border-radius: 50%; flex: none; display: inline-flex; align-items: center; justify-content: center; font-size: 0.7rem; font-weight: 700; margin-top: 1px; }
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

/* ---------------------------------------------------------------
   Soft bento layer: rounded borderless tiles on the warm ground,
   pill navigation and segmented tabs. Later rules win over the
   component defaults above.
   --------------------------------------------------------------- */
:root { --bank-r-sm: 8px; --bank-r-md: 12px; --bank-r-lg: 18px; --bank-r-xl: 22px; }
[data-testid="stMainBlockContainer"], .block-container { max-width: 1360px; padding-top: 1.4rem !important; }
.bank-case-title, .bank-page-title, .banking-title { font-weight: 700 !important; letter-spacing: -0.025em; }

/* Bordered containers become tiles: white, no outline, large radius.
   tile() in this module adds the .bento-mark element they key on. */
[data-testid="stElementContainer"]:has(> div .bento-mark), [data-testid="stElementContainer"]:has(.bento-mark) { display: none !important; }
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .bento-mark) {
  background: var(--bank-surface) !important; border-color: transparent !important;
  border-radius: var(--bank-r-xl) !important; padding: 18px 20px !important;
}
.banking-kpi-card, .banking-kv-grid, .banking-table-wrap, .banking-pipeline-stage, .banking-stepper,
[data-testid="stMetric"], [data-testid="stExpander"] details, .bank-path, .banking-empty, [data-testid="stDataFrame"] {
  border-color: transparent !important; border-radius: var(--bank-r-xl) !important; box-shadow: none;
}
.banking-kpi-card { padding: 18px 20px; }
.banking-kpi-value { font-size: 2rem; font-weight: 700; letter-spacing: -0.03em; }
[data-testid="stMetric"] { padding: 18px 20px; }
[data-testid="stMetricValue"] { font-size: 2rem !important; font-weight: 700 !important; letter-spacing: -0.03em; }
[data-testid="stExpander"] details { overflow: hidden; }
[data-testid="stExpander"] summary { padding: 0.85rem 1.1rem !important; }
[data-testid="stAlert"] { border-radius: var(--bank-r-lg) !important; border: 0 !important; }
.banking-banner { border-radius: var(--bank-r-lg); border-color: transparent; padding: 12px 16px; }

/* Sidebar: same ground as the page, pill navigation, black pill when selected. */
[data-testid="stSidebar"] { background: var(--bank-bg) !important; border-right: 0 !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"],
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"] { border-radius: 999px !important; padding: 9px 14px !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover { background: var(--bank-surface) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"],
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) { background: var(--bank-primary) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p,
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] span,
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) p { color: var(--bank-on-primary) !important; }
.bank-brand-mark { background: transparent; border-radius: 8px; overflow: hidden; }
.bank-brand-mark svg { width: 100%; height: 100%; display: block; }
.bank-brand-name { font-weight: 700; letter-spacing: -0.02em; }
.bank-avatar { background: var(--bank-accent); border-color: transparent; color: var(--bank-accent-text) !important; font-weight: 700; }
.bank-account { border-top: 0; background: var(--bank-surface); border-radius: var(--bank-r-lg); padding: 12px 14px; }
/* Sidebar layout: compact header, full-width nav pills, one left edge for
   every row (14px, the pill text inset), account block set apart. */
[data-testid="stSidebarHeader"] { height: 2.5rem !important; min-height: 0 !important; padding-top: 0.5rem !important; padding-bottom: 0 !important; }
[data-testid="stSidebarUserContent"] { padding-top: 0 !important; }
[data-testid="stSidebar"] .bank-brand { padding: 0 0 18px 14px; }
[data-testid="stSidebar"] [data-testid="stRadio"], [data-testid="stSidebar"] [data-testid="stRadio"] > div[role="radiogroup"] { width: 100%; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] { width: 100% !important; box-sizing: border-box; margin: 1px 0 !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] p { font-weight: 550; }
[data-testid="stSidebar"] .bank-account { margin-top: 22px; }
[data-testid="stSidebar"] .bank-account-name { line-height: 1.2; }
[data-testid="stSidebar"] [data-testid="stElementContainer"]:has([data-testid="stRadio"]),
[data-testid="stSidebar"] [data-testid="stRadio"] [role="radiogroup"] > div { width: 100% !important; }
[data-testid="stSidebar"] .stButton { padding-left: 14px; }
[data-testid="stSidebar"] [data-testid="stBaseButton-tertiary"] { min-height: 0; }
[data-testid="stSidebar"] [data-testid="stCheckbox"] { padding-left: 14px; }
[data-testid="stSidebar"] .bank-brand { gap: 10px; min-width: 0; }
[data-testid="stSidebar"] .bank-brand > div { min-width: 0; }
[data-testid="stSidebar"] .bank-brand-name, [data-testid="stSidebar"] .bank-brand-sub,
[data-testid="stSidebar"] .bank-account-name, [data-testid="stSidebar"] .bank-account-role {
  white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
[data-testid="stSidebar"] .bank-brand-name { font-size: 0.9rem; font-weight: 650; letter-spacing: -0.01em; }
[data-testid="stSidebar"] .bank-brand-sub { font-size: 0.7rem; line-height: 1.3; white-space: normal; }
[data-testid="stSidebar"] .bank-brand-mark, [data-testid="stSidebar"] .bank-avatar { flex: none; width: 32px; height: 32px; }
[data-testid="stSidebar"] .bank-account > div { min-width: 0; }

/* Sidebar: midnight indigo, as on the landing page, in both themes. */
[data-testid="stSidebar"] { background: var(--bank-sidebar-bg) !important; border-right: 1px solid var(--bank-sidebar-line) !important; }
[data-testid="stSidebar"] * { color: var(--bank-sidebar-muted); }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] p,
[data-testid="stSidebar"] label[data-testid="stRadioOption"] span { color: var(--bank-sidebar-muted) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover { background: var(--bank-sidebar-hover) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"]:hover p { color: var(--bank-sidebar-text) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"],
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) { background: var(--bank-sidebar-active) !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] p,
[data-testid="stSidebar"] label[data-testid="stRadioOption"][data-selected="true"] span,
[data-testid="stSidebar"] [data-testid="stRadio"] label[data-baseweb="radio"]:has(input:checked) p { color: var(--bank-sidebar-text) !important; }
[data-testid="stSidebar"] .bank-brand-name, [data-testid="stSidebar"] .bank-account-name { color: var(--bank-sidebar-text) !important; }
[data-testid="stSidebar"] .bank-brand-sub, [data-testid="stSidebar"] .bank-account-role { color: var(--bank-sidebar-muted) !important; }
[data-testid="stSidebar"] .bank-brand-mark { background: transparent; padding: 0; border-radius: 8px; overflow: hidden; }
[data-testid="stSidebar"] .bank-brand-mark svg { width: 100%; height: 100%; display: block; }
[data-testid="stSidebar"] .bank-account { background: var(--bank-sidebar-surface); border: 1px solid var(--bank-sidebar-line); }
[data-testid="stSidebar"] .bank-avatar { background: var(--bank-sidebar-active); color: var(--bank-sidebar-text) !important; }
[data-testid="stSidebar"] .stButton button p, [data-testid="stSidebar"] .stButton button span,
[data-testid="stSidebar"] [data-testid="stCheckbox"] p, [data-testid="stSidebar"] [data-testid="stWidgetLabel"] p { color: var(--bank-sidebar-muted) !important; }
[data-testid="stSidebar"] .stButton button:hover p, [data-testid="stSidebar"] .stButton button:hover span { color: var(--bank-sidebar-text) !important; }
[data-testid="stSidebarCollapseButton"] button, [data-testid="stSidebarCollapseButton"] span { color: var(--bank-sidebar-muted) !important; }

/* Buttons: 12px radius, indigo primary (soft indigo in dark). */
.stButton > button, .stDownloadButton > button, [data-testid="stFormSubmitButton"] > button,
[data-testid="stPopover"] > div > button {
  border-radius: var(--bank-r-md) !important; min-height: 42px; font-weight: 650 !important;
  border-color: var(--bank-border) !important; box-shadow: none;
}
.stButton > button:hover, [data-testid="stPopover"] > div > button:hover {
  border-color: var(--bank-text) !important; color: var(--bank-text) !important;
}
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] {
  color: var(--bank-on-primary) !important;
}
.stButton > button[kind="primary"] p, .stButton > button[kind="primary"] span { color: var(--bank-on-primary) !important; }
.stButton > button[kind="primary"]:hover { background: var(--bank-primary-hover) !important; border-color: var(--bank-primary-hover) !important; }
.stButton > button[kind="tertiary"]:hover { text-decoration: underline; }

/* Inputs: 12px radius. */
[data-baseweb="input"], [data-baseweb="base-input"], [data-baseweb="select"] > div, [data-baseweb="textarea"],
[data-testid="stTextInputRootElement"], [data-testid="stNumberInputContainer"],
[data-testid="stSelectbox"] .react-aria-ComboBox [role="group"], [data-testid="stMultiSelect"] .react-aria-ComboBox > div,
[data-testid="stTextArea"] textarea { border-radius: var(--bank-r-md) !important; }
[data-testid="stFileUploader"] section, [data-testid="stFileUploaderDropzone"] { border-radius: var(--bank-r-lg) !important; }

/* Tabs: a segmented pill control. */
[data-testid="stTabs"] [role="tablist"] {
  gap: 4px; border-bottom: 0; background: var(--bank-surface); border-radius: 999px; padding: 4px;
  width: fit-content; max-width: 100%; overflow-x: auto;
}
[data-testid="stTabs"] [role="tab"] { padding: 7px 16px !important; border-radius: 999px; height: auto; }
[data-testid="stTabs"] [role="tab"]:hover { background: var(--bank-surface-hover) !important; }
[data-testid="stTabs"] [role="tab"][aria-selected="true"] { background: var(--bank-primary) !important; }
[data-testid="stTabs"] [role="tab"][aria-selected="true"] p { color: var(--bank-on-primary) !important; }
[data-testid="stTabs"] [data-baseweb="tab-highlight"] { display: none; }

/* Chips: softer pills without outlines. */
.banking-pill, .bank-chip { border-color: transparent; padding: 3px 10px; }
.bank-outcome { border-color: transparent; border-radius: var(--bank-r-md); padding: 6px 14px; font-weight: 700; }
.bank-id { border: 0; border-radius: var(--bank-r-sm); }

/* Case progress: a row of pills. */
.bank-path { background: transparent; gap: 6px; overflow: visible; }
.bank-path-step { background: var(--bank-surface); border-right: 0 !important; border-radius: 999px; padding: 8px 14px; }
.bank-path-step.current { background: var(--bank-primary); color: var(--bank-on-primary); }
.bank-path-step.current .bank-path-mark { border-color: var(--bank-on-primary); color: var(--bank-on-primary); }
.bank-path-step.done .bank-path-mark { background: var(--bank-accent); border-color: var(--bank-accent); color: var(--bank-accent-text); }
.bank-path-step.blocked { background: var(--bank-danger-bg); }

/* Case bento */
.bento-hero { background: var(--bank-hero-bg); color: var(--bank-hero-text); border-radius: var(--bank-r-xl); padding: 22px; display: flex; flex-direction: column; gap: 14px; min-height: 300px; box-sizing: border-box; }
.bento-hero * { color: inherit; }
.bento-hero[class*="tone-"] { --bank-hero-text: var(--bank-hero-tone-text); --bank-hero-muted: var(--bank-hero-tone-muted); --bank-hero-chip: var(--bank-hero-tone-chip); }
.bento-hero.tone-success { --bank-hero-bg: var(--bank-hero-tone-success); }
.bento-hero.tone-warning { --bank-hero-bg: var(--bank-hero-tone-warning); }
.bento-hero.tone-danger { --bank-hero-bg: var(--bank-hero-tone-danger); }
.bento-hero.tone-info, .bento-hero.tone-neutral { --bank-hero-bg: var(--bank-hero-tone-neutral); }
.bento-hero[class*="tone-"] .bento-avatar { background: var(--bank-surface); color: var(--bank-text) !important; }
.bento-hero-top { display: flex; align-items: center; gap: 12px; }
.bento-avatar { width: 50px; height: 50px; border-radius: 16px; background: var(--bank-peach); color: #111827 !important; display: flex; align-items: center; justify-content: center; font-weight: 700; font-size: 1.05rem; flex: none; }
.bento-name { font-size: 1.5rem; font-weight: 700; letter-spacing: -0.025em; line-height: 1.15; }
.bento-name-sub { font-size: 0.82rem; color: var(--bank-hero-muted) !important; }
.bento-pills { display: flex; flex-wrap: wrap; gap: 6px; }
.bento-pills span { background: var(--bank-hero-chip); border-radius: 999px; padding: 5px 11px; font-size: 0.8rem; }
.bento-rec { border-radius: 16px; padding: 14px 16px; display: flex; align-items: center; gap: 12px; margin-top: auto; }
.bento-rec, .bento-rec * { color: #111827 !important; }
.bento-rec.warning { background: #E8B860; }
.bento-rec.danger { background: #E89C8B; }
.bento-rec.success { background: #9FD8BC; }
.bento-hero.tone-success .bento-rec.success { background: #84CBA8; }
.bento-rec.info, .bento-rec.neutral { background: #CFDCF7; }
.bento-rec-label { font-size: 0.74rem; font-weight: 650; opacity: 0.8; }
.bento-rec-value { font-size: 1.25rem; font-weight: 700; letter-spacing: -0.02em; }
.bento-rec-side { margin-left: auto; font-size: 0.8rem; font-weight: 650; text-align: right; max-width: 45%; }
.bento-tile { background: var(--bank-surface); border-radius: var(--bank-r-xl); padding: 18px 20px; box-sizing: border-box; height: 100%; }
.bento-tile.accent { background: var(--bank-accent); }
.bento-tile.accent, .bento-tile.accent * { color: var(--bank-accent-text) !important; }
.bento-tile.peach { background: var(--bank-warning-bg); }
.bento-tile.rose { background: var(--bank-danger-bg); }
.bento-tile.green { background: var(--bank-success-bg); }
.bento-tile.green, .bento-tile.green .bento-big { color: var(--bank-text); }
.bento-tile-label { font-size: 0.82rem; font-weight: 650; color: var(--bank-text-secondary); display: flex; justify-content: space-between; gap: 8px; }
.bento-big { font-size: 2.3rem; font-weight: 700; letter-spacing: -0.035em; line-height: 1.1; margin-top: 6px; color: var(--bank-text); }
.bento-big small { font-size: 1rem; font-weight: 650; color: var(--bank-muted); letter-spacing: 0; }
.bento-sub { font-size: 0.8rem; color: var(--bank-text-secondary); margin-top: 4px; line-height: 1.35; }
.bento-bar { height: 12px; border-radius: 999px; background: var(--bank-neutral-bg); overflow: hidden; margin-top: 10px; position: relative; }
.bento-bar > span { display: block; height: 100%; border-radius: 999px; background: repeating-linear-gradient(135deg, #E0A94A 0 5px, #F3DDB1 5px 10px); }
.bento-bar > span.ok { background: repeating-linear-gradient(135deg, #4FA683 0 5px, #BFE0D1 5px 10px); }
.bento-bar > span.bad { background: repeating-linear-gradient(135deg, #D9634D 0 5px, #F2C5BA 5px 10px); }
.bento-bar > i { position: absolute; top: 0; bottom: 0; width: 2px; background: var(--bank-text); }
.bento-gauge { display: flex; flex-direction: column; align-items: center; text-align: center; }
.bento-gauge svg { width: 100%; max-width: 230px; height: auto; }
.bento-gauge .bento-big { margin-top: -10px; }
.bento-cmp { display: flex; flex-direction: column; gap: 14px; }
.bento-cmp-row { display: grid; grid-template-columns: 150px minmax(0, 1fr) 96px; gap: 14px; align-items: center; }
.bento-cmp-name { font-size: 0.88rem; font-weight: 650; color: var(--bank-text); }
.bento-cmp-name span { display: block; font-size: 0.74rem; font-weight: 500; color: var(--bank-muted); }
.bento-cmp-bars { display: flex; flex-direction: column; gap: 5px; }
.bento-cmp-bars span { height: 10px; border-radius: 999px; display: block; min-width: 4px; }
.bento-cmp-bars .form { background: var(--bank-border-strong); }
.bento-cmp-bars .doc { background: var(--bank-primary); }
.bento-cmp-delta { font-size: 0.84rem; font-weight: 700; text-align: right; color: var(--bank-danger-fg); }
.bento-legend { display: flex; flex-wrap: wrap; gap: 14px; font-size: 0.76rem; color: var(--bank-muted); }
.bento-legend i { display: inline-block; width: 10px; height: 10px; border-radius: 3px; margin-right: 6px; vertical-align: -1px; }
.bento-doc-chips { display: flex; flex-wrap: wrap; gap: 8px; }
.bento-doc-chips span { display: inline-flex; align-items: center; gap: 8px; border-radius: 12px; padding: 7px 12px; font-size: 0.82rem; background: var(--bank-surface-alt); color: var(--bank-text); }
.bento-doc-chips span::before { content: ""; width: 8px; height: 8px; border-radius: 50%; background: var(--bank-success-fg); }
.bento-doc-chips span.warn { background: var(--bank-warning-bg); }
.bento-doc-chips span.warn::before { background: var(--bank-warning-fg); }
.bento-doc-chips span.bad { background: var(--bank-danger-bg); }
.bento-doc-chips span.bad::before { background: var(--bank-danger-fg); }
.factor-grid { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 8px 14px; align-items: stretch; margin: 4px 0 8px; }
.factor-head { font-size: 0.84rem; font-weight: 650; color: var(--bank-text); display: flex; align-items: center; gap: 8px; padding: 0 2px 2px; }
.factor-head b { color: var(--bank-muted); font-weight: 600; }
.factor-dot { width: 9px; height: 9px; border-radius: 50%; flex: none; }
.factor-dot.pos { background: var(--bank-success-fg); }
.factor-dot.neg { background: var(--bank-warning-fg); }
.factor-cell { font-size: 0.85rem; line-height: 1.45; color: var(--bank-text); background: var(--bank-surface-alt); border-radius: var(--bank-r-md); padding: 10px 12px; border-left: 3px solid transparent; }
.factor-cell.pos { border-left-color: var(--bank-success-fg); }
.factor-cell.neg { border-left-color: var(--bank-warning-fg); }
.factor-cell.blk { border-left-color: var(--bank-danger-fg); background: var(--bank-danger-bg); }
.factor-cell.empty { color: var(--bank-muted); background: transparent; padding-left: 2px; }
.factor-cell.blank { background: transparent; padding: 0; }
.factor-blocktag { display: inline-block; font-size: 0.7rem; font-weight: 700; letter-spacing: 0.02em; text-transform: uppercase; color: var(--bank-danger-fg); background: var(--bank-danger-bg); border-radius: 999px; padding: 1px 7px; margin-right: 4px; }
.factor-cell.blk .factor-blocktag { background: var(--bank-surface); }
@media (max-width: 760px) { .factor-grid { grid-template-columns: minmax(0, 1fr); } .factor-cell.blank { display: none; } }
[data-testid="stExpander"] details.bank-finding, details.bank-finding { background: var(--bank-surface-alt) !important; border: 0 !important; border-radius: var(--bank-r-md) !important; padding: 10px 14px; margin: 8px 0; overflow: visible; }
.bank-finding summary:hover { background: transparent !important; }
.bank-finding summary { cursor: pointer; list-style: none; display: grid; grid-template-columns: auto auto 1fr; align-items: baseline; gap: 4px 10px; }
.bank-finding summary::-webkit-details-marker { display: none; }
.bank-finding-title { font-weight: 650; font-size: 0.9rem; color: var(--bank-text); }
.bank-finding-count { font-size: 0.72rem; font-weight: 700; color: var(--bank-muted); background: var(--bank-surface); border-radius: 999px; padding: 1px 8px; }
.bank-finding[open] summary { margin-bottom: 6px; }
.bank-finding-sum { font-size: 0.86rem; color: var(--bank-text-secondary); }
.bank-finding-list { margin: 0; padding-left: 18px; }
.bank-finding-list li { font-size: 0.86rem; line-height: 1.5; color: var(--bank-text); margin: 4px 0; }
.st-key-case_decision_summary { gap: 14px !important; }
.st-key-case_decision_summary [data-testid="stHorizontalBlock"] { gap: 14px !important; }
/* Streamlit pulls markdown up by 1rem, so tall tiles spilled into the next
   row and the bento rows touched. Tiles fill their column instead. */
.st-key-case_decision_summary [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important; height: 100%; }
.st-key-case_decision_summary [data-testid="stColumn"] > [data-testid="stVerticalBlock"],
.st-key-case_decision_summary [data-testid="stElementContainer"], .st-key-case_decision_summary [data-testid="stMarkdown"] { height: 100%; }
.bank-reason-code { margin-top: 4px; }
.bank-reason-code code { font-size: 0.72rem; color: var(--bank-muted); background: var(--bank-neutral-bg); border-radius: 6px; padding: 1px 6px; }
.bank-ai-verdict { font-size: 1.02rem; font-weight: 700; line-height: 1.45; color: var(--bank-text); margin: 2px 0 8px; }
.bank-ai-points { margin: 0 0 10px; padding-left: 18px; }
.bank-ai-points li { font-size: 0.9rem; line-height: 1.5; color: var(--bank-text-secondary); margin: 3px 0; }
.bank-ai-foot { font-size: 0.74rem; color: var(--bank-muted); border-top: 1px solid var(--bank-border); padding-top: 8px; margin-top: 6px; }
.bank-compare, .bank-compare th, .bank-compare td { border: 0 !important; }
.bank-compare td { border-top: 1px solid var(--bank-border) !important; padding: 8px 6px; }
.bank-compare th { font-size: 0.76rem; }
@media (max-width: 760px) { .bento-cmp-row { grid-template-columns: minmax(0, 1fr) 80px; } .bento-cmp-bars { grid-column: 1 / -1; grid-row: 2; } }

/* Sign-in */
.st-key-sign_in { max-width: 420px; margin: 8vh auto 0; background: var(--bank-surface); border: 0; border-radius: var(--bank-r-xl); padding: 28px 28px 18px; }
/* Sign-in: the navy of the sidebar behind the card. */
[data-testid="stAppViewContainer"]:has(.st-key-sign_in) {
  background:
    radial-gradient(ellipse 60% 50% at 70% 0%, rgba(36, 83, 201, 0.40), transparent 70%),
    radial-gradient(rgba(160, 190, 255, 0.14) 1px, transparent 1px) 0 0 / 22px 22px,
    #0F1B33 !important;
}
[data-testid="stAppViewContainer"]:has(.st-key-sign_in) [data-testid="stHeader"],
[data-testid="stAppViewContainer"]:has(.st-key-sign_in) [data-testid="stMain"] { background: transparent !important; }
[data-testid="stAppViewContainer"]:has(.st-key-sign_in) [data-testid="stToolbar"] * { color: #9FB0CC !important; }
.st-key-sign_in { box-shadow: 0 30px 80px -20px rgba(0, 0, 0, 0.55); border: 1px solid rgba(160, 190, 255, 0.18) !important; }
.st-key-sign_in .bank-brand-mark { background: transparent; padding: 0; overflow: hidden; border-radius: 8px; }
.st-key-sign_in .bank-brand-mark svg { width: 100%; height: 100%; display: block; }
[data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) { background: var(--bank-info-bg) !important; color: var(--bank-info-fg) !important; }
[data-testid="stAlertContentInfo"], [data-testid="stAlertContentInfo"] p, [data-testid="stAlertContainer"]:has([data-testid="stAlertContentInfo"]) [data-testid="stAlertDynamicIcon"] { color: var(--bank-info-fg) !important; }

/* ---------------------------------------------------------------
   Ocean layer (Loan Officer Dashboard mockups): navy rail, cool
   grey ground, ocean-blue selection. Later rules win.
   --------------------------------------------------------------- */
.bank-icon { font-family: "Material Symbols Rounded"; font-weight: 400; font-style: normal; font-size: 20px; line-height: 1; letter-spacing: normal; text-transform: none; display: inline-block; white-space: nowrap; direction: ltr; -webkit-font-feature-settings: "liga"; font-feature-settings: "liga"; -webkit-font-smoothing: antialiased; }
.bank-page-title { font-size: 1.75rem !important; letter-spacing: -0.03em; }
.bank-page-sub { font-size: 0.95rem; color: var(--bank-muted); }

/* Sidebar rail */
[data-testid="stSidebar"] label[data-testid="stRadioOption"] p { font-size: 0.94rem !important; font-weight: 600 !important; }
[data-testid="stSidebar"] label[data-testid="stRadioOption"] { padding: 9px 14px !important; }
[data-testid="stSidebar"] [data-testid="stCheckbox"] label > div:not([data-testid]) { background: var(--bank-toggle-off) !important; }
[data-testid="stSidebar"] [data-testid="stCheckbox"] label:has(input:checked) > div:not([data-testid]) { background: var(--bank-toggle-on) !important; }
[data-testid="stSidebar"] [data-testid="stCheckbox"] label > div:not([data-testid]) > div { background: #FFFFFF !important; }
[data-testid="stSidebar"] .bank-account { border-radius: 18px; }

/* Buttons and inputs */
.stButton > button[kind="primary"], [data-testid="stFormSubmitButton"] > button[kind="primaryFormSubmit"] { box-shadow: 0 1px 2px rgba(15, 27, 51, 0.10); }
.stButton > button:hover, [data-testid="stPopover"] > div > button:hover { border-color: var(--bank-primary) !important; color: var(--bank-primary-text) !important; }
.stButton > button[kind="primary"]:hover { color: var(--bank-on-primary) !important; }
[data-testid="stTextInputRootElement"]:focus-within, [data-baseweb="input"]:focus-within { border-color: var(--bank-primary) !important; box-shadow: 0 0 0 3px var(--bank-primary-soft) !important; }

/* Pills (st.pills / segmented filters) */
[data-testid="stButtonGroup"] button { border-radius: 999px !important; border: 1px solid var(--bank-border) !important; background: var(--bank-surface) !important; color: var(--bank-text) !important; font-weight: 600 !important; min-height: 36px; }
[data-testid="stButtonGroup"] button p { color: inherit !important; }
[data-testid="stButtonGroup"] button[kind$="Active"], [data-testid="stButtonGroup"] button[aria-checked="true"], [data-testid="stButtonGroup"] button[aria-pressed="true"] { background: var(--bank-primary) !important; border-color: var(--bank-primary) !important; color: var(--bank-on-primary) !important; }

/* Case path: done steps get a soft-blue tick, the current one is solid blue. */
.bank-path-step.done .bank-path-mark { background: var(--bank-primary-soft); border-color: transparent; color: var(--bank-primary-text); }
.bank-path-step.current .bank-path-mark { background: transparent; }

/* Home: needs-attention rows */
.home-attn { display: flex; gap: 14px; align-items: flex-start; }
.home-attn-icon { flex: none; width: 40px; height: 40px; border-radius: 12px; display: inline-flex; align-items: center; justify-content: center; }
.home-attn-icon .bank-icon { font-size: 21px; }
.home-attn-icon.tone-danger { background: var(--bank-danger-bg); color: var(--bank-danger-fg); }
.home-attn-icon.tone-warning { background: var(--bank-warning-bg); color: var(--bank-warning-fg); }
.home-attn-icon.tone-success { background: var(--bank-success-bg); color: var(--bank-success-fg); }
.home-attn-icon.tone-info { background: var(--bank-info-bg); color: var(--bank-info-fg); }
.home-attn-icon.tone-neutral, .home-attn-icon.tone-teal, .home-attn-icon.tone-purple { background: var(--bank-neutral-bg); color: var(--bank-neutral-fg); }
.home-attn-main { min-width: 0; }
.home-attn-head { display: flex; flex-wrap: wrap; align-items: center; gap: 6px 10px; }
.home-attn-head b { font-size: 0.98rem; color: var(--bank-text); }
.home-id { font-family: "Geist Mono", ui-monospace, Menlo, monospace; font-size: 0.76rem; color: var(--bank-muted); }
.home-attn-text { color: var(--bank-text-secondary); font-size: 0.88rem; line-height: 1.5; margin-top: 4px; }
[class*="st-key-priority_task_"] { padding: 14px 0; }

/* Home: navy quick-start tile */
.st-key-home_quick { background: var(--bank-hero-bg); border-radius: var(--bank-r-xl); padding: 22px 22px 20px; gap: 12px !important; height: 100%; box-sizing: border-box; }
.st-key-home_quick * { color: var(--bank-hero-text); }
.home-quick-eyebrow { font-size: 0.78rem; font-weight: 600; color: var(--bank-hero-muted) !important; }
.home-quick-title { font-size: 1.4rem; font-weight: 700; letter-spacing: -0.025em; margin-top: 2px; }
.home-quick-text { font-size: 0.9rem; color: var(--bank-hero-muted) !important; margin-top: 6px; line-height: 1.5; }
.home-quick-label { font-size: 0.78rem; font-weight: 600; color: var(--bank-hero-muted) !important; border-top: 1px solid rgba(160, 190, 255, 0.16); padding-top: 14px; margin-top: 6px; }
.st-key-home_quick .stButton > button { background: var(--bank-hero-text) !important; border: 0 !important; min-height: 44px; }
.st-key-home_quick .stButton > button, .st-key-home_quick .stButton > button * { color: var(--bank-hero-bg) !important; }
.st-key-home_quick .stButton > button:hover { opacity: 0.92; }
.st-key-dash_quick_continue_draft button { background: var(--bank-hero-chip) !important; justify-content: space-between !important; text-align: left; }
.st-key-dash_quick_continue_draft button, .st-key-dash_quick_continue_draft button * { color: var(--bank-hero-text) !important; }

/* Home: the case board */
[class*="st-key-home_col_"] { background: var(--bank-surface-alt); border-radius: 18px; padding: 14px 12px; gap: 8px !important; height: 100%; box-sizing: border-box; }
.home-col-head { display: flex; align-items: center; gap: 8px; font-size: 0.92rem; color: var(--bank-text); padding: 0 4px; }
.home-col-dot { width: 8px; height: 8px; border-radius: 50%; flex: none; }
.home-col-count { color: var(--bank-muted); font-size: 0.8rem; font-weight: 500; }
.home-col-sub { font-size: 0.78rem; color: var(--bank-muted); padding: 2px 4px 6px; }
.home-board-empty, .home-board-more { font-size: 0.8rem; color: var(--bank-muted); padding: 4px; }
[class*="st-key-home_card_"] { position: relative; background: var(--bank-surface); border: 1px solid var(--bank-border); border-radius: 14px; padding: 12px 14px; transition: border-color 120ms ease, box-shadow 120ms ease; }
[class*="st-key-home_card_"]:hover { border-color: var(--bank-primary); box-shadow: 0 6px 18px rgba(15, 27, 51, 0.08); }
[class*="st-key-home_card_"] .stButton, [class*="st-key-home_card_"] [data-testid="stElementContainer"]:has(.stButton) { position: absolute !important; inset: 0; margin: 0 !important; z-index: 2; }
[class*="st-key-home_card_"] .stButton button { width: 100% !important; height: 100% !important; opacity: 0; cursor: pointer; }
.home-card-top { display: flex; justify-content: space-between; align-items: baseline; gap: 8px; }
.home-card-top b { font-size: 0.9rem; color: var(--bank-text); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; min-width: 0; }
.home-card-top .home-id { flex: none; font-size: 0.7rem; }
.home-card-amt { font-size: 0.84rem; color: var(--bank-text-secondary); margin-top: 3px; }
.home-card-line { font-size: 0.8rem; margin-top: 6px; color: var(--bank-muted); }
.home-card-line.tone-success { color: var(--bank-success-fg); }
.home-card-line.tone-danger { color: var(--bank-danger-fg); }
.home-card-line.tone-warning { color: var(--bank-warning-fg); }
.home-card-line.tone-info { color: var(--bank-info-fg); }
@media (max-width: 960px) { [class*="st-key-home_col_"] { height: auto; } }

/* Applications: progress segments in the stage column */
.cases-progress { display: inline-flex; gap: 4px; }
.cases-progress i { width: 18px; height: 5px; border-radius: 999px; background: var(--bank-neutral-bg); }
.cases-progress i.on { background: var(--bank-primary); }

/* Risk-o-meter */
.risk-meter { display: flex; flex-direction: column; align-items: center; text-align: center; }
.risk-meter svg { width: 100%; max-width: 260px; height: auto; display: block; }
.risk-level { display: inline-flex; align-items: center; gap: 8px; font-size: 1.3rem; font-weight: 700; letter-spacing: -0.02em; color: var(--bank-text); margin-top: 4px; }
.risk-level i { width: 11px; height: 11px; border-radius: 50%; display: inline-block; }
.risk-sub { font-size: 0.84rem; color: var(--bank-text-secondary); margin-top: 4px; }
.risk-legend { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 6px 14px; margin-top: 14px; padding-top: 12px; border-top: 1px solid var(--bank-border); width: 100%; text-align: left; }
.risk-legend span { font-size: 0.78rem; color: var(--bank-muted); display: inline-flex; align-items: center; gap: 7px; }
.risk-legend span i { width: 10px; height: 10px; border-radius: 3px; display: inline-block; }
.risk-legend span.on { color: var(--bank-text); font-weight: 650; }

/* FOIR card: scale, income breakdown and capacity */
.foir-scale { position: relative; height: 10px; border-radius: 999px; background: var(--bank-neutral-bg); margin-top: 12px; }
.foir-scale > span { position: absolute; left: 0; top: 0; bottom: 0; border-radius: 999px; }
.foir-scale > i { position: absolute; top: -5px; bottom: -5px; width: 2px; background: var(--bank-text); border-radius: 2px; }
.foir-scale > i.form { width: 8px; top: -4px; bottom: -4px; background: var(--bank-surface); border: 2px solid var(--bank-text); border-radius: 3px; transform: translateX(-4px); }
.foir-ticks { display: flex; justify-content: space-between; font-size: 0.7rem; color: var(--bank-muted); margin-top: 6px; }
.foir-section { border-top: 1px solid var(--bank-border); margin-top: 14px; padding-top: 12px; }
.foir-section-title { font-size: 0.88rem; font-weight: 650; color: var(--bank-text); }
.foir-stack { display: flex; height: 14px; border-radius: 999px; overflow: hidden; background: var(--bank-neutral-bg); margin-top: 10px; }
.foir-stack span { display: block; height: 100%; }
.foir-legend { display: flex; flex-direction: column; gap: 6px; margin-top: 10px; }
.foir-legend div { display: flex; align-items: center; gap: 8px; font-size: 0.82rem; color: var(--bank-text-secondary); }
.foir-legend div i { width: 10px; height: 10px; border-radius: 3px; flex: none; }
.foir-legend div b { margin-left: auto; color: var(--bank-text); font-weight: 650; }
.foir-cap-row { display: flex; justify-content: space-between; font-size: 0.82rem; color: var(--bank-text-secondary); margin-top: 10px; }
.foir-cap-row b { font-weight: 700; }
.foir-cap-bar { height: 8px; border-radius: 999px; background: var(--bank-neutral-bg); margin-top: 6px; overflow: hidden; }
.foir-cap-bar span { display: block; height: 100%; border-radius: 999px; }

/* Layout fixes for the Ocean layer */
[data-testid="stSidebar"][data-collapsed="false"] { width: 256px !important; min-width: 256px !important; max-width: 256px !important; }
[data-testid="stSidebar"][data-collapsed="true"] { min-width: 0 !important; max-width: 0 !important; width: 0 !important; overflow: hidden; }
.st-key-home_quick [data-testid="stMarkdownContainer"], [class*="st-key-home_card_"] [data-testid="stMarkdownContainer"],
[class*="st-key-home_col_"] [data-testid="stMarkdownContainer"] { margin-bottom: 0 !important; }
.st-key-case_board [data-testid="stHorizontalBlock"], [data-testid="stHorizontalBlock"]:has(> [data-testid="stColumn"] .st-key-home_quick) { align-items: stretch; }
[data-testid="stColumn"]:has(> [data-testid="stVerticalBlock"] > [class*="st-key-home_col_"]) > [data-testid="stVerticalBlock"],
[data-testid="stColumn"]:has(.st-key-home_quick) > [data-testid="stVerticalBlock"],
[data-testid="stColumn"]:has(.st-key-priority_tasks) > [data-testid="stVerticalBlock"] { height: 100%; }
.st-key-priority_tasks { height: 100%; box-sizing: border-box; }
.st-key-home_quick .home-quick-text { margin-bottom: 8px; }
.risk-level small { font-size: 0.85rem; font-weight: 600; color: var(--bank-muted); letter-spacing: 0; }
.risk-legend em { font-style: normal; color: var(--bank-muted); font-weight: 400; font-size: 0.72rem; }
.glance { margin-top: 12px; height: auto !important; }
.glance-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 14px 16px; margin-top: 12px; }
.glance-label { font-size: 0.78rem; color: var(--bank-muted); }
.glance-value { font-size: 1.6rem; font-weight: 700; letter-spacing: -0.03em; color: var(--bank-text); line-height: 1.15; margin-top: 2px; }
.glance-note { font-size: 0.74rem; color: var(--bank-muted); }
[class*="st-key-home_col_"] { min-height: 260px; }
[data-testid="stSidebar"] .bank-brand-sub { white-space: nowrap !important; font-size: 0.66rem; }
.st-key-home_quick { height: auto; }
[data-testid="stMarkdownContainer"]:has(.glance), [data-testid="stMarkdownContainer"]:has(.foir-stack) { margin-bottom: 0 !important; }
[data-testid="stButtonGroup"] button * { color: var(--bank-text) !important; }
[data-testid="stButtonGroup"] button[aria-checked="true"] *, [data-testid="stButtonGroup"] button[aria-pressed="true"] * { color: var(--bank-on-primary) !important; }
/* Vega charts draw with the static light theme too; invert them in dark. */
[data-testid="stVegaLiteChart"], [data-testid="stArrowVegaLiteChart"] { filter: var(--bank-grid-filter); border-radius: var(--bank-r-md); overflow: hidden; }
"""


def tile(**kwargs: Any) -> Any:
    """A bordered container drawn as a bento tile.

    Streamlit gives bordered containers no attribute that CSS can select, so
    each tile carries a hidden marker element the stylesheet keys on."""
    box = st.container(border=True, **kwargs)
    box.markdown('<span class="bento-mark"></span>', unsafe_allow_html=True)
    return box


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
    "tile",
    "get_theme_tokens",
    "get_ui_theme",
]
