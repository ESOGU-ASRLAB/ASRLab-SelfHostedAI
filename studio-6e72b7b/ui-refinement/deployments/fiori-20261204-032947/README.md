# ASRLab Workspace Fiori deployment

The approved Fiori-inspired refinement was installed on 4 December 2026 at 03:29 Istanbul time. The installation combined the reviewed refinement assets with the Fiori preview stylesheet and atomically exchanged the static dashboard directory with a staged copy. The previous directory is preserved here as `previous-dashboard/`.

The running dashboard served the new assets at the existing loopback address. Chrome rendered the eight agent cards, health returned HTTP 200, and an unauthenticated overview request returned HTTP 401. The dashboard process ID and start time matched their pre-installation values. Verification used public read-only endpoints and left authenticated project actions outside the smoke test.

[Live verification](live-verification.json) · [Installed asset hashes](INSTALLED_SHA256SUMS) · [Previous asset hashes](PREVIOUS_SHA256SUMS)

## Rollback

From the workspace root, verify the previous files and confirm that the current live files still match this deployment. After rollback authorization, exchange the two directories atomically. The exchange retains the Fiori version in the deployment directory for inspection.

```sh
(cd dashboard && sha256sum -c ../ui-refinement/deployments/fiori-20261204-032947/INSTALLED_SHA256SUMS)
(cd ui-refinement/deployments/fiori-20261204-032947/previous-dashboard && sha256sum -c ../PREVIOUS_SHA256SUMS)
python3 -B - <<'PY'
import ctypes
from pathlib import Path

live = Path("dashboard").resolve(strict=True)
previous = Path("ui-refinement/deployments/fiori-20261204-032947/previous-dashboard").resolve(strict=True)
exchange = ctypes.CDLL(None, use_errno=True).renameat2
exchange.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
exchange.restype = ctypes.c_int
if exchange(-100, bytes(live), -100, bytes(previous), 2):
    raise OSError(ctypes.get_errno(), "Dashboard rollback failed")
PY
(cd dashboard && sha256sum -c ../ui-refinement/deployments/fiori-20261204-032947/PREVIOUS_SHA256SUMS)
```

Reload the browser and check the dashboard health endpoint.
