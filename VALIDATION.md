# Validation report

Date: 2026-09-23

## Passed on the packaging host

- Python AST parse: all 12 files in `app/` and `tests/`
- JSON parse: `config/jobvision.example.json`
- Rule classifier checks: accounting classification and unknown-text fallback
- Path safety check: separators and traversal sequences are removed from folder names
- Manual configuration review: noVNC is bound to host loopback only; PostgreSQL is not published; credentials are sourced from `.env`

## Requires the target Ubuntu host

- `docker compose config -q`
- Image build and container health checks
- Authenticated end-to-end download from the owner's JobVision employer account
- Final DOM selector calibration after manual login
- Webhook delivery against the actual internal endpoint

Docker was not available on the packaging host, so no Docker build is claimed here. Run the commands in README on the target Ubuntu server before production use.
