"""Testbench: synthetic parts with ground truth, an end-to-end harness and a
static results gallery. Nothing in ``src/mfgr`` imports from here."""

TRUTH_SCHEMA = "mfgr-testbench-truth/1"
RESULT_SCHEMA = "mfgr-testbench-result/1"


def _require_schema(doc, expected: str, kind: str) -> None:
    """Raise ``ValueError`` unless *doc* is a ``dict`` carrying *expected*.

    This is the single load-boundary guard shared by :func:`validate_truth`
    and :func:`validate_result` so the canonical schema-version constants in
    this module are the only place the version strings are written down.
    """
    if not isinstance(doc, dict):
        raise ValueError(
            f"{kind} document must be a dict, got {type(doc).__name__}"
        )
    if "schema" not in doc:
        raise ValueError(
            f"{kind} document is missing the 'schema' key "
            f"(expected {expected!r})"
        )
    got = doc["schema"]
    if got != expected:
        raise ValueError(
            f"{kind} document declares schema {got!r}, expected {expected!r}"
        )


def validate_truth(doc) -> None:
    """Enforce :data:`TRUTH_SCHEMA` on a loaded ground-truth document.

    Callers at the load boundary (``synth.truth``, ``golden.fetch``,
    ``golden.score``) should pass the freshly decoded JSON mapping here before
    trusting any of its fields.
    """
    _require_schema(doc, TRUTH_SCHEMA, "truth")


def validate_result(doc) -> None:
    """Enforce :data:`RESULT_SCHEMA` on a loaded result document."""
    _require_schema(doc, RESULT_SCHEMA, "result")
