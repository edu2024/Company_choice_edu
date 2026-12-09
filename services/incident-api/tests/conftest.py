"""
conftest.py — pytest configuration for incident-api tests.

Adds the monorepo root and the ``incident-api/`` parent to ``sys.path`` so that
imports work regardless of where tests are launched from:

- ``from services.agent.graph import run_agent``  → needs monorepo root
- ``from app.main import app``                     → needs ``incident-api/`` parent
  (so ``import app`` resolves to ``services/incident-api/app/``)

File layout:
    tests/conftest.py            (this file)
    services/incident-api/       (contains the ``app`` package)
    services/incident-api/app/   (the ``app`` package directory)
    services/                    (parent of incident-api)
    <monorepo-root>              (3 levels up from this file)
"""

import sys
from pathlib import Path

_HERE = Path(__file__).resolve().parent  # tests/

# Monorepo root: tests/ → incident-api/ → services/ → <root>
_MONOREPO_ROOT = _HERE.parents[2]

# The parent of the ``app`` package — adding this to sys.path lets
# ``import app`` resolve to ``services/incident-api/app/``.
_INCIDENT_API_DIR = _HERE.parent  # services/incident-api/

for _path in (_INCIDENT_API_DIR, _MONOREPO_ROOT):
    _str = str(_path)
    if _str not in sys.path:
        sys.path.insert(0, _str)
