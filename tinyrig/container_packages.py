"""Names accepted by the managed Debian package workflow."""

import re
from pathlib import Path


PACKAGE_RECEIPT = Path("/opt/tinyrig/managed-packages.tsv")
MANAGED_PACKAGES = "managed-packages.json"
APT_INSTALL = "apt-get install -y --no-install-recommends"


def package_names(values):
    if not isinstance(values, list) or len(values) > 64 or any(
        not isinstance(value, str) or value.endswith("-")
        or re.fullmatch(r"[a-z0-9][a-z0-9.+-]{0,127}", value) is None
        for value in values
    ):
        raise ValueError("Provide up to 64 Debian package names from the image's configured repositories")
    return sorted(set(values))
