"""Spend the separately approved single repair turn and verify the exact output."""
import fcntl
import json
import os
import secrets
from shutil import disk_usage
import subprocess
import time

from benchmarks.model_evaluation import ReadOnlyController, existing_models
from benchmarks.model_transport import native
from generators.packages import encoded
from orchestrator.controller import Controller, digest
from orchestrator.native_mapped_trial import OVERLAY, TEST, native_result, put, reviewed_source, sandbox
from orchestrator.native_profile import NATIVE, ROOT, STATE, cli, config, explain, preflight, read
from orchestrator.pilot_sandbox import IMAGE, run_fixture
from orchestrator.runner import DIGEST, TAG, Uncertain

PROJECT = "duration-mapped-02"
STAGE = "native_single_authorized_repair"
PROFILE = NATIVE / PROJECT
PREVIOUS = NATIVE / "duration-mapped-01"
WORK = PROFILE / "workspaces/developer"
EVIDENCE = PROFILE / "evidence"
PREFIX = "asrlab-mapped-r2-"
BASELINE = "83fa1fb07f0dbd6780f78f430f61dd68349c30d25c974e715886431e5620ee6b"
FAILURE = "1197cb85d79f2b5427048ce2d762e83ff2d488074138e5497698e27bef04f5c0"
PROMPT = ("Use native read on diagnostics.txt and duration.py, then use native edit once to repair the "
          "remaining bug. The unchanged tests report an in-order interval (-1, 20) that did not raise "
          "ValueError. Each endpoint must be an integer minute within 0 through 1440 inclusive. "
          "Preserve existing successful cases and reversed-interval rejection. Do not change other files "
          "or run commands. Report what you changed and stop.")


def prepare():
    preflight(64 * 1024**2)
    if PROFILE.exists() or (os.getuid(), os.getgid()) != (1000, 1000):
        raise ValueError("The approved turn requires a fresh profile and the matisse account")
    assert read(PREVIOUS / "evidence/ACCEPTANCE.json")["state"] == "FAILED"
    proof = PREVIOUS / "DETERMINISTIC_PASS.json"
    assert digest(proof.read_bytes()) == "bb59587cf1f2adb783e07bd432051c4cd1b8a11614004839fb50e9863247bcb5"
    original = reviewed_source(PREVIOUS / "workspaces/developer/duration.py")
    failure = (PREVIOUS / "evidence/INDEPENDENT.log").read_bytes()
    assert (digest(original), digest(failure)) == (BASELINE, FAILURE)
    for directory in (STATE, NATIVE):
        with ReadOnlyController(directory / "orchestration.sqlite3").connection() as db:
            if db.execute("SELECT 1 FROM jobs WHERE status IN ('RUNNING','RECONCILIATION_REQUIRED')").fetchone():
                raise ValueError("Controller is active or awaits reconciliation")
    assert "name=rootless" in json.loads(sandbox("info", "--format", "{{json .SecurityOptions}}")[1])
    assert sandbox("image", "inspect", IMAGE, "--format", "{{.Id}}")[1].decode().strip() == IMAGE.split("@")[1]
    installed = {row["name"]: row["digest"] for row in native("/api/tags", timeout=8)["models"]}
    if installed.get(TAG) != DIGEST:
        raise ValueError("The installed model digest differs from the authorized model")
    existing_models({"tag": TAG, "manifest_sha256": DIGEST}, cold=True)
    PROFILE.mkdir(mode=0o700)
    (PROFILE / "cli-home").mkdir(mode=0o700)
    WORK.mkdir(parents=True, mode=0o700)
    put(PROFILE, "gateway-token", secrets.token_urlsafe(48).encode())
    put(WORK, "duration.py", original)
    put(WORK, "diagnostics.txt", failure.split(b"\n", 1)[1], 0o444)
    put(WORK, "AGENTS.md", b"Use native read and edit only on the authorized file.\n", 0o444)
    settings = config(PROFILE, "edit")
    defaults = settings["agents"]["defaults"]
    defaults["skipBootstrap"] = True
    defaults["sandbox"]["docker"]["containerPrefix"] = PREFIX
    entries = settings["agents"]["entries"]
    settings["agents"]["entries"] = {"developer": entries["developer"]}
    entries["developer"]["sandbox"].update(read(OVERLAY)["agents"]["entries"]["developer"]["sandbox"])
    assert settings["tools"]["exec"]["security"] == "deny" and not settings["tools"]["elevated"]["enabled"]
    put(PROFILE, "edit.json", encoded(settings))
    if cli(PROFILE, "edit", "config", "validate").returncode:
        raise ValueError("The installed CLI rejected the scoped edit configuration")
    put(EVIDENCE, "policy.json", encoded(explain(PROFILE, "edit", "developer")))
    put(EVIDENCE, "authorization.json", encoded({"reviewer": "BKANBER", "native_repair_turns": 1,
        "previous_candidate_sha256": BASELINE, "previous_test_log_sha256": FAILURE,
        "previous_interruption": "no new dispatch or attempt recorded", "test_sha256": digest(TEST)}))
    return put(EVIDENCE, "prompt.txt", PROMPT.encode())


