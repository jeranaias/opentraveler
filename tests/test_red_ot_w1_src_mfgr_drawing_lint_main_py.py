"""
REM-OT-1022 — Missing --plan/--meta/--geometry silently skips checks yet still reports PASS.

The drawing_lint CLI accepts zero evidence files (--plan, --meta, --geometry).
When none are supplied the linter has nothing to cross-check, yet it still
prints PASS and exits 0.  A gate that never ran must not be reported as passed.

Expected safe behaviour (currently FAILS):
  * Running the CLI without any evidence flags must NOT return exit-code 0.
  * The JSON payload must carry a ``skipped`` (or equivalent) indicator.
  * Human-readable output must mention the skipped / missing evidence.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import textwrap

import pytest

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _run_cli(*extra_args: str) -> subprocess.CompletedProcess[str]:
    """Invoke ``python -m mfgr.drawing_lint`` with a minimal valid SVG and
    *no* evidence flags, returning the completed process."""
    # Build a trivially valid SVG so the linter doesn't bail on bad input (rc 2).
    svg_content = textwrap.dedent("""\
        <?xml version="1.0" encoding="UTF-8"?>
        <svg xmlns="http://www.w3.org/2000/svg"
             width="420mm" height="297mm"
             viewBox="0 0 420 297">
          <rect x="10" y="10" width="400" height="277"
                fill="none" stroke="black" stroke-width="0.5"/>
          <text x="200" y="280" font-size="5" text-anchor="middle">
            TEST DRAWING
          </text>
        </svg>
    """)
    svg_path = os.path.join(os.path.dirname(__file__), "_rem_ot_1022_tmp.svg")
    with open(svg_path, "w") as fh:
        fh.write(svg_content)

    try:
        result = subprocess.run(
            [sys.executable, "-m", "mfgr.drawing_lint", svg_path, *extra_args],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result
    finally:
        if os.path.exists(svg_path):
            os.unlink(svg_path)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class TestMissingEvidenceDoesNotPass:
    """Without --plan, --meta, or --geometry the CLI must not report a clean
    pass.  A gate that was never exercised must surface as a failure (or at
    least a distinct non-zero exit code)."""

    # ---- exit code --------------------------------------------------------

    def test_no_evidence_flags_must_not_exit_zero(self):
        """REM-OT-1022: CLI with no evidence flags must return non-zero."""
        proc = _run_cli()
        assert proc.returncode != 0, (
            "CLI returned exit-code 0 despite zero evidence files being "
            "supplied — the gate was silently skipped but reported as PASS. "
            f"stdout:\n{proc.stdout}"
        )

    def test_no_evidence_flags_json_must_not_report_pass_true(self):
        """REM-OT-1022: JSON payload must not contain ``pass: true`` when
        no evidence was provided."""
        proc = _run_cli("--json")
        # Even if the process crashes, we want a parseable payload or a
        # non-zero exit.  If it *does* exit 0, the JSON must not say pass.
        if proc.returncode == 0:
            payload = json.loads(proc.stdout)
            assert payload.get("pass") is not True, (
                "JSON payload reports pass=true with zero evidence files. "
                f"Payload:\n{json.dumps(payload, indent=2)}"
            )

    # ---- skipped / evidence-missing indicator in JSON ---------------------

    def test_json_payload_indicates_skipped_checks(self):
        """REM-OT-1022: The JSON output must contain a field that signals
        checks were skipped due to missing evidence (e.g. ``skipped``,
        ``evidence_missing``, or ``required_evidence``)."""
        proc = _run_cli("--json")
        # Parse regardless of exit code — we're checking the payload shape.
        try:
            payload = json.loads(proc.stdout)
        except (json.JSONDecodeError, TypeError):
            pytest.skip("No JSON output produced — cannot inspect payload")

        skip_indicators = {"skipped", "evidence_missing", "required_evidence",
                           "missing_evidence", "gates_skipped"}
        found = skip_indicators & set(payload.keys())
        assert found, (
            "JSON payload lacks any key indicating skipped/missing evidence. "
            f"Keys present: {sorted(payload.keys())}. "
            f"Payload:\n{json.dumps(payload, indent=2)}"
        )

    # ---- human-readable output mentions the gap ---------------------------

    def test_human_output_mentions_skipped_or_missing_evidence(self):
        """REM-OT-1022: Human-readable (non-JSON) output must mention that
        evidence was missing or checks were skipped."""
        proc = _run_cli()
        combined = (proc.stdout + proc.stderr).lower()
        keywords = [
            "skip", "missing", "no evidence", "no plan", "no meta",
            "no geometry", "required", "absent", "not provided",
            "insufficient", "incomplete",
        ]
        assert any(kw in combined for kw in keywords), (
            "Human-readable output does not mention missing/skipped evidence. "
            f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
        )

    # ---- partial evidence still flagged -----------------------------------

    def test_only_plan_supplied_still_flags_missing_meta_and_geometry(self):
        """REM-OT-1022: Supplying --plan alone should still flag that --meta
        and --geometry are absent rather than silently passing."""
        # Create a minimal plan JSON so the linter doesn't error on bad input.
        plan_path = os.path.join(os.path.dirname(__file__), "_rem_ot_1022_plan.json")
        with open(plan_path, "w") as fh:
            json.dump({"measurements": []}, fh)

        try:
            proc = _run_cli("--plan", plan_path)
            # Must not silently pass with only partial evidence.
            if proc.returncode == 0:
                # If it does pass, the JSON must at least acknowledge the gap.
                try:
                    payload = json.loads(proc.stdout)
                except (json.JSONDecodeError, TypeError):
                    payload = {}
                skip_indicators = {"skipped", "evidence_missing",
                                   "required_evidence", "missing_evidence",
                                   "gates_skipped"}
                found = skip_indicators & set(payload.keys())
                assert found, (
                    "CLI exited 0 with only --plan supplied but JSON payload "
                    "does not indicate missing --meta/--geometry evidence. "
                    f"Payload:\n{json.dumps(payload, indent=2)}"
                )
        finally:
            if os.path.exists(plan_path):
                os.unlink(plan_path)
