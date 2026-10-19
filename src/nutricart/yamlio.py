# SPDX-FileCopyrightText: 2026 Longho Bernard
# SPDX-License-Identifier: MIT
"""Safe YAML reading shared by settings, the knowledge graph and codegen.

Every caller reports a missing file, invalid YAML or a non-mapping document the same way.
The caller chooses how the file is named in the message, so absolute paths stay out of it.
"""

from pathlib import Path
from typing import Any

import yaml

from nutricart.domain.errors import ConfigError


def read_mapping(path: Path, *, shown: str, message: str) -> dict[str, Any]:
    """Read a YAML document whose top level is a mapping.

    Args:
        path: The file to read, as UTF-8.
        shown: How the file is named in error details.
        message: The user-safe summary for the raised error.

    Returns:
        The parsed mapping; an empty file yields an empty mapping.

    Raises:
        ConfigError: The file is missing, is not valid YAML, or is not a mapping.
    """
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(message, errors={shown: ["The file does not exist."]}) from None
    except yaml.YAMLError:
        raise ConfigError(message, errors={shown: ["The file is not valid YAML."]}) from None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError(message, errors={shown: ["The top level must be a mapping."]})
    return loaded
