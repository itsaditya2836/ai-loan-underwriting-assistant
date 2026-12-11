"""Dark mode: typed values, dropdown options and grids follow the active theme.

Streamlit paints typed values with the static config textColor (light theme),
so the stylesheet must set every text-like control from the theme variables.
"""

from __future__ import annotations

from app.ui.theme import _STYLESHEET, THEME_PALETTES, _variables


def test_typed_values_use_the_theme_text_colour():
    assert "-webkit-text-fill-color: var(--bank-text) !important" in _STYLESHEET
    assert '[data-testid="stMain"] textarea' in _STYLESHEET
    assert "input::placeholder" in _STYLESHEET


def test_dropdown_options_and_multiselect_follow_the_theme():
    assert '[role="listbox"] [role="option"]' in _STYLESHEET
    assert '[data-testid="stMultiSelect"] .react-aria-ComboBox > div' in _STYLESHEET
    assert '[data-testid="stText"], [data-testid="stText"] *' in _STYLESHEET


def test_dataframe_canvas_is_inverted_only_in_dark_mode():
    assert THEME_PALETTES["light"]["grid_filter"] == "none"
    assert "invert" in THEME_PALETTES["dark"]["grid_filter"]
    assert "--bank-grid-filter: none;" in _variables(THEME_PALETTES["light"])
    assert '[data-testid="stDataFrame"] { filter: var(--bank-grid-filter); }' in (
        _STYLESHEET
    )
