"""The language and scoring-profile names the CLI and HTTP API accept.

Both entry points read these tuples, so a new choice cannot be added to one
and forgotten in the other. This module stays small and imports neither
`evidence` nor CrewAI: `evidence` loads `.env` and starts telemetry on import,
while the command line and `api.models` only need the names.
"""

from academic_agent.report_display import HEADING_TRANSLATIONS

# "Chinese" remains alongside the table's "Simplified Chinese" because the
# page's menu and older saved requests use it; the worker maps it to
# Simplified Chinese for report headings.
LANGUAGE_NAMES = ("English", "Chinese", *HEADING_TRANSLATIONS.keys())

# The rubric names in `evidence._WEIGHT_PROFILES`, kept here so neither the
# command line nor the API request model has to import CrewAI.
WEIGHT_PROFILE_NAMES = (
    "biomedical",
    "clean_tech",
    "industrial",
    "material_science",
    "software_ai",
)

# What the page and older drafts send for "no preference"; the worker treats
# it as automatic.
AUTO_OPTION = "Auto (detect from topic)"
