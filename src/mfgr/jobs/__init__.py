"""The job runner's parts: a supervised pool of worker processes (pool), their resource
limits (limits), the STEP pre-check (precheck), the persistent queue (queue) and what the
workers run (tasks). The API side is mfgr.api.runner; see docs/performance.md."""
