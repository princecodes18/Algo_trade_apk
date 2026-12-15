"""Import the ict-smc-algo skill's tested code so the app and the skill share one rule set.

The skill lives in .claude/skills/ict-smc-algo/scripts (single source of truth). If you
move the skill to ~/.claude/skills, update SKILL_SCRIPTS or copy the two scripts here.
"""

from __future__ import annotations

import sys
from pathlib import Path

SKILL_SCRIPTS = (
    Path(__file__).resolve().parent.parent / ".claude" / "skills" / "ict-smc-algo" / "scripts"
)
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import ict_primitives as ict  # noqa: E402
from example_strategy import BacktestConfig, ICTStrategy  # noqa: E402

__all__ = ["BacktestConfig", "ICTStrategy", "SKILL_SCRIPTS", "ict"]
