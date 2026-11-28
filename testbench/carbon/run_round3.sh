#!/usr/bin/env bash
# Round-3 checks, one after another (detach with bg.sh):
#   bash testbench/carbon/bg.sh r3 testbench/carbon/run_round3.sh
# 1. targeted tests (mock + live DB), 2. cleanup dry run (deletes nothing),
# 3. hero draft + approval dry run (writes nothing to Carbon). Last line "RC=<n>".
cd "$(dirname "$0")/../.."
rc=0
uv run pytest -q -s -p no:cacheprovider -rfE \
  tests/test_carbon_approval_gate.py tests/test_carbon_overhead_drawing.py tests/test_carbon_http_parity.py \
  tests/test_carbon_http_release.py tests/test_carbon_http_resume.py tests/test_carbon_http_soak.py \
  tests/test_carbon_diff_precision.py tests/test_carbon_http_ratelimit.py tests/test_carbon_http_webhooks.py \
  tests/test_carbon_http_gen.py tests/test_carbon_db_mapping.py tests/test_carbon_db_release.py \
  tests/test_api_approval.py tests/test_api_flow.py tests/test_mcp_server.py tests/test_api_exports.py || rc=1
echo "TESTS_RC=$rc"
uv run python testbench/carbon/cleanup_test_records.py || rc=1
uv run python testbench/carbon/release_hero.py --dry-run || echo "HERO_DRY_RC=$?"
echo "RC=$rc"
