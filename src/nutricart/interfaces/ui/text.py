# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Render note, model and provider text literally in Markdown-based widgets."""

import re

_MARKDOWN = re.compile(r"([\\`*_{}\[\]()#+\-.!|<>~$])")


def plain(text: str) -> str:
    """Escape markup while preserving the user's words."""
    return _MARKDOWN.sub(r"\\\1", text)
