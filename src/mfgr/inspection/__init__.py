"""Inspection planning: characteristics, default tolerances, and gauges.

Entry points:
    draft_plan(part, geo, routing, engineer_tolerances=None, shop=None) -> InspectionPlan
    coverage_gaps(geo, plan, part=None) -> list[str]   # empty == every toleranced feature is covered

``draft_plan`` takes optional ``engineer_tolerances`` overrides (named-engineer
tolerance edits applied on top of the default tolerance table) and an optional
``shop`` configuration mapping used to resolve shop-specific inspection rules.
Both default to ``None``, so callers that supply neither keep the historical
behaviour.

``coverage_gaps`` reports toleranced features the plan does not cover.  Passing
``part`` enables requirement-based gap detection (print requirements, notes and
customer callouts carried on the part); omitting it weakens detection to
geometry-only checks.
"""

from .plan import coverage_gaps, draft_plan

__all__ = ["coverage_gaps", "draft_plan"]
