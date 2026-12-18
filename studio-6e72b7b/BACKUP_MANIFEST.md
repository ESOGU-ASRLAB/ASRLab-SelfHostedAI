# ASRLab Studio — Secure GitHub Backup Manifest

This manifest documents the exact boundary between **source code backed up to GitHub** and **runtime state, model weights, experimental evidence, and credentials** that remain strictly local and require separate encrypted backup procedures.

> **Important:** GitHub is a **source-code backup only**. It is **not** a replacement for encrypted backups of live SQLite databases, experimental telemetry archives, or authentication credentials.

---

## 1. Included in GitHub Source Backup

| Path | Category | Contents |
| --- | --- | --- |
| `AGENTS.md` | Governance | Workspace operational rules and safety checkpoints |
| `README.md` | Documentation | Architecture, setup, model tags, systemd, remote gateway, tests, and restoration guide |
| `BACKUP_MANIFEST.md` | Documentation | This inclusion/exclusion and separate-restoration manifest |
| `archive/cloudflare_poc/` | Historical proof of concept | Cloudflare gateway source, security tests, example configuration, dependency manifest, and evidence index |
| `.gitignore` | Repository policy | Hardened exclusion rules for weights, databases, state, logs, caches, and secrets |
| `.env.example` | Config template | Non-secret environment variable defaults (`OLLAMA_HOST`, `OLLAMA_NO_CLOUD`, etc.) |
| `agents/` | Agent definitions | Role prompts and charters (`AGENTS.md`, `IDENTITY.md`, `SOUL.md`, `USER.md`) for all 8 SDLC roles |
| `benchmarks/` | Benchmark harnesses | Non-sensitive local model evaluation and acceptance benchmark Python modules |
| `configs/` | Config & systemd templates | `model_candidates.json`, `model_timeouts.json`, `endurance_24h_workloads.json`, `role_permissions.json`, `storage.json`, `ollama.service`, `openclaw.example.json`, `sandbox.example.json`, `model_routing.example.json`, and `configs/systemd/*` |
| `contracts/` | Schemas & contracts | `roles.json`, `equipment.json`, `IMPLEMENTATION_CONTRACT.json`, `IMPLEMENTATION_TASK_GRAPH.json` |
| `dashboard/` | Unified Studio UI | Enterprise dark Workspace + Endurance Monitor web assets (`index.html`, `style.css`, `app.js`, `office.js`, MIT-licensed `vendor/star-office/*`) |
| `framework/` | Runtime library | Reusable Python database, HTTP, validation, query, and scaffolding framework |
| `generators/` | Code/package helpers | Architecture and deterministic package generators |
| `orchestrator/` | Core backend | Deterministic controller, native OpenClaw worker, policy validators, profile builder, local dashboard, Endurance Monitor, 24-hour endurance harness, recovery, and ported modules |
| `pilot_work/` & `reference_work/` | Synthetic reference code | Synthetic equipment pilot and reference application source (runtime `container-data/` excluded) |
| `reports/` | Approved reports | Phase verification reports, model evaluation summaries, non-sensitive benchmark JSONs, and endurance V1 report |
| `scripts/` | Automation scripts | Workstation setup, Ollama install, model staging, OpenClaw setup, rootless Docker, storage partitioning, and verification scripts (`01_*`–`32_*`) |
| `tests/` | Automated test suite | Unit, regression, security, sandbox, endurance, controller, and ported tests (using synthetic fixtures only) |
| `ui-redesign/` & `ui-refinement/` | UI evolution records | Historical UI redesign/refinement source, compatibility scripts, and non-sensitive design-review screenshots |
| `validators/` | Output validators | Structured, architecture, and recovery code validators |

---

## 2. Excluded from GitHub Backup (via `.gitignore`)

