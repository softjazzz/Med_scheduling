"""Independent roster checker (S01 AC-20, AC-21).

Must never import compilation or solver code: it is the reference the solver
is cross-validated against.
"""

from nsched_engine.check.checker import Roster, Violation, check

__all__ = ["Roster", "Violation", "check"]
