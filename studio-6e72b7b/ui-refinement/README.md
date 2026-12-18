# ASRLab Workspace refinement

The review candidate is in `ui-refinement/dashboard/`. It keeps the original dark Workspace layout, authentication, project actions, eight role cards, resource indicators, workflow table and execution history. The earlier redesign remains outside this candidate.

| File | Change |
| --- | --- |
| `dashboard/index.html` | Keeps the two panels and table. Places the basic forms first, groups advanced settings in closed disclosures and adds office zoom and fullscreen controls. |
| `dashboard/style.css` | Constrains grid, flex and form sizing. Wraps long titles, identifiers and diagnostics. Uses a local table scrollbar when necessary and adds readable status badges. |
| `dashboard/app.js` | Preserves inputs, picker options, focus and opened workflow details across polling. Distinguishes current validation from historical attempts. Calculates VRAM occupancy from memory bytes and reports the 15 GiB disk reserve. |
| `dashboard/office.js` | Keeps the existing Canvas zones and event inputs. Uses original pixel furniture, role sprites and state-driven animation, with a static cached background and reduced-motion support. |
| `dashboard/vendor/star-office/` | The original pinned layout and license were copied unchanged. |

## Browser evidence

The paired screenshots use the same existing project from a read-only snapshot. The browser harness runs the original and refined frontend in an isolated Chrome profile. DevTools supplies the checked-in assets and real snapshot inside the browser, blocks outbound requests and rejects mutations. No key, backend listener, sample records or simulated telemetry are required. Unavailable fields remain unknown.

| View | Before | After |
| --- | --- | --- |
| 1600 × 900, 100% | [Before](screenshots/before-1600x900-100.png) | [After](screenshots/after-1600x900-100.png) |
| 1280 × 720, 125% | [Before](screenshots/before-1280x720-125.png) | [After](screenshots/after-1280x720-125.png) |
| Workflow at 1280 × 720, 125% | | [After](screenshots/after-workflow-1280x720-125.png) |

The 12 checks cover 1920 × 1080, 1600 × 900, 1366 × 768 and 1280 × 720 at 80%, 100% and 125% Chrome page zoom. The harness checks effective viewport and pixel ratio, horizontal page overflow, field and table containment, preserved drafts during polling, fullscreen and canvas zoom, separate VRAM occupancy and GPU utilization, and completed-stage status after earlier validation failures. Narrow-screen table scrolling is confined to the table region.

```sh
/home/matisse/.local/share/asrlab-openclaw/node/bin/node ui-refinement/check-layout.mjs
```

[Verification matrix](browser-verification.json) · [Chromium page zoom preference](https://chromium.googlesource.com/chromium/src/+/lkgr/chrome/browser/ui/zoom/chrome_zoom_level_prefs.cc)

## Integration and rollback

The candidate is staged. The live site on port 19001 still serves the original files. API POST calls, live authentication and project changes were outside the browser test.

1. After explicit integration approval, verify that the live hashes match [the recorded baseline](BASELINE_SHA256SUMS). If any differ, compare and rebase the refinement before replacing files.
2. Back up the four live files `index.html`, `style.css`, `app.js` and `office.js` to a new timestamped local directory. Verify the backups match the baseline. Verify the four candidate files against [the candidate hashes](CANDIDATE_SHA256SUMS).
3. Update the four static files together during the approved window, then reload the browser. The existing backend serves them at the same URLs. Verify unlock, project selection, no page overflow and current telemetry using an existing project.
4. To roll back, restore the four checksum-verified backups and reload. The backend, service configuration and project state are outside this static-file change.