| Category | Exclusion Patterns | Reason |
| --- | --- | --- |
| **AI model weights & caches** | `*.gguf`, `*.safetensors`, `*.bin`, `*.pt`, `*.pth`, `*.onnx`, `*.ckpt`, `*.ollama`, `models/`, `ollama-models/`, `blobs/`, `sha256-*`, `.cache/`, `hf_cache/`, `huggingface/` | Multi-gigabyte binary weights exceed GitHub limits and are re-downloadable from official sources |
| **Runtime state & live SQLite DBs** | `state/`, `*.sqlite`, `*.sqlite3`, `*.sqlite3-*`, `*.db`, `*.db-wal`, `*.db-shm`, `*-wal`, `*-shm`, `reference_work/*/container-data/` | Active databases, project workspaces, browser test profiles, and root-owned disk partition backups belong in encrypted offline backups |
| **Runtime & private audit logs** | `logs/`, `*.log`, `audit.jsonl`, `audit.jsonl.*` | Ephemeral host logs and gateway access audit trails containing client IP / authenticated user metadata |
| **Secrets, keys, tokens & live host configs** | `.env`, `.env.*` (except `.env.example`), `*.key`, `*.pem`, `*.p12`, `*.pfx`, `*.jks`, `*.kdbx`, `id_rsa*`, `id_ed25519*`, `dashboard.key`, `gateway-token`, `tunnel-token*`, `cloudflared*.json`, `*secret*`, `*credential*`, `configs/remote_gateway.json`, `configs/openclaw.json`, `configs/sandbox.json`, `configs/model_routing.json` | Prevent credential exposure and keep host/tenant-specific Zero Trust identifiers local |
| **Private runtime directories** | `.asrlab-openclaw/`, `.asrlab-docker/`, `docker-data/` | Private OpenClaw/Docker runtime state and generated gateway tokens |
| **Build, test & dependency caches** | `__pycache__/`, `*.py[cod]`, `.pytest_cache/`, `.venv/`, `venv/`, `env/`, `node_modules/`, `build/`, `dist/`, `*.egg-info/`, `.mypy_cache/`, `.ruff_cache/`, `.coverage`, `htmlcov/`, `*.tmp`, `*.temp`, `*.bak`, `*.swp` | Generated artifacts reconstructed during installation or test runs |
| **Historical binary zips** | `imports/*.zip` | Raw v0.1/v0.3 archives already ported into `orchestrator/ported/` and `tests/ported/` |

---

## 3. Runtime Data & Credentials Restored Separately

The following assets live **outside Git** and must be either backed up separately (encrypted, checksum-verified) or regenerated on a clean workstation:

| Asset / Path | Sensitivity | Restore Strategy |
| --- | --- | --- |
| `state/native_openclaw/controller.db` (+ `-wal`/`-shm`) | Internal project history | Restore from encrypted offline backup (after stopping worker/dashboard) or initialize fresh |
| `state/native_openclaw/<project>/` | Project artifacts & receipts | Restore from encrypted offline backup; regenerate per-project `gateway-token` if needed |
| `state/native_openclaw/dashboard.key` | **Secret** (`0600`) | Do not commit; auto-generated fresh on first `native_dashboard` launch |
| `~/.local/share/asrlab-openclaw/` | **Secret** (Gateway token + runtime) | Reinstall with `./scripts/05_install_openclaw.sh` and `./scripts/06_configure_openclaw.sh` |
| `configs/remote_gateway.json` and tunnel credentials | Historical host and tenant settings | Excluded from local-only restoration |
| `/srv/asrlab-data/ollama/models/` | Model blobs (~60+ GB) | Re-pull/re-stage pinned model tags from official registries or checksum-verified external archive |
| `/srv/asrlab-data/qwen4-evaluation/endurance/` | Experimental evidence (V1, V2) | Archive separately to authorized external disk with SHA-256 verification |
| `/srv/asrlab-data/qwen4-evaluation/remote-gateway/audit.jsonl` | Private access audit log (`0600`) | Rotate and archive separately; never commit to Git |
| `~/.config/systemd/user/asrlab-*.service` | User systemd units | Reinstall from `configs/systemd/*.service` (`chmod 0600`) and run `systemctl --user daemon-reload` |

---

## 4. Reproducible Fresh-Workstation Restoration Sequence

1. Clone this private Git repository to `~/ASRLab-AI-SDLC-Ubuntu`.
2. Verify OS, GPU driver, and disk reserve (`>= 15 GiB` free on `/`) and run `./scripts/01_system_dependencies.sh`.
3. Install Ollama (`./scripts/02_install_ollama.sh`), mount `/srv/asrlab-data`, and pull/stage the model tags listed in [README.md](README.md).
4. Install OpenClaw (`05`/`06` scripts) and rootless Docker sandbox (`07`–`09` scripts).
5. Install user systemd units from `configs/systemd/` and enable linger (`sudo loginctl enable-linger "$USER"`).
6. Restore any historical `state/native_openclaw/` or `/srv/asrlab-data/` experiment archives separately from encrypted backups.
7. Run the verification suite (`python3 -B -m unittest tests.test_endurance_monitor tests.test_native_endurance tests.test_native_platform`).
