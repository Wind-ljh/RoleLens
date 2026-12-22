"""JobPilot External Stateless Worker Package.

Architectural Boundary:
- This package (`worker/`) is an independent, stateless batch-processing module
  designed to run in local CLI, GCP CPU VM (until end of Feb 2027), or GitHub Actions
  (`schedule` + `workflow_dispatch` from Mar 2027 onwards).
- Server-side resident `APScheduler` daemons, server-side scraping, and synchronous
  server-side JD LLM extraction/vectorization on the 2C2G production host are
  strictly prohibited (see `docs/ARCHITECTURE.md`).
- Processed, verified, and vectorized job batches are pushed to the 2C2G main host
  exclusively via the HMAC-SHA256 signed endpoint `POST /internal/ingest/jobs`.
"""
