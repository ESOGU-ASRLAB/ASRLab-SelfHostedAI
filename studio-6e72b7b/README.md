# ASRLab Studio — Autonomous Local Multi-Agent AI-SDLC Platform

ASRLab Studio is a fully local, offline-capable autonomous multi-agent software engineering platform built for Ubuntu workstations with NVIDIA GPUs. It pairs a deterministic Python workflow controller, single-concurrency local Ollama LLM inference, OpenClaw role profiles, rootless Docker verification sandboxes, and a unified **Workspace + Endurance Monitor** web interface with an animated Virtual Office.

> **Backup scope notice:** This Git repository is a **source-code, contract, template, test, and approved documentation backup**. It intentionally excludes AI model weights, live SQLite databases, runtime state, private audit logs, and all credentials. See [BACKUP_MANIFEST.md](BACKUP_MANIFEST.md) for the exact inclusion/exclusion boundary and separate encrypted backup procedures.

---

## 1. Architecture

| Layer | Component | Key Paths | Binding / Scope |
| --- | --- | --- | --- |
| **Local Inference** | Ollama runtime (`OLLAMA_NO_CLOUD=1`, single concurrency) | `configs/ollama.service`, `configs/model_candidates.json`, `configs/model_timeouts.json` | `127.0.0.1:11434` (loopback only) |
| **Agent Gateway** | OpenClaw normal-user runtime & 8 role definitions | `agents/`, `contracts/roles.json`, `configs/openclaw.example.json` | `ws://127.0.0.1:18789` (loopback, token-authenticated) |
| **SDLC Controller & Worker** | Deterministic SQLite state machine, SHA-256 handoffs, adaptive QA freezing, bounded autonomous repairs | `orchestrator/controller.py`, `orchestrator/native_worker.py`, `orchestrator/native_policy.py`, `orchestrator/native_profile.py` | Local SQLite (`state/native_openclaw/controller.db`, gitignored) |
| **Verification Sandbox** | Rootless Docker non-root isolated test execution | `configs/sandbox.example.json`, `orchestrator/pilot_sandbox.py`, `scripts/07_install_docker.sh`–`09_configure_sandbox.sh` | Local rootless Docker user daemon (`--network=none`) |
| **Unified Studio UI** | Enterprise dark dashboard: **Workspace** (`/#workspace` + animated Virtual Office) and **Endurance Monitor** (`/#endurance`) | `orchestrator/native_dashboard.py`, `orchestrator/endurance_monitor.py`, `dashboard/` | `http://127.0.0.1:19001` (loopback, `Bearer <dashboard.key>`) |
| **24-Hour Endurance Harness** | Continuous unattended workload scheduler, thermal/disk safety gates, telemetry & automated reports | `orchestrator/native_endurance.py`, `configs/endurance_24h_workloads.json` | User systemd service (`asrlab-endurance-24h.service`) |

### Eight Logical SDLC Roles

Defined in [contracts/roles.json](contracts/roles.json) and `agents/<role>/`:

1. **Main Orchestrator** (`main`) — Deterministic controller-driven stage handoff (or optional LLM-assisted planning).
2. **Requirements Engineer** (`requirements`) — Produces validated structured requirements contracts.
3. **Software Architect** (`architect`) — Produces architecture, schema, API, and verification specifications.
4. **Software Developer** (`developer`) — Implements bounded source proposals or authorized disposable edit sessions.
5. **QA Engineer** (`qa`) — Freezes independent pre-Developer acceptance tests (adaptive output token budgets on truncation) and validates builds.
6. **Security Reviewer** (`security`) — Defensive static and policy review of project artifacts.
7. **DevOps Engineer** (`devops`) — Deterministic packaging and candidate bundle verification.
8. **Technical Writer** (`documentation`) — Evidence-driven documentation synchronized with verified modules and interfaces.

---

## 2. Hardware & Ubuntu Requirements

### Reference Workstation Baseline
- **CPU:** Intel Core i7-14700F (20 cores / 28 threads) or comparable x86-64 multi-core CPU
- **System RAM:** 32 GB minimum (for 30B–35B Q4 MoE hybrid CPU/GPU offload)
- **GPU:** NVIDIA RTX 4060 (8 GB VRAM) or higher with CUDA support
- **Storage:**
  - Internal NVMe root volume (`/`) maintaining **at least 15 GiB free reserve at all times** (enforced by controller `preflight()`)
  - Dedicated local ext4 model & endurance storage partition (e.g. `/srv/asrlab-data`, 200+ GiB recommended; reference host uses 630 GiB)

### Operating System Requirements
- **OS:** Ubuntu 22.04.5 LTS (native x86-64, systemd PID 1)
- **NVIDIA Driver:** Official Ubuntu `nvidia-driver-580-open` (or current compatible CUDA driver verified via `nvidia-smi`)
- **Python:** Python 3.10+ (`python3`, `sqlite3`, `venv`)
- **Systemd Linger:** Enabled for the operator user (`sudo loginctl enable-linger "$USER"`) so user services persist across logouts

