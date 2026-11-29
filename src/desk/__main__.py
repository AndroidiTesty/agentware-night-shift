"""python -m desk ...: works without an activated venv (and never hits Windows desk.cpl)."""
from .cli import main

raise SystemExit(main())
