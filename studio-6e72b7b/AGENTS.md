# Workspace instructions

- Verify phase checkpoints in order and record critical failures. Independent controller work may proceed while a human approval is pending.
- Obtain explicit user authorization for every sudo command, system-level change, reboot, and the approximately 25 GB model download if needed. Persist state before a reboot checkpoint.
- Preserve working drivers, existing installations, models, configuration, and OS security controls. Use official distribution sources and inspect downloaded installers before execution.
- Bind Ollama to `127.0.0.1:11434`, disable cloud inference, and allow one concurrent inference workload. Keep the exact requested Nemotron tag.
- Record executed commands, exit codes, versions, and measured results. Review model-generated Python before executing it and use independent tests. Keep credentials out of logs, reports, and Git.
- Keep Git local. Phase 04 adds the normal-user OpenClaw installation and a token-authenticated, loopback-only Gateway with the exact Nemotron model. Use raw Gateway inference for testing. Keep tool execution, agents with specialist roles, background automation, and external channels disabled in Phase 04.
- Docker and agentic code execution require a separately authorized Phase 05. OpenClaw starts manually and stores the live configuration and backups under the private user data directory.
- Run pilot work through the trusted Python controller. Keep its SQLite database, receipts, approval records and role policy outside agent-writable mounts. Keep all agent roles on the pinned local model, with a single active controller job and independent artifact verification.
- Preserve failed and original outputs. Use fresh batch requests at the verified 16,384-token context. Stop scheduling after an uncertain execution until reconciliation records evidence it ended. Keep four persistent calls per batch, including at most one targeted repair.
- Require a human reviewer to approve the exact artifact revision and SHA-256. Keep architecture, implementation and production gates separate. Leave the live Gateway inference-only and use synthetic data for pilot work.
- Keep at least 15 GiB of internal disk free for active components. Use the external disk for specifically authorized checksum-verified archives.