---

## 3. Dependency Installation

Run the system prerequisites script (inspect before running):

```bash
./scripts/01_system_dependencies.sh
```

The controller, worker, and local dashboard use the Python 3.10+ standard library. See [.env.example](.env.example) for the runtime settings.

---

## 4. Ollama Installation & Supported Models (No Weights in Git)

Install and verify the loopback-only Ollama service (reference runtime: **Ollama 0.40.21**, bound strictly to `127.0.0.1:11434`, cloud inference disabled, single concurrent request):

```bash
./scripts/02_install_ollama.sh --verify
```

For dedicated model storage under `/srv/asrlab-data/ollama/models`, see [scripts/22_create_asrlab_data_partition.sh](scripts/22_create_asrlab_data_partition.sh) through [scripts/27_verify_asrlab_storage_services.sh](scripts/27_verify_asrlab_storage_services.sh) and [configs/systemd/asrlab-ollama-storage-check](configs/systemd/asrlab-ollama-storage-check).

### Supported Local Models

Model weights are **never stored in Git**. Download or stage them locally on the target workstation:

| Model Tag | Role / Purpose | Approximate Size | Verified Context | Download / Staging Command |
| --- | --- | ---: | ---: | --- |
| `qwen4:35b-a3b-q4_K_M` | Primary autonomous SDLC & 24-hour endurance model (GGUF Q4_K_M from `Qwen/Qwen4-35B-A3B`) | ~22 GB | 16,384 | Stage verified official GGUF via `./scripts/28_stage_qwen4_registry.py` and `./scripts/30_enable_qwen4_ollama.sh` (or `ollama pull` when available in your registry) |
| `nemotron-3.5-lightning:30b-a3b-q4_K_M` | Baseline Phase 03/04 model | ~25 GB | 16,384 | `./scripts/03_download_nemotron.sh` (verify with `--verify`) |
| `qwen2.5-coder:14b` | Retry/fallback specialist coding model | ~9.0 GB | 16,384 | `ollama pull qwen2.5-coder:14b` |
| `qwen2.5-coder:7b` | Lightweight fast local coding candidate | ~4.7 GB | 16,384 | `ollama pull qwen2.5-coder:7b` |

Timeout policies and adaptive QA token budgets are defined in [configs/model_timeouts.json](configs/model_timeouts.json) and model manifest digests in [configs/model_candidates.json](configs/model_candidates.json).

---

## 5. OpenClaw & Rootless Docker Sandbox Setup

Install the normal-user OpenClaw runtime under `~/.local/share/asrlab-openclaw` (outside the Git tree):

```bash
./scripts/05_install_openclaw.sh --verify
./scripts/06_configure_openclaw.sh --start
./scripts/06_configure_openclaw.sh --cli gateway health
```

The live OpenClaw Gateway runs at `ws://127.0.0.1:18789` with locally generated token authentication, disabled external channels, and loopback-only binding. Template: [configs/openclaw.example.json](configs/openclaw.example.json).

For rootless Docker sandbox execution (isolated non-root verification containers with `--network=none`):

```bash
./scripts/07_install_docker.sh
./scripts/08_build_sandbox.sh
./scripts/09_configure_sandbox.sh
./scripts/10_verify_infrastructure.sh
```

Template: [configs/sandbox.example.json](configs/sandbox.example.json).

---

## 6. Running Workspace, Endurance Monitor & Systemd Services

### Local Startup (Manual)

```bash
# Start native SDLC worker
python3 -B -m orchestrator.native_worker serve

# Start unified ASRLab Studio dashboard on http://127.0.0.1:19001
# (generates state/native_openclaw/dashboard.key with mode 0600 on first launch)
python3 -B -m orchestrator.native_dashboard --port 19001
```

Open **`http://127.0.0.1:19001/#workspace`** (Engineering Workspace + Virtual Office) or **`http://127.0.0.1:19001/#endurance`** (Endurance Monitor) and unlock with the local key stored in `state/native_openclaw/dashboard.key`.

### Controller & Endurance CLI Commands

```bash
# Inspect synthetic pilot controller state
python3 -m orchestrator status
python3 -m orchestrator audit --receipts

# Inspect active or historical 24-hour endurance runs
python3 -B -m orchestrator.native_endurance status
```

### Persistent User Systemd Services

All user service templates live in `configs/systemd/`:

| Unit File | Purpose |
| --- | --- |
| `configs/systemd/asrlab-docker-rootless.service` | Rootless Docker user daemon |
| `configs/systemd/asrlab-openclaw-phase04.service` | Loopback OpenClaw Gateway (`127.0.0.1:18789`) |
| `configs/systemd/asrlab-native-worker.service` | Autonomous SDLC worker daemon |
| `configs/systemd/asrlab-native-dashboard.service` | Unified local dashboard (`127.0.0.1:19001`) |
| `configs/systemd/asrlab-endurance-24h.service` | Scheduled 24-hour endurance harness template |