def cleanup():
    _, output = sandbox("ps", "-a", "--filter", "name=asrlab-", "--format", "{{.Names}}")
    stopped = []
    for name in output.decode().splitlines():
        _, data = sandbox("inspect", name)
        info, = json.loads(data)
        if not any(m["Source"] == str(WORK) and m["Destination"] == "/workspace" for m in info["Mounts"]):
            continue
        cfg, host = info["Config"], info["HostConfig"]
        assert (cfg["User"], host["NetworkMode"], host["ReadonlyRootfs"], host["Privileged"]) == ("0:0", "none", True, False)
        assert host["CapDrop"] == ["ALL"] and any(x.startswith("no-new-privileges") for x in host["SecurityOpt"])
        assert (host["NanoCpus"], host["Memory"], host["MemorySwap"], host["PidsLimit"]) == (2000000000, 2**30, 2**30, 256)
        assert all(mount["Destination"].startswith("/workspace") and
                   (mount["Source"].startswith(str(PROFILE) + "/") or mount["Source"] == str(WORK))
                   for mount in info["Mounts"])
        if info["State"]["Running"]:
            sandbox("stop", "--time", "3", name)
        stopped.append(name)
    resident = native("/api/ps", timeout=8)["models"]
    if resident:
        assert [row["name"] for row in resident] == [TAG]
        native("/api/generate", {"model": TAG, "keep_alive": 0, "stream": False}, timeout=12)
    for _ in range(8):
        if not native("/api/ps", timeout=8)["models"]:
            break
        time.sleep(.5)
    else:
        raise Uncertain("Ollama did not confirm unload")
    put(EVIDENCE, "shutdown.json", encoded({"containers_stopped": stopped, "resident_models": 0,
                                             "internal_free_bytes": disk_usage(ROOT).free}))


def run():
    prompt = prepare().read_bytes()
    controller = Controller(NATIVE / "orchestration.sqlite3")
    job = f"{PROJECT}:{STAGE}"
    with controller.transaction() as db:
        db.execute("INSERT INTO projects VALUES(?,?)", (PROJECT, "Disposable duration final repair"))
        db.execute("INSERT INTO jobs VALUES(?,?,?,?,NULL)", (job, PROJECT, STAGE, "READY"))
    _, token = controller.claim(PROJECT, STAGE)
    batch = "one-authorized-repair"
    seq = controller.begin(job, token, batch)
    result = {"native_repair_turns_dispatched": 1, "prompt_sha256": digest(prompt), "prior_source_sha256": BASELINE}
    known = False
    try:
        reply = cli(PROFILE, "edit", "agent", "--local", "--agent", "developer",
                    "--session-key", f"agent:developer:{PROJECT}", "--message-file", "-", "--thinking", "off",
                    "--timeout", "140", "--json", input_bytes=prompt, timeout=155)
        put(EVIDENCE, "response.json", reply.stdout)
        put(EVIDENCE, "stderr.txt", reply.stderr)
        result.update(exit_code=reply.returncode, response_sha256=digest(reply.stdout))
        if reply.returncode:
            raise Uncertain(f"Native CLI exited {reply.returncode}")
        tools_ok, runtime = native_result("repair", json.loads(reply.stdout))
        result.update(native_tools_passed=tools_ok, runtime=runtime)
        known = True
        candidate = reviewed_source(WORK / "duration.py")
        result["source_sha256"] = digest(candidate)
        put(EVIDENCE, "reviewed-model-source.txt", candidate)
        wrapper = b"from pathlib import Path\nimport sys\nsys.path.insert(0, str(Path(__file__).parent / 'app'))\nfrom check_fixture import DurationChecks\n"
        result["tests"] = run_fixture({"duration.py": candidate, "check_fixture.py": TEST}, wrapper, None,
                                      PROJECT, EVIDENCE / "INDEPENDENT.log")
        result["state"] = "SUCCEEDED" if tools_ok and result["tests"]["exit_code"] == 0 else "FAILED"
    except (OSError, ValueError, SyntaxError, KeyError, Uncertain, subprocess.SubprocessError, KeyboardInterrupt) as error:
        result.update(error=str(error), state="FAILED" if known and not isinstance(error, Uncertain) else "RECONCILIATION_REQUIRED")
    if known:
        try:
            cleanup()
        except (OSError, ValueError, AssertionError, Uncertain, subprocess.SubprocessError) as error:
            result.update(state="RECONCILIATION_REQUIRED", cleanup_error=str(error))
    state = result["state"]
    receipt = {"SUCCEEDED": "VALID", "FAILED": "INVALID", "RECONCILIATION_REQUIRED": "UNCERTAIN"}[state]
    put(EVIDENCE, "ACCEPTANCE.json", encoded(result))
    controller.receipt(job, token, batch, seq, receipt, result,
                       payload=encoded(result) if receipt == "VALID" else None, baseline=BASELINE)
    if receipt != "UNCERTAIN":
        controller.complete(job, token, state, "Single approved repair and unchanged independent checks")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    os.umask(0o077)
    with (STATE / "model_evaluation/operator.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        run()
