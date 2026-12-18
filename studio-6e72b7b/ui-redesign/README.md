# ASRLab AI Studio

Open the isolated front-end preview at `http://127.0.0.1:19002`. Every screen displays **MOCK DATA**. The preview uses synthetic projects, roles, artifacts and telemetry. Project changes live in browser memory and reset on reload. The browser makes no platform API requests in preview mode.

If the preview process is no longer running, serve the folder from the repository root.

```sh
python3 -m http.server 19002 --bind 127.0.0.1 --directory ui-redesign
```

Use **Projects** to create or import a sample project, then **Task Queue** to submit, pause, resume or cancel. Open **Virtual Office** to select any of the eight roles from its sprite or keyboard-accessible roster. Only one simulated local model is active in the demo. **Quality & Tests** opens an independent receipt and the exact-digest review. Select **Quartz Archive Utility** to try an approval.

[Desktop overview](screenshots/01-overview.png) · [Virtual Office](screenshots/03-office.png) · [Workflow](screenshots/06-workflow.png) · [System Monitor](screenshots/10-monitor.png) · [Mobile overview](screenshots/13-mobile-overview.png)

## Isolated verification

Chrome verified all 11 navigation screens, the 390 px mobile layout, agent selection, zoom, expanded office view, mock creation and repository import, task controls, artifact preview, receipt selection, exact approval and download. The browser check observed only preview-origin and local blob requests. Thirteen screenshots are in `screenshots/`. The compatible static package is 95,880 bytes and the complete review workspace is about 1.8 MiB. Internal free space after capture was 17.35 GiB.

With the preview running, reproduce the check using the installed Node binary.

```sh
/home/matisse/.local/share/asrlab-openclaw/node/bin/node ui-redesign/check-preview.mjs
```

## Operator notes

The future connected build uses the dashboard's existing same-origin bearer-key contract. It is enabled only when served from `http://127.0.0.1:19001`. The key is entered by an operator and held in tab memory. The preview has no live connection or credential field.

The default execution choice is Autonomous. The backend owns policy validation, retry budgets, model routing, independent tests and release gates. Supervised mode displays pending human review. The interface never auto-approves a gate. It displays project-scoped snapshot proposals for the general Developer worker and keeps disposable native editing separate.

## Review, integration and rollback

The preview and compatible package are entirely under `ui-redesign/`. The live platform was outside this redesign's write and test boundary.

1. Review the preview and screenshots. Run the Chrome test with the installed Node runtime if reproducing the isolated check.
2. Run `python3 ui-redesign/build-compatible.py` to create a clean package that matches the existing allowed URLs `/`, `/style.css`, `/app.js` and `/vendor/star-office/layout.js`. The package has no backend or installer. If the reviewed package already exists, use it as-is.
3. In a separately authorized change window, preserve the current live versions of those static files. Verify the package's asset hashes, then update only the static bundle. Existing Python code, the database, OpenClaw, Ollama and Docker require no changes. Verify unlock, project selection, selected telemetry and a reviewed benign action at the existing loopback origin.
4. Restore the backed-up static files if validation fails. Reload the browser to load the restored bundle. Existing API schemas and server-owned state require no rollback.

[API mapping](API_COMPATIBILITY.md) · [Asset inventory](ASSETS_AND_LICENSES.md)