Install and enable the core user services:

```bash
mkdir -p ~/.config/systemd/user
install -m 0600 configs/systemd/asrlab-docker-rootless.service ~/.config/systemd/user/
install -m 0600 configs/systemd/asrlab-openclaw-phase04.service ~/.config/systemd/user/
install -m 0600 configs/systemd/asrlab-native-worker.service ~/.config/systemd/user/
install -m 0600 configs/systemd/asrlab-native-dashboard.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now \
  asrlab-docker-rootless.service \
  asrlab-openclaw-phase04.service \
  asrlab-native-worker.service \
  asrlab-native-dashboard.service
```

---

## 7. Archived Cloudflare Remote Access Proof of Concept

The Cloudflare deployment successfully demonstrated read-only access to Workspace and Endurance Monitor. The application gateway was decommissioned to restore local-only operation pending institutional authorization. The implementation, security tests, and deployment evidence are indexed in the [proof-of-concept archive](archive/cloudflare_poc/README.md).

---

## 8. Security Configuration Requirements

- **Loopback-only runtime surfaces:** Ollama (`127.0.0.1:11434`), OpenClaw (`127.0.0.1:18789`), and the local dashboard (`127.0.0.1:19001`) bind exclusively to loopback. Never expose Ollama, OpenClaw, or Docker sockets externally.
- **No cloud inference fallback:** Keep `OLLAMA_NO_CLOUD=1` and single-concurrency (`OLLAMA_NUM_PARALLEL=1`).
- **Disk safety reserve:** Preserve at least `15 GiB` free on `/`; store models, endurance telemetry, and audit logs on `/srv/asrlab-data`.
- **Credential hygiene:** Never commit `.env`, `dashboard.key`, OpenClaw tokens, `configs/remote_gateway.json`, `cloudflared` tunnel tokens, SQLite databases, or audit logs.

---

## 9. Test Execution Instructions

Run the automated test suites (no external network required):

```bash
# Endurance Monitor & 24-hour endurance harness tests
python3 -B -m unittest tests.test_endurance_monitor tests.test_native_endurance -v

# Native platform, controller, policy, and sandbox tests
python3 -B -m unittest tests.test_native_platform tests.test_linux_controller tests.test_downstream tests.test_sandbox_policy -v

# Ported queue & architecture tests
python3 -B -m unittest discover -s tests/ported -v
```

---

## 10. Backup & Restoration Procedures

**GitHub is a source-code backup only.** It does **not** replace encrypted backups of runtime databases, credentials, model weights, or experimental evidence.

- Full inventory of included vs. excluded files and separately restored runtime assets: **[BACKUP_MANIFEST.md](BACKUP_MANIFEST.md)**
- **Restore source on a new Ubuntu workstation:**
  1. Clone the private repository and verify commit integrity (`git fsck`, `git status`).
  2. Install Ubuntu dependencies (`./scripts/01_system_dependencies.sh`).
  3. Install Ollama, configure `/srv/asrlab-data`, and pull/stage the pinned models listed in Section 4.
  4. Install OpenClaw (`05`/`06` scripts) and rootless Docker (`07`–`09` scripts).
  5. Restore runtime SQLite databases (`state/native_openclaw/controller.db`) and experimental evidence (`/srv/asrlab-data/qwen4-evaluation/`) from your **separate encrypted offline/external backup** (if migrating history), or initialize a clean runtime directory.
  6. Recreate local secrets. The dashboard generates `dashboard.key` on start and `06_configure_openclaw.sh` creates the OpenClaw token.
  7. Install and start user systemd services and run the test suite in Section 9.

---

## 11. Reports, Governance & Known Limitations

- **Workspace rules & constraints:** [AGENTS.md](AGENTS.md)
- **Key verified reports:** [Phase 00 System](reports/PHASE_00_SYSTEM_REPORT.md) · [Phase 02 Ollama](reports/PHASE_02_OLLAMA_REPORT.md) · [Phase 03 Nemotron](reports/PHASE_03_NEMOTRON_REPORT.md) · [Phase 04 OpenClaw](reports/PHASE_04_OPENCLAW_REPORT.md) · [Phase 05 Sandbox](reports/PHASE_05_SANDBOX_REPORT.md) · [Qwen4 Evaluation](reports/QWEN4_LOCAL_EVALUATION.md) · [Qwen4 First Autonomous SDLC Success](reports/QWEN4_SDLC_01_SUCCESS_REPORT.md) · [Operator Guide](reports/OPERATOR_GUIDE.md)

### Known Limitations
- **Local access:** Project creation, workflow control, and human approval require access to `http://127.0.0.1:19001` and the local dashboard key.
- **Single-concurrency inference:** Ollama is pinned to one active inference job at a time to protect VRAM/RAM stability on an 8 GB VRAM GPU.
- **Separate secret & evidence backups required:** Live SQLite databases, endurance telemetry archives, audit logs, and credentials are excluded from Git and must be backed up independently with encryption.
