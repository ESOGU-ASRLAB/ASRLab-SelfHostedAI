# ASRLAB SelfHosted AI

A Windows-first local AI chat app with a companion ASRLab Studio monitoring workspace. Chat runs against local Ollama models, while the Windows launcher keeps services on loopback.

![ASRLAB Studio local chat interface](docs/images/asrlab-chat.png)

*Local chat interface with model selection and performance controls.*

## What it includes

- **Local chat** with models available in the local Ollama installation.
- **ASRLab Studio workspace** with a virtual office, project and workflow status, role activity, and artifact previews.
- **Endurance Monitor** for reviewing available run telemetry and reports.
- **System monitoring** for CPU, memory, disk, and NVIDIA GPU/VRAM metrics when `nvidia-smi` is available.
- **Local inference services** through Ollama and an isolated OpenClaw gateway.
- **Optional Docker sandbox** scripts for building and checking the OpenClaw sandbox image.

The Windows dashboard is deliberately **read-only** for project and workflow changes. Chat requests are still sent to the local model. The launcher verifies loopback bindings; Ollama cloud features are disabled, and the OpenClaw configuration must disable external channels and tools.

## Requirements

- 64-bit Windows with PowerShell.
- Python available as `python` on `PATH`.
- The `studio-6e72b7b` source snapshot alongside the launcher. Local Ollama, Node.js, and OpenClaw runtime bundles are intentionally excluded from Git and must be provisioned separately.
- A provisioned OpenClaw configuration at `%LOCALAPPDATA%\ASRLabStudio\openclaw\openclaw.json`. The launcher validates that it uses token authentication on loopback, denies tools, and has no external channels enabled. **Do not commit this file or its token.**
- At least one Ollama model installed locally. Model weights are not included in the application source.

An NVIDIA GPU and `nvidia-smi` are optional; without them, GPU metrics are unavailable. The Docker sandbox scripts additionally require Docker Desktop running with its Linux engine.

## Start the application

From the project directory, run:

```powershell
.\Start-ASRLabWindows.ps1
```

The launcher starts or validates Ollama, starts the OpenClaw gateway when needed, and starts or checks the dashboard. It reports the dashboard address and the access-key file location. On first launch, the dashboard creates its key at:

```text
%LOCALAPPDATA%\ASRLabStudio\dashboard-windows\dashboard.key
```

Open one of these local pages:

- Workspace: `http://127.0.0.1:19001/#workspace`
- Chat: `http://127.0.0.1:19001/#chat`
- Endurance Monitor: `http://127.0.0.1:19001/#endurance`

Enter the dashboard key when prompted. Keep it private; it grants access to the local dashboard.

## Optional tools

Pull and verify the pinned local models, keeping at least 15 GiB free on the selected model drive:

```powershell
python .\Pull-ASRLabModels.py --model-store "$env:USERPROFILE\.ollama\models"
```

Build and verify the optional Docker sandbox image:

```powershell
.\Install-ASRLabDockerSandbox.ps1
```

## Network and data

- Ollama: `127.0.0.1:11434`
- OpenClaw gateway: `127.0.0.1:18789`
- Dashboard: `127.0.0.1:19001`

These services are intended for local access only. Do not expose their ports to your network. Runtime state and logs are stored locally; do not publish model weights, access keys, OpenClaw configuration, logs, crash dumps, or generated runtime data.
