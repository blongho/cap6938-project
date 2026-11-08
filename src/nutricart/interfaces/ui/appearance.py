# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Small responsive enhancements to native, labelled Streamlit controls."""

import streamlit as st


def apply_appearance() -> None:
    """Keep task navigation and action controls usable at narrow widths and keyboard focus."""
    st.html("""
<style>
button, input, select, textarea { min-height: 2.75rem; }
button:focus-visible, input:focus-visible, textarea:focus-visible,
[role="tab"]:focus-visible { outline: 3px solid currentColor; outline-offset: 3px; }
[data-baseweb="tab-list"] { flex-wrap: wrap; height: auto; gap: .25rem; }
[data-baseweb="tab"] { white-space: normal; }
@media (max-width: 640px) {
  [data-testid="stHorizontalBlock"] { flex-direction: column; }
  [data-testid="stColumn"] { width: 100% !important; flex: 1 1 auto !important; }
  [data-testid="stMainBlockContainer"] { padding-left: 1rem; padding-right: 1rem; }
}
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after { scroll-behavior: auto !important; }
}
</style>
""")
