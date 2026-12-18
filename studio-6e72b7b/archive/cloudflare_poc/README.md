# Cloudflare remote access proof of concept

ASRLab Studio successfully demonstrated read-only remote access to Workspace and Endurance Monitor. The application gateway was decommissioned on 5 December 2026 to restore local-only operation pending institutional authorization. The native dashboard is available at `http://127.0.0.1:19001`. The [rollback report](../../reports/CLOUDFLARE_DECOMMISSIONING_2026-12-05.md) records the host changes and verification.

The historical deployment connected `studio.asrlab.cloud` to the loopback gateway at `127.0.0.1:19010` via the `asrlab-casper` tunnel. The gateway validated Cloudflare Access JWTs against the team’s public signing keys, served the application from read-only SQLite connections, and wrote redacted audit records. The dashboard access key stayed on the native dashboard. The preserved tests cover read-only enforcement, access checks, session handling, and the Fetch Metadata correction for top-level navigation.

## Source and evidence

- The archive contains the gateway module, its tests, its example configuration, and a reference copy of its systemd unit. The unit has an `.example` suffix and sits outside the active deployment templates. The third-party dependencies are scoped to this archive.
- Local Git revision `eb316e5e4e24ce9800fb5e7ef755109509962fdf` retains the original setup and security documentation in `README.md`, the original frontend in `dashboard/app.js`, and the previous source layout.
- The endurance evidence directory `/srv/asrlab-data/qwen4-evaluation/endurance/endurance-v2-20261204T1506Z` holds the deployment and cross-site navigation fix in `INFRASTRUCTURE_CHANGES.json`, alongside its telemetry and sanitized screenshots. The system journal holds Cloudflare connector and gateway service history.
- The private gateway audit log remains at `/srv/asrlab-data/qwen4-evaluation/remote-gateway/audit.jsonl`. The IEEE Access manuscript in `/srv/asrlab-data/qwen4-evaluation/publications/asrlab-studio-ieee/manuscript/` retains the HTTP 502 diagnosis. The conference paper evidence remains in its existing publication directory.

Run the archived security tests from the repository root in an environment with the packages listed in [requirements.txt](requirements.txt). The suite uses temporary data, loopback sockets, and simulated Cloudflare signing keys.

```bash
python3 -B -m unittest archive.cloudflare_poc.tests.test_remote_gateway -v
```
