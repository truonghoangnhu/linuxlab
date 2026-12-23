"""The label of a workstation -- "M12", "PM2-07" -- as people say it and
as every record holds it (ADR-020 point 3)."""

import re

# Letters, digits and hyphens, stored in upper case.
_LABEL = re.compile(r"[A-Z0-9-]{1,20}")


def clean_label(label):
    """A workstation label as it is stored; ValueError for anything else."""
    label = label.strip().upper() if isinstance(label, str) else ""
    if not _LABEL.fullmatch(label):
        raise ValueError("a workstation label is 1 to 20 letters, digits or hyphens")
    return label
