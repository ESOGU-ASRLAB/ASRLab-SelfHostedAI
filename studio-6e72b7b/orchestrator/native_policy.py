"""Policy-controlled automatic stage verification and specialist cross-review.

Provides deterministic validators for every SDLC stage plus optional bounded
single-call specialist cross-review for semantic stages (requirements, architect).
Never fabricates passing results, never simulates human reviewers, and preserves
mandatory human boundaries for deployment, external publication, credentials,
privilege escalation, destructive actions, and security policy changes.
"""
import ast
import json
import re
import sys
from io import BytesIO
from zipfile import ZipFile

from benchmarks.model_transport import native
from generators.packages import encoded
from orchestrator.controller import digest
from orchestrator.native_platform import PRIVATE_TEXT
from orchestrator.native_profile import ROOT
from orchestrator.pilot_sandbox import run_fixture

EXECUTION_MODES = ("supervised", "autonomous")
DEFAULT_TOOL_FREE_TIMEOUTS = {
    "nemotron-3.5-lightning:30b-a3b-q4_K_M": {"total_seconds": 300, "inactivity_seconds": 90},
    "qwen2.5-coder:7b": {"total_seconds": 300, "inactivity_seconds": 90},
    "qwen2.5-coder:14b": {"total_seconds": 600, "inactivity_seconds": 120},
    "default": {"total_seconds": 300, "inactivity_seconds": 90},
}
DEFAULT_ROLE_OUTPUT_BUDGETS = {
    "main": 2048,
    "requirements": 4096,
    "architect": 4096,
    "developer": 6144,
    "qa": 4096,
    "qa_test_spec": 4096,
    "security": 2048,
    "devops": 4096,
    "documentation": 4096,
    "default": 4096,
}


def _load_timeout_config():
    cfg_path = ROOT / "configs/model_timeouts.json"
    if cfg_path.is_file():
        try:
            return json.loads(cfg_path.read_bytes())
        except (OSError, ValueError, TypeError):
            pass
    return {}


def model_timeout_policy(model, role=None):
    """Return configurable bounded timeouts and role-specific output token budget for a local model."""
    loaded = _load_timeout_config()
    table = loaded.get("tool_free_timeouts") if isinstance(loaded.get("tool_free_timeouts"), dict) else DEFAULT_TOOL_FREE_TIMEOUTS
    budgets = loaded.get("role_output_budgets") if isinstance(loaded.get("role_output_budgets"), dict) else DEFAULT_ROLE_OUTPUT_BUDGETS
    context_window = max(4096, int(loaded.get("context_window_tokens", 16384)))
    margin = int(loaded.get("cross_review_margin_seconds", 30))
    entry = table.get(model) or table.get("default") or DEFAULT_TOOL_FREE_TIMEOUTS["default"]
    base_total = max(60, min(1800, int(entry.get("total_seconds", 300))))
    inactivity = max(30, min(base_total, int(entry.get("inactivity_seconds", 90))))
    role_key = role or "default"
    output_tokens = max(1024, min(8192, int(budgets.get(role_key, budgets.get("default", 4096)))))
    # Scale absolute execution limit when a specific role requests > 2048 output tokens, keeping bounded ceilings.
    scale = 1.0 if (role is None or output_tokens <= 2048) else min(1.5, 1.0 + 0.25 * ((output_tokens - 2048) / 2048.0))
    total = min(1200, int(round(base_total * scale)))
    return {
        "model": model,
        "role": role_key,
        "context_window_tokens": context_window,
        "output_token_budget": output_tokens,
        "total_seconds": total,
        "inactivity_seconds": inactivity,
        "transport_timeout_seconds": min(total + 15, inactivity + 20),
        "cross_review_timeout_seconds": min(total, max(90, inactivity + margin)),
    }


def validate_context_budget(prompt_text, output_budget, context_window=16384, min_output=1024):
    """Estimate prompt tokens and validate prompt + output budget against context window."""
    est_prompt = max(1, (len(prompt_text) // 3) + 256)
    available = context_window - est_prompt
    if available < min_output:
        raise ValueError(
            f"Prompt (~{est_prompt} tokens) leaves only {available} tokens in {context_window}-token context window"
        )
    effective_output = min(output_budget, available)
    return {
        "context_window_tokens": context_window,
        "estimated_prompt_tokens": est_prompt,
        "requested_output_tokens": output_budget,
        "effective_output_tokens": effective_output,
        "remaining_headroom_tokens": context_window - (est_prompt + effective_output),
    }


def compute_adaptive_qa_budget(
    model,
    prompt_text,
    *,
    previous_truncated=False,
    previous_actual_prompt_tokens=None,
    previous_output_tokens=None,
    observed_tokens_per_sec=None,
    resources=None,
):
    """Compute bounded initial or adaptive retry output budget for pre-Developer QA specs.

    Preserves the fixed context window (never silently increases num_ctx), accounts for
    prompt size, reserved headroom, MAX_SOURCE file-size limit, available RAM/VRAM,
    observed throughput, and timeout ceilings, and returns full machine-readable evidence.
    """
    loaded = _load_timeout_config()
    policy = model_timeout_policy(model, role="qa_test_spec")
    adaptive = loaded.get("adaptive_qa_budgets") if isinstance(loaded.get("adaptive_qa_budgets"), dict) else {}
    context_window = policy["context_window_tokens"]
    min_prompt_reserve = max(512, int(loaded.get("min_prompt_reserve_tokens", 1024)))
    safety_margin = max(256, int(adaptive.get("context_safety_margin_tokens", 512)))
    initial_budget = max(1024, min(8192, int(adaptive.get("initial_output_tokens", policy["output_token_budget"]))))
    retry_min = max(initial_budget, min(8192, int(adaptive.get("retry_min_output_tokens", 6144))))
    retry_max = max(retry_min, min(8192, int(adaptive.get("retry_max_output_tokens", 8192))))
    max_source_bytes = max(8192, int(adaptive.get("max_source_bytes", 32768)))
    bytes_per_token = max(2.5, float(adaptive.get("estimated_bytes_per_token", 4.2)))
    min_free_ram_gib = float(adaptive.get("min_free_ram_gib_for_escalation", 4.0))
    min_free_vram_gib = float(adaptive.get("min_free_vram_gib_for_escalation", 0.25))
    timeout_headroom_factor = max(1.1, float(adaptive.get("timeout_headroom_factor", 1.35)))
    min_retry_total = max(policy["total_seconds"], int(adaptive.get("min_retry_total_seconds", 375)))
    max_retry_total = max(min_retry_total, int(adaptive.get("max_retry_total_seconds", 900)))

    est_prompt = max(1, (len(prompt_text) // 3) + 256)
    prompt_bound = max(est_prompt, int(previous_actual_prompt_tokens or 0))
    reserved_headroom = max(min_prompt_reserve, safety_margin)
    context_cap = max(1024, context_window - prompt_bound - reserved_headroom)
    # Reserve 1 KiB for JSON wrapper keys ("summary", "test_file") and JSON string escaping.
    source_size_cap = max(1024, int((max_source_bytes - 1024) / bytes_per_token))

    res = resources if isinstance(resources, dict) else {}
    ram_avail_bytes = res.get("ram_available_bytes")
    ram_avail_gib = round(ram_avail_bytes / (1024**3), 2) if isinstance(ram_avail_bytes, (int, float)) else None
    vram_used = res.get("vram_used_bytes")
    vram_total = res.get("vram_total_bytes")
    vram_free_gib = (
        round(max(0, vram_total - vram_used) / (1024**3), 2)
        if isinstance(vram_used, (int, float)) and isinstance(vram_total, (int, float)) and vram_total > 0
        else None
    )

    constraints_applied = []
    if not previous_truncated:
        budget = validate_context_budget(prompt_text, initial_budget, context_window=context_window)
        return {
            "model": model,
            "role": "qa_test_spec",
            "escalated": False,
            "escalation_reason": "initial_attempt_default",
            "initial_budget_tokens": initial_budget,
            "requested_output_tokens": initial_budget,
            "effective_output_tokens": budget["effective_output_tokens"],
            "context_window_tokens": context_window,
            "estimated_prompt_tokens": est_prompt,
            "previous_actual_prompt_tokens": previous_actual_prompt_tokens,
            "previous_output_tokens": previous_output_tokens,
            "reserved_headroom_tokens": reserved_headroom,
            "context_cap_tokens": context_cap,
            "source_size_cap_tokens": source_size_cap,
            "observed_tokens_per_sec": observed_tokens_per_sec,
            "ram_available_gib": ram_avail_gib,
            "vram_free_gib": vram_free_gib,
            "total_seconds": policy["total_seconds"],
            "inactivity_seconds": policy["inactivity_seconds"],
            "transport_timeout_seconds": policy["transport_timeout_seconds"],
            "constraints_applied": constraints_applied,
            "context_budget": budget,
        }

    # Verified output truncation on previous attempt: compute safe bounded retry escalation.
    target = retry_max
    if context_cap < target:
        target = context_cap
        constraints_applied.append(f"context_window_cap({context_cap})")
    if source_size_cap < target:
        target = source_size_cap
        constraints_applied.append(f"max_source_bytes_cap({source_size_cap})")

    if ram_avail_gib is not None and ram_avail_gib < min_free_ram_gib:
        target = min(target, initial_budget)
        constraints_applied.append(f"low_ram_guard({ram_avail_gib}GiB<{min_free_ram_gib}GiB)")
    elif vram_free_gib is not None and vram_free_gib < min_free_vram_gib:
        target = min(target, retry_min)
        constraints_applied.append(f"tight_vram_guard({vram_free_gib}GiB<{min_free_vram_gib}GiB)")

    # Align downwards to a clean 256-token multiple while keeping at least initial_budget.
    target = max(initial_budget, (int(target) // 256) * 256)

    # Validate against observed model throughput and absolute timeout ceiling.
    retry_total = min_retry_total
    if isinstance(observed_tokens_per_sec, (int, float)) and observed_tokens_per_sec > 0.5:
        est_gen_sec = (target / float(observed_tokens_per_sec)) * timeout_headroom_factor + 35.0
        if est_gen_sec > max_retry_total:
            feasible_tokens = int(((max_retry_total - 45.0) * float(observed_tokens_per_sec)) / timeout_headroom_factor)
            clamped = max(initial_budget, (feasible_tokens // 256) * 256)
            if clamped < target:
                target = clamped
                constraints_applied.append(f"throughput_timeout_cap({target}tok@{round(observed_tokens_per_sec, 1)}tok/s)")
            retry_total = max_retry_total
        else:
            retry_total = max(min_retry_total, min(max_retry_total, int(round(est_gen_sec))))
    else:
        # Without measured throughput, scale conservatively using model's base timeout policy.
        scale = min(1.5, float(target) / float(initial_budget))
        retry_total = max(min_retry_total, min(max_retry_total, int(round(policy["total_seconds"] * scale))))

    budget = validate_context_budget(prompt_text, target, context_window=context_window)
    escalated = budget["effective_output_tokens"] > initial_budget
    return {
        "model": model,
        "role": "qa_test_spec",
        "escalated": escalated,
        "escalation_reason": (
            f"verified_truncation_done_reason_length({previous_output_tokens or initial_budget}->{budget['effective_output_tokens']})"
            if escalated else "truncation_escalation_capped_by_safety_constraints"
        ),
        "initial_budget_tokens": initial_budget,
        "requested_output_tokens": target,
        "effective_output_tokens": budget["effective_output_tokens"],
        "context_window_tokens": context_window,
        "estimated_prompt_tokens": est_prompt,
        "previous_actual_prompt_tokens": previous_actual_prompt_tokens,
        "previous_output_tokens": previous_output_tokens,
        "reserved_headroom_tokens": reserved_headroom,
        "context_cap_tokens": context_cap,
        "source_size_cap_tokens": source_size_cap,
        "observed_tokens_per_sec": round(float(observed_tokens_per_sec), 2) if isinstance(observed_tokens_per_sec, (int, float)) else None,
        "ram_available_gib": ram_avail_gib,
        "vram_free_gib": vram_free_gib,
        "total_seconds": retry_total,
        "inactivity_seconds": policy["inactivity_seconds"],
        "transport_timeout_seconds": min(retry_total + 15, policy["inactivity_seconds"] + 20),
        "constraints_applied": constraints_applied,
        "context_budget": budget,
    }


def detect_truncation(text, done_reason=None):
    """Explicitly detect incomplete or truncated model output."""
    reasons = []
    if done_reason == "length":
        reasons.append("Model hit output token budget limit (done_reason='length')")
    stripped = (text or "").rstrip()
    if stripped.count("```") % 2 != 0:
        reasons.append("Response contains an unclosed Markdown code fence (```)")
    return {"truncated": bool(reasons), "done_reason": done_reason, "reasons": reasons}

HUMAN_BOUNDARY_PATTERNS = (
    ("production_deployment", re.compile(r"\b(deploy(?:ed|ment)?\s+to\s+prod(?:uction)?|push\s+to\s+production|kubectl\s+apply|terraform\s+apply|helm\s+upgrade)\b", re.I)),
    ("external_publication", re.compile(r"\b(publish\s+to\s+(?:pypi|npm|docker\s*hub|public)|expose\s+publicly|0\.0\.0\.0:\d+|public\s+domain|cloudflare\s+tunnel)\b", re.I)),
    ("privilege_escalation", re.compile(r"\b(sudo\s+|chmod\s+\+s|setuid|privileged\s*:\s*true|cap_add|user\s*:\s*[\"']?root)\b", re.I)),
    ("destructive_operation", re.compile(r"\b(rm\s+-rf\s+/|mkfs\.|dd\s+if=|drop\s+database|shred\s+-)\b", re.I)),
)

FORBIDDEN_IMPORTS = {
    "socket", "urllib", "http", "ftplib", "smtplib", "telnetlib", "xmlrpc",
    "subprocess", "requests", "httpx", "aiohttp", "paramiko", "ctypes", "pickle",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "os.system", "os.popen"}
STOPWORDS = {
    "about", "acceptance", "after", "agent", "allow", "also", "application", "based", "build",
    "check", "code", "complete", "create", "criteria", "data", "default", "description", "develop",
    "each", "error", "expected", "file", "files", "from", "function", "generate", "have",
    "implement", "include", "input", "into", "list", "local", "module", "must", "need", "offline",
    "only", "output", "project", "pure", "python", "readme", "report", "requirement", "requirements",
    "return", "section", "should", "small", "standard", "library", "summary", "system", "tests",
    "that", "their", "them", "this", "unit", "using", "valid", "value", "values", "verified",
    "verify", "with", "write",
}


def _keywords(text, limit=16):
    counts = {}
    order = {}
    for idx, w in enumerate(re.findall(r"[a-z][a-z0-9_]{3,}", text.lower())):
        if w in STOPWORDS:
            continue
        counts[w] = counts.get(w, 0) + 1
        order.setdefault(w, idx)
    ranked = sorted(counts, key=lambda w: (-counts[w], order[w]))
    return ranked[:limit]


def _concept_present(keyword, lower_text):
    if keyword in lower_text:
        return True
    stem = keyword[:5] if len(keyword) >= 6 else keyword
    return bool(re.search(r"\b" + re.escape(stem), lower_text))


def _check_human_boundaries(text):
    hits = []
    for label, pattern in HUMAN_BOUNDARY_PATTERNS:
        if pattern.search(text):
            hits.append(label)
    if PRIVATE_TEXT.search(text.encode(errors="ignore")):
        hits.append("credential_material")
    return hits


def _static_python_audit(files):
    syntax_errors = []
    security_findings = []
    symbols = {}
    for name, raw in sorted(files.items()):
        if PRIVATE_TEXT.search(raw):
            security_findings.append(f"{name}: matches credential/secret pattern")
        if not name.endswith(".py"):
            continue
        try:
            tree = ast.parse(raw.decode("utf-8"), filename=name)
        except (UnicodeDecodeError, SyntaxError) as err:
            syntax_errors.append(f"{name}: {err}")
            continue
        exported = [
            node.name for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
            and not node.name.startswith("_")
        ]
        symbols[name] = exported
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if top in FORBIDDEN_IMPORTS:
                        security_findings.append(f"{name}: disallowed import '{alias.name}' for offline local app")
            elif isinstance(node, ast.ImportFrom) and node.module:
                top = node.module.split(".")[0]
                if top in FORBIDDEN_IMPORTS:
                    security_findings.append(f"{name}: disallowed import from '{node.module}' for offline local app")
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                    security_findings.append(f"{name}: disallowed dynamic execution call '{node.func.id}()'")
                elif isinstance(node.func, ast.Attribute) and isinstance(node.func.value, ast.Name):
                    dotted = f"{node.func.value.id}.{node.func.attr}"
                    if dotted in FORBIDDEN_CALLS:
                        security_findings.append(f"{name}: disallowed host execution call '{dotted}()'")
                    if node.func.value.id == "yaml" and node.func.attr == "load":
                        security_findings.append(f"{name}: unsafe yaml.load() call")
    return {"syntax_errors": syntax_errors, "security_findings": security_findings, "symbols": symbols}


def validate_requirements(brief_text, summary):
    checks = []
    diagnostics = []
    boundaries = _check_human_boundaries(summary)
    if boundaries:
        return _policy_blocked("requirements", boundaries,
                               f"Requires human approval due to boundary trigger: {', '.join(boundaries)}")

    numbered = re.findall(r"(?m)^\s*(?:#{1,4}\s*\d+[\.\)]|\d+[\.\)]|-\s*\*\*(?:REQ|FR|NFR)[-\s]*\d+|(?:REQ|FR|NFR)[-\s]*\d+)", summary)
    ok_count = len(numbered) >= 3 and len(summary.strip()) >= 250
    checks.append({"name": "completeness_numbered_requirements", "passed": ok_count,
                   "detail": f"Found {len(numbered)} numbered requirement items ({len(summary)} chars)"})
    if not ok_count:
        diagnostics.append("Provide at least 3 clearly numbered requirements (>= 250 chars total).")

    brief_kw = _keywords(brief_text, limit=12)
    lower = summary.lower()
    matched = [kw for kw in brief_kw if _concept_present(kw, lower)]
    ratio = (len(matched) / len(brief_kw)) if brief_kw else 1.0
    ok_trace = ratio >= 0.5
    checks.append({"name": "scope_traceability_to_brief", "passed": ok_trace,
                   "detail": f"Matched {len(matched)}/{len(brief_kw)} core brief terms ({ratio:.0%})"})
    if not ok_trace:
        missing = [kw for kw in brief_kw if not _concept_present(kw, lower)][:6]
        diagnostics.append(f"Address missing brief scope concepts: {', '.join(missing)}.")

    criteria_hits = re.findall(r"(?i)(acceptance\s+criteria|measurable|verify|verif(?:ied|iable)|testable|must\s+|shall\s+|raise\s+\w*error|exit\s+code|return\s+)", summary)
    ok_criteria = len(criteria_hits) >= 4
    checks.append({"name": "measurable_acceptance_criteria", "passed": ok_criteria,
                   "detail": f"Detected {len(criteria_hits)} testable/measurable criteria markers"})
    if not ok_criteria:
        diagnostics.append("Include explicit, measurable Acceptance Criteria (concrete inputs, outputs, and error behavior) for each requirement.")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "requirements",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_architect(requirements_summary, summary, done_reason=None):
    checks = []
    diagnostics = []
    boundaries = _check_human_boundaries(summary)
    if boundaries:
        return _policy_blocked("architect", boundaries,
                               f"Architecture touches human-only boundary: {', '.join(boundaries)}")

    trunc = detect_truncation(summary, done_reason=done_reason)
    ok_trunc = not trunc["truncated"]
    checks.append({"name": "response_not_truncated", "passed": ok_trunc,
                   "detail": "Complete response (not truncated)" if ok_trunc else "; ".join(trunc["reasons"])})
    if not ok_trunc:
        diagnostics.extend(trunc["reasons"])

    ok_len = len(summary.strip()) >= 250
    checks.append({"name": "architecture_completeness", "passed": ok_len, "detail": f"{len(summary)} chars"})
    if not ok_len:
        diagnostics.append("Provide a complete architecture document (>= 250 chars).")

    req_kw = _keywords(requirements_summary, limit=12)
    lower = summary.lower()
    matched = [kw for kw in req_kw if _concept_present(kw, lower)]
    ratio = (len(matched) / len(req_kw)) if req_kw else 1.0
    ok_cons = ratio >= 0.45
    checks.append({"name": "requirements_consistency", "passed": ok_cons,
                   "detail": f"Matched {len(matched)}/{len(req_kw)} requirements concepts ({ratio:.0%})"})
    if not ok_cons:
        missing = [kw for kw in req_kw if not _concept_present(kw, lower)][:6]
        diagnostics.append(f"Align architecture with requirements topics: {', '.join(missing)}.")

    py_modules = re.findall(r"\b[a-z][a-z0-9_]*\.py\b", summary)
    signatures = re.findall(r"(?:\bdef\s+[a-zA-Z_]\w*\s*\(|\bclass\s+[A-Z]\w*|`[a-zA-Z_]\w*\([^`]*\)(?:\s*->[^`]*)?`)", summary)
    ok_iface = bool(py_modules) and len(signatures) >= 1
    checks.append({"name": "interface_contracts", "passed": ok_iface,
                   "detail": f"Modules={sorted(set(py_modules))[:6]}, signatures={len(signatures)}"})
    if not ok_iface:
        diagnostics.append("Specify at least one concrete Python module filename (*.py) and explicit public function/class signatures.")

    constraint_hits = re.findall(r"(?i)(offline|standard\s+library|stdlib|constraint|error|exception|valueerror|sandbox|deterministic|test)", summary)
    ok_const = len(constraint_hits) >= 2
    checks.append({"name": "technical_constraints", "passed": ok_const,
                   "detail": f"Detected {len(constraint_hits)} technical/offline constraint markers"})
    if not ok_const:
        diagnostics.append("Document offline/stdlib technical constraints, error handling, and independent testability.")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "architect",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_developer(files, packet_sha, independent_receipt=None, has_test_spec=False):
    checks = []
    diagnostics = []
    if not files:
        return {
            "stage": "developer",
            "passed": False,
            "status": "FAILED",
            "requires_human": False,
            "checks": [{"name": "artifact_present", "passed": False, "detail": "No candidate files produced"}],
            "diagnostics": ["Produce complete source files implementing the approved architecture."],
        }
    py_files = [name for name in files if name.endswith(".py")]
    checks.append({"name": "artifact_present", "passed": bool(py_files),
                   "detail": f"{len(files)} file(s), {len(py_files)} Python module(s)"})
    if not py_files:
        diagnostics.append("Include at least one Python (.py) implementation module.")

    audit = _static_python_audit(files)
    ok_syntax = not audit["syntax_errors"]
    checks.append({"name": "python_syntax_ast", "passed": ok_syntax,
                   "detail": "All Python files parsed cleanly" if ok_syntax else "; ".join(audit["syntax_errors"])})
    if not ok_syntax:
        diagnostics.extend(f"Fix syntax error: {e}" for e in audit["syntax_errors"])

    ok_sec = not audit["security_findings"]
    checks.append({"name": "static_source_policy", "passed": ok_sec,
                   "detail": "No forbidden network/exec/secret constructs" if ok_sec else "; ".join(audit["security_findings"])})
    if not ok_sec:
        diagnostics.extend(f"Remove unsafe/disallowed construct: {f}" for f in audit["security_findings"])

    if not ok_syntax or not ok_sec or not py_files:
        return {
            "stage": "developer",
            "passed": False,
            "status": "FAILED",
            "requires_human": False,
            "checks": checks,
            "diagnostics": diagnostics,
        }

    # Independent acceptance test verification gate (never fabricate a pass!)
    if independent_receipt is None:
        reason = ("No preauthorized independent acceptance test specification is bound to this project. "
                  "Bind an independent unittest specification in the dashboard or complete manual Developer review.")
        checks.append({"name": "independent_sandbox_tests", "passed": False, "detail": reason})
        return {
            "stage": "developer",
            "passed": False,
            "status": "POLICY_BLOCKED",
            "requires_human": True,
            "checks": checks,
            "diagnostics": [reason],
        }

    test_exit = independent_receipt.get("tests", {}).get("exit_code")
    ok_tests = test_exit == 0 and independent_receipt.get("candidate_sha256") == packet_sha
    checks.append({"name": "independent_sandbox_tests", "passed": ok_tests,
                   "detail": f"Independent sandbox exit_code={test_exit}, receipt={independent_receipt.get('sha256', '')[:12]}"})
    if not ok_tests:
        raw_log = (independent_receipt.get("log_excerpt") or "").strip()
        # Strip leading docker CLI invocation line so unittest failures & tracebacks stay within diagnostic budget.
        lines = raw_log.splitlines()
        if lines and ("/docker " in lines[0] or lines[0].startswith("docker ")):
            raw_log = "\n".join(lines[1:]).strip()
        log_excerpt = raw_log[-2400:] if len(raw_log) > 2400 else raw_log
        diagnostics.append(f"Independent acceptance tests failed (exit_code={test_exit}). Fix implementation to satisfy tests.\n{log_excerpt}")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "developer",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "evidence_sha256": independent_receipt.get("sha256") if ok_tests else None,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_qa(packet, independent_receipt, requirements_summary):
    checks = []
    diagnostics = []
    verdict = packet.get("verdict")
    summary = packet.get("summary", "")

    # Never accept an unsupported PASS claim!
    ok_verdict = verdict == "PASS"
    checks.append({"name": "qa_verdict", "passed": ok_verdict, "detail": f"Reported verdict={verdict}"})
    if not ok_verdict:
        diagnostics.append("QA verdict is not PASS; inspect reported quality gaps.")

    ok_receipt = bool(independent_receipt and independent_receipt.get("tests", {}).get("exit_code") == 0)
    checks.append({"name": "independent_test_receipt_verified", "passed": ok_receipt,
                   "detail": "Passing independent sandbox receipt confirmed" if ok_receipt else "Missing passing independent test receipt"})
    if not ok_receipt:
        diagnostics.append("Cannot accept QA PASS without a verified passing independent sandbox test receipt.")

    req_kw = _keywords(requirements_summary, limit=10)
    lower = summary.lower()
    matched = [kw for kw in req_kw if kw in lower]
    ok_substantive = len(summary.strip()) >= 120 and (len(matched) >= 2 or not req_kw)
    checks.append({"name": "substantive_requirement_coverage", "passed": ok_substantive,
                   "detail": f"Summary {len(summary)} chars, references {len(matched)}/{len(req_kw)} requirement topics"})
    if not ok_substantive:
        diagnostics.append("QA summary must substantively evaluate requirements coverage and independent test results (not an unsupported PASS).")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "qa",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_security(packet, developer_files):
    checks = []
    diagnostics = []
    verdict = packet.get("verdict")
    summary = packet.get("summary", "")

    audit = _static_python_audit(developer_files)
    ok_static = not audit["syntax_errors"] and not audit["security_findings"]
    checks.append({"name": "deterministic_defensive_scan", "passed": ok_static,
                   "detail": "0 static security/credential findings" if ok_static else "; ".join(audit["security_findings"] + audit["syntax_errors"])})
    if not ok_static:
        diagnostics.extend(f"Defensive scan finding: {item}" for item in audit["security_findings"] + audit["syntax_errors"])

    boundaries = _check_human_boundaries(summary)
    if boundaries:
        return _policy_blocked("security", boundaries,
                               f"Security review flagged human-only boundary: {', '.join(boundaries)}")

    ok_verdict = verdict == "PASS"
    checks.append({"name": "security_verdict", "passed": ok_verdict, "detail": f"Reported verdict={verdict}"})
    if not ok_verdict:
        diagnostics.append("Security Reviewer did not report PASS.")

    unresolved = re.search(
        r"(?i)(?<!no\s)(?<!zero\s)(?<!0\s)(?<!without\s)\bunresolved\s+(?:high|critical|finding|vulnerability|issue)",
        summary,
    )
    ok_substantive = len(summary.strip()) >= 100 and not unresolved
    checks.append({"name": "defensive_assessment_substantive", "passed": ok_substantive,
                   "detail": "Substantive defensive review with no unresolved high/critical findings" if ok_substantive else "Insufficient review or unresolved findings noted"})
    if not ok_substantive:
        diagnostics.append("Security summary must document concrete defensive checks and confirm zero unresolved findings.")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "security",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_devops(packet, archive_bytes, expected_files, job_label, log_path):
    checks = []
    diagnostics = []
    summary = packet.get("summary", "")
    boundaries = _check_human_boundaries(summary)
    if boundaries:
        return _policy_blocked("devops", boundaries,
                               f"DevOps output touches human-only deployment/publication boundary: {', '.join(boundaries)}")

    ok_verdict = packet.get("verdict") == "PASS"
    checks.append({"name": "devops_verdict", "passed": ok_verdict, "detail": f"Reported verdict={packet.get('verdict')}"})
    if not ok_verdict:
        diagnostics.append("DevOps Reviewer did not report PASS.")

    # Deterministic archive integrity verification
    ok_zip = False
    zip_detail = ""
    extracted = {}
    try:
        with ZipFile(BytesIO(archive_bytes)) as zf:
            bad = zf.testzip()
            extracted = {name: zf.read(name) for name in zf.namelist()}
            ok_zip = bad is None and extracted == expected_files
            zip_detail = f"ZIP CRC ok, {len(extracted)} exact candidate file(s)" if ok_zip else "Archive contents differ from accepted candidate"
    except Exception as err:
        zip_detail = f"Invalid archive: {err}"
    checks.append({"name": "package_archive_integrity", "passed": ok_zip, "detail": zip_detail})
    if not ok_zip:
        diagnostics.append(zip_detail)

    # Isolated nonroot sandbox build/compile verification
    ok_build = False
    build_detail = "Skipped due to invalid archive"
    if ok_zip:
        compile_harness = (
            b"import pathlib, py_compile, unittest\n\n"
            b"class DevOpsBuildVerification(unittest.TestCase):\n"
            b"    def test_compile_packaged_python_files(self):\n"
            b"        root = pathlib.Path('/inputs/app')\n"
            b"        files = sorted(root.rglob('*.py'))\n"
            b"        self.assertTrue(files, 'No Python files in package')\n"
            b"        for idx, path in enumerate(files):\n"
            b"            py_compile.compile(str(path), cfile=f'/tmp/asrlab_build_{idx}.pyc', doraise=True)\n"
        )
        try:
            proof = run_fixture(extracted, compile_harness, None, job_label + ":build", log_path)
            ok_build = proof.get("exit_code") == 0
            build_detail = f"Isolated sandbox compile exit_code={proof.get('exit_code')}"
        except Exception as err:
            build_detail = f"Isolated build check error: {err}"
    checks.append({"name": "isolated_sandbox_build", "passed": ok_build, "detail": build_detail})
    if not ok_build:
        diagnostics.append(build_detail)

    ok_runbook = len(summary.strip()) >= 100 and bool(re.search(r"(?i)(python|offline|local|run|install|usage|constraint)", summary))
    checks.append({"name": "offline_run_instructions", "passed": ok_runbook,
                   "detail": f"Runbook summary {len(summary)} chars"})
    if not ok_runbook:
        diagnostics.append("Include concrete local offline run steps and constraints in DevOps summary.")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "devops",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def validate_documentation(readme_text, developer_files):
    checks = []
    diagnostics = []
    boundaries = _check_human_boundaries(readme_text)
    if boundaries:
        return _policy_blocked("documentation", boundaries,
                               f"Documentation touches human-only boundary: {', '.join(boundaries)}")

    ok_len = len(readme_text.strip()) >= 200
    checks.append({"name": "documentation_completeness", "passed": ok_len, "detail": f"{len(readme_text)} chars"})
    if not ok_len:
        diagnostics.append("Provide complete setup, usage, and limitations documentation (>= 200 chars).")

    audit = _static_python_audit(developer_files)
    module_names = [name for name in developer_files if name.endswith(".py") and not name.startswith("test")]
    public_syms = [sym for name in module_names for sym in audit["symbols"].get(name, [])]
    lower = readme_text.lower()
    mod_hits = [m for m in module_names if m.lower() in lower or m[:-3].lower() in lower]
    sym_hits = [s for s in public_syms if s.lower() in lower]
    ok_consistency = (not module_names or bool(mod_hits)) and (not public_syms or bool(sym_hits))
    checks.append({"name": "source_interface_consistency", "passed": ok_consistency,
                   "detail": f"Matched modules {mod_hits}/{module_names}, symbols {sym_hits[:5]}/{public_syms[:5]}"})
    if not ok_consistency:
        diagnostics.append(f"Documentation must reference actual verified modules ({module_names}) and public interfaces ({public_syms[:5]}).")

    ok_sections = bool(re.search(r"(?i)(usage|example|run|setup|install)", readme_text)) and bool(re.search(r"(?i)(limitation|offline|constraint|note)", readme_text))
    checks.append({"name": "usage_and_limitations", "passed": ok_sections,
                   "detail": "Usage and limitations/constraints sections present" if ok_sections else "Missing usage or limitations section"})
    if not ok_sections:
        diagnostics.append("Include both usage/setup instructions and known limitations/offline constraints.")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "documentation",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "checks": checks,
        "diagnostics": diagnostics,
    }


def _policy_blocked(stage, triggers, message):
    return {
        "stage": stage,
        "passed": False,
        "status": "POLICY_BLOCKED",
        "requires_human": True,
        "checks": [{"name": "human_approval_boundary", "passed": False, "detail": f"Triggered: {', '.join(triggers)}"}],
        "diagnostics": [message],
    }


def run_specialist_cross_review(stage, model, upstream_text, artifact_text):
    """Single-call local Ollama specialist semantic cross-review (no tool loop, zero cloud fallback)."""
    reviewer_role = "Software Architect" if stage == "requirements" else "QA & Security Reviewer"
    stage_scope = (
        "This is the REQUIREMENTS stage only (do NOT require source code, unit tests, or README files yet). "
        "Evaluate only against the supplied project brief: check whether every requested feature is covered with clear, testable acceptance criteria. "
        "Do NOT reject for omitted out-of-scope features not requested by the brief."
        if stage == "requirements" else
        "This is the ARCHITECTURE stage only (do NOT require implementation source code yet). "
        "Evaluate only whether the architecture defines concrete Python module name(s), public function/class interfaces, data structures, and offline constraints consistent with requirements."
    )
    prompt = (
        f"You are acting as {reviewer_role} performing a strict independent cross-review of the {stage} deliverable.\n"
        f"{stage_scope}\n"
        "Respond with ONLY one JSON object: {\"verdict\": \"PASS\" or \"REVISE\", \"summary\": \"short rationale\", \"issues\": [\"concrete issue\", ...]}.\n"
        "Use PASS if the deliverable is complete, consistent with the upstream specification, and unambiguous enough for the next stage.\n\n"
        f"--- UPSTREAM INPUT ---\n{upstream_text[:5000]}\n\n"
        f"--- {stage.upper()} DELIVERABLE ---\n{artifact_text[:12000]}\n"
    )
    body = {
        "model": model,
        "stream": False,
        "think": False,
        "format": "json",
        "options": {"num_ctx": 16384, "temperature": 0.1},
        "messages": [{"role": "user", "content": prompt}],
    }
    timeout_sec = model_timeout_policy(model)["cross_review_timeout_seconds"]
    try:
        reply = native("/api/chat", payload=body, timeout=timeout_sec)
        raw = reply.get("message", {}).get("content", "").strip()
        if raw.startswith("```json"):
            raw = raw.split("\n", 1)[1].rsplit("```", 1)[0].strip()
        parsed = json.loads(raw)
        verdict = parsed.get("verdict")
        summary = str(parsed.get("summary", "")).strip()
        issues = [str(i).strip() for i in (parsed.get("issues") or []) if str(i).strip()]
        if verdict not in {"PASS", "REVISE"} or not summary:
            raise ValueError("Invalid cross-review JSON shape")
        return {
            "reviewer_role": reviewer_role,
            "model": model,
            "verdict": verdict,
            "summary": summary[:600],
            "issues": issues[:8],
            "model_requests": 1,
            "prompt_tokens": int(reply.get("prompt_eval_count", 0)),
            "output_tokens": int(reply.get("eval_count", 0)),
            "cloud_fallbacks": 0,
            "error": None,
        }
    except Exception as err:
        # Never manufacture a PASS if semantic cross-review fails.
        return {
            "reviewer_role": reviewer_role,
            "model": model,
            "verdict": "UNAVAILABLE",
            "summary": "Specialist cross-review could not complete; human review required.",
            "issues": [str(err)[:200]],
            "model_requests": 1,
            "cloud_fallbacks": 0,
            "error": str(err)[:200],
        }


def validate_acceptance_test_spec(tests_bytes, architecture_summary, log_path=None, run_red_phase=True, red_phase_files=None):
    """Deterministically validate an independent QA-generated Python unittest specification before freezing."""
    checks = []
    diagnostics = []
    infrastructure_error = False
    if not isinstance(tests_bytes, (bytes, bytearray)) or not tests_bytes.strip() or len(tests_bytes) > 32 * 1024:
        return {
            "stage": "qa_test_spec",
            "passed": False,
            "status": "FAILED",
            "requires_human": False,
            "checks": [{"name": "test_spec_size", "passed": False, "detail": "Empty or exceeds 32 KiB"}],
            "diagnostics": ["Return a complete Python unittest file between 1 byte and 32 KiB."],
            "target_modules": [],
            "test_methods": [],
            "assertion_count": 0,
            "sha256": None,
        }
    raw = bytes(tests_bytes)
    text_decoded = ""
    try:
        text_decoded = raw.decode("utf-8")
    except UnicodeDecodeError as err:
        return {
            "stage": "qa_test_spec",
            "passed": False,
            "status": "FAILED",
            "requires_human": False,
            "checks": [{"name": "utf8_encoding", "passed": False, "detail": str(err)}],
            "diagnostics": ["Acceptance test specification must be valid UTF-8 Python source."],
            "target_modules": [],
            "test_methods": [],
            "assertion_count": 0,
            "sha256": digest(raw),
        }

    boundaries = _check_human_boundaries(text_decoded)
    if boundaries:
        return {
            **_policy_blocked("qa_test_spec", boundaries,
                              f"Acceptance test specification triggered human boundary: {', '.join(boundaries)}"),
            "target_modules": [],
            "test_methods": [],
            "assertion_count": 0,
            "sha256": digest(raw),
        }

    audit = _static_python_audit({"acceptance_tests.py": raw})
    if "ASRLAB_SANDBOX_PREFLIGHT_OK" in text_decoded or "ASRLAB_TEST_RUNNER_RESULT" in text_decoded:
        audit["security_findings"].append("acceptance_tests.py: reserved sandbox verification sentinel text is forbidden")
    ok_syntax = not audit["syntax_errors"]
    checks.append({"name": "python_syntax_ast", "passed": ok_syntax,
                   "detail": "Parsed cleanly" if ok_syntax else "; ".join(audit["syntax_errors"])})
    if not ok_syntax:
        diagnostics.extend(f"Fix syntax error in acceptance tests: {e}" for e in audit["syntax_errors"])

    ok_sec = not audit["security_findings"]
    checks.append({"name": "static_security_policy", "passed": ok_sec,
                   "detail": "No disallowed imports/exec/secrets" if ok_sec else "; ".join(audit["security_findings"])})
    if not ok_sec:
        diagnostics.extend(f"Remove disallowed construct from acceptance tests: {f}" for f in audit["security_findings"])

    if not ok_syntax or not ok_sec:
        return {
            "stage": "qa_test_spec",
            "passed": False,
            "status": "FAILED",
            "requires_human": False,
            "checks": checks,
            "diagnostics": diagnostics,
            "target_modules": [],
            "test_methods": [],
            "assertion_count": 0,
            "sha256": digest(raw),
        }

    tree = ast.parse(text_decoded, filename="acceptance_tests.py")
    stdlib = set(getattr(sys, "stdlib_module_names", set())) | {
        "unittest", "io", "os", "sys", "re", "csv", "json", "math", "pathlib", "tempfile",
        "decimal", "datetime", "collections", "itertools", "functools", "typing", "dataclasses",
        "statistics", "string", "copy", "operator", "enum", "contextlib", "textwrap",
    }
    imported_modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in stdlib and top not in imported_modules:
                    imported_modules.append(top)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            top = node.module.split(".")[0]
            if top not in stdlib and top not in imported_modules:
                imported_modules.append(top)

    test_cases = []
    test_methods = []
    assertion_count = 0
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            is_tc = any(
                (isinstance(base, ast.Attribute) and base.attr == "TestCase")
                or (isinstance(base, ast.Name) and base.id == "TestCase")
                for base in node.bases
            )
            if is_tc:
                test_cases.append(node.name)
                for item in node.body:
                    if isinstance(item, ast.FunctionDef) and item.name.startswith("test_"):
                        test_methods.append(f"{node.name}.{item.name}")
                        for sub in ast.walk(item):
                            if isinstance(sub, ast.Assert):
                                assertion_count += 1
                            elif (isinstance(sub, ast.Call) and isinstance(sub.func, ast.Attribute)
                                  and sub.func.attr.startswith("assert")):
                                assertion_count += 1

    ok_cases = len(test_cases) >= 1 and len(test_methods) >= 3
    checks.append({"name": "unittest_structure", "passed": ok_cases,
                   "detail": f"{len(test_cases)} TestCase class(es), {len(test_methods)} test_* method(s)"})
    if not ok_cases:
        diagnostics.append("Define at least 1 unittest.TestCase subclass with at least 3 distinct test_* methods.")

    ok_asserts = assertion_count >= 3
    checks.append({"name": "substantive_assertions", "passed": ok_asserts,
                   "detail": f"Detected {assertion_count} assertion call(s)"})
    if not ok_asserts:
        diagnostics.append("Include at least 3 substantive unittest assertions (assertEqual, assertRaises, etc.); no empty tests.")

    arch_lower = architecture_summary.lower()
    arch_matched = [mod for mod in imported_modules if mod.lower() in arch_lower]
    ok_target = bool(imported_modules) and (bool(arch_matched) or not architecture_summary.strip())
    checks.append({"name": "imports_architecture_module", "passed": ok_target,
                   "detail": f"Target imports={imported_modules}, matched architecture={arch_matched}"})
    if not ok_target:
        diagnostics.append(
            "Acceptance tests must import the exact target module name(s) defined in the approved Architecture handoff."
        )

    # Red-phase sanity check in isolated sandbox against empty /inputs/app (or explicit incomplete fixture):
    # Genuine acceptance tests MUST NOT pass before Developer writes any implementation, and MUST NOT be
    # credited for sandbox failures, syntax/load errors, vacuous suites, or arbitrary nonzero exit codes.
    red_phase_classification = None
    if run_red_phase and ok_cases and ok_asserts and ok_target:
        wrapper = build_unittest_runner_wrapper(raw)
        expected_targets = set(arch_matched or imported_modules)
        try:
            proof = run_fixture(red_phase_files or {}, wrapper, None, "qa-test-spec-red-phase", log_path)
            red_exit = proof.get("exit_code")
            preflight_ok = proof.get("preflight_ok", True)
            rr = proof.get("runner_result")
            log_text = log_path.read_text(encoding="utf-8", errors="replace") if (log_path and log_path.is_file()) else ""
            if not preflight_ok:
                infrastructure_error = True
                red_phase_classification = "sandbox_preflight_failed"
                checks.append({"name": "red_phase_independence", "passed": False,
                               "detail": "Sandbox preflight did not complete before test execution"})
                diagnostics.append("Red-phase sandbox verification failed preflight before tests ran.")
            elif red_exit == 0:
                red_phase_classification = "tautological_pass"
                checks.append({"name": "red_phase_independence", "passed": False,
                               "detail": "Tests exited 0 with empty /inputs/app (tautological/non-independent test suite)"})
                diagnostics.append("Tests passed even with zero implementation files! Write real tests importing the planned module.")
            elif isinstance(rr, dict):
                phase = rr.get("phase")
                if phase == "import_error" and red_exit == 3:
                    missing = rr.get("missing_module") or ""
                    if missing in expected_targets:
                        red_phase_classification = "expected_missing_target_module"
                        checks.append({
                            "name": "red_phase_independence",
                            "passed": True,
                            "detail": f"Expected pre-implementation {rr.get('exc_type')} for target module '{missing}' (sandbox preflight verified)",
                        })
                    else:
                        red_phase_classification = "unexpected_import_error"
                        checks.append({
                            "name": "red_phase_independence",
                            "passed": False,
                            "detail": f"Unexpected {rr.get('exc_type')} for non-target module '{missing or rr.get('message', '')}' (expected {sorted(expected_targets)})",
                        })
                        diagnostics.append(
                            f"Fix broken import '{missing or rr.get('message', '')}'; only declared Architecture target module(s) {sorted(expected_targets)} may be absent before implementation."
                        )
                elif phase == "executed" and red_exit == 1:
                    non_skipped = int(rr.get("executed_non_skipped", 0))
                    fail_total = int(rr.get("failures", 0)) + int(rr.get("errors", 0))
                    if non_skipped >= 1 and fail_total >= 1 and "SyntaxError" not in log_text and "IndentationError" not in log_text:
                        red_phase_classification = "expected_test_failure"
                        checks.append({
                            "name": "red_phase_independence",
                            "passed": True,
                            "detail": f"Red-phase tests executed and failed as expected ({rr.get('failures')} failure(s), {rr.get('errors')} error(s) of {rr.get('tests_run')} test(s))",
                        })
                    else:
                        red_phase_classification = "invalid_test_execution"
                        checks.append({"name": "red_phase_independence", "passed": False,
                                       "detail": "Red-phase execution did not record substantive pre-implementation test failures"})
                        diagnostics.append("Acceptance tests must execute real assertions that fail before implementation.")
                elif phase == "vacuous" or red_exit == 2:
                    red_phase_classification = "vacuous_test_suite"
                    checks.append({
                        "name": "red_phase_independence",
                        "passed": False,
                        "detail": f"Vacuous test suite: {rr.get('executed_non_skipped', 0)} non-skipped test(s) executed (skipped={rr.get('skipped', 0)})",
                    })
                    diagnostics.append("Acceptance tests ran 0 non-skipped tests; remove skips and define real test cases.")
                elif phase in {"syntax_error", "load_error"} or red_exit == 4:
                    red_phase_classification = phase or "load_error"
                    checks.append({
                        "name": "red_phase_independence",
                        "passed": False,
                        "detail": f"Test module failed to load ({rr.get('exc_type')}: {rr.get('message')})",
                    })
                    diagnostics.append(f"Fix test module load error ({rr.get('exc_type')}): {rr.get('message')}")
                else:
                    red_phase_classification = "unclassified_runner_exit"
                    checks.append({"name": "red_phase_independence", "passed": False,
                                   "detail": f"Unclassified test runner status (phase={phase}, exit_code={red_exit})"})
                    diagnostics.append(f"Red-phase verification exited with unclassified status (phase={phase}, exit={red_exit}).")
            elif red_exit == 1 and "SyntaxError" not in log_text and "IndentationError" not in log_text:
                red_phase_classification = "expected_test_failure"
                checks.append({"name": "red_phase_independence", "passed": True,
                               "detail": f"Red-phase sandbox check failed as expected before implementation (exit_code={red_exit})"})
            else:
                red_phase_classification = "arbitrary_nonzero_exit"
                checks.append({"name": "red_phase_independence", "passed": False,
                               "detail": f"Rejected arbitrary/unclassified nonzero exit code ({red_exit}) without valid test failure classification"})
                diagnostics.append(f"Red-phase check exited with unclassified code {red_exit}; arbitrary nonzero exits do not count as valid red-phase verification.")
        except Exception as err:
            infrastructure_error = True
            red_phase_classification = "sandbox_infrastructure_error"
            checks.append({"name": "red_phase_independence", "passed": False,
                           "detail": f"Isolated red-phase check could not execute: {err}"})
            diagnostics.append(f"Red-phase sandbox verification failed to run: {err}")

    passed = all(c["passed"] for c in checks)
    return {
        "stage": "qa_test_spec",
        "passed": passed,
        "status": "PASSED" if passed else "FAILED",
        "requires_human": False,
        "infrastructure_error": infrastructure_error,
        "red_phase_classification": red_phase_classification,
        "checks": checks,
        "diagnostics": diagnostics,
        "target_modules": imported_modules,
        "test_methods": test_methods,
        "assertion_count": assertion_count,
        "sha256": digest(raw),
    }


def build_unittest_runner_wrapper(tests_bytes):
    """Execute all unittest.TestCase tests in tests_bytes with structured phase diagnostics."""
    return (
        "import json, sys, traceback, types, unittest\n"
        "sys.path.insert(0, '/inputs/app')\n"
        "def _asrlab_emit(payload, code):\n"
        "    sys.__stderr__.write('\\nASRLAB_TEST_RUNNER_RESULT:' + json.dumps(payload, sort_keys=True) + '\\n')\n"
        "    sys.__stderr__.flush()\n"
        "    sys.exit(code)\n"
        "mod = types.ModuleType('asrlab_independent_tests')\n"
        "mod.__file__ = 'asrlab_independent_tests.py'\n"
        "try:\n"
        f"    _code = compile({bytes(tests_bytes)!r}, 'asrlab_independent_tests.py', 'exec')\n"
        "except (SyntaxError, IndentationError) as exc:\n"
        "    traceback.print_exc()\n"
        "    _asrlab_emit({'phase': 'syntax_error', 'exc_type': type(exc).__name__, 'message': str(exc)[:300]}, 4)\n"
        "try:\n"
        "    exec(_code, mod.__dict__)\n"
        "except (ModuleNotFoundError, ImportError) as exc:\n"
        "    traceback.print_exc()\n"
        "    missing = getattr(exc, 'name', None) or ''\n"
        "    tb_frames = traceback.extract_tb(exc.__traceback__)\n"
        "    top_mod = missing.split('.')[0] if missing else ''\n"
        "    _asrlab_emit({\n"
        "        'phase': 'import_error',\n"
        "        'exc_type': type(exc).__name__,\n"
        "        'missing_module': top_mod,\n"
        "        'missing_full': missing,\n"
        "        'message': str(exc)[:300],\n"
        "        'origin_file': tb_frames[-1].filename if tb_frames else '',\n"
        "    }, 3)\n"
        "except BaseException as exc:\n"
        "    if isinstance(exc, SystemExit):\n"
        "        raise\n"
        "    traceback.print_exc()\n"
        "    _asrlab_emit({'phase': 'load_error', 'exc_type': type(exc).__name__, 'message': str(exc)[:300]}, 4)\n"
        "suite = unittest.defaultTestLoader.loadTestsFromModule(mod)\n"
        "result = unittest.TextTestRunner(stream=sys.__stderr__, verbosity=2).run(suite)\n"
        "non_skipped = result.testsRun - len(result.skipped)\n"
        "if result.testsRun == 0 or non_skipped <= 0:\n"
        "    print('ERROR: 0 non-skipped unittest cases executed', file=sys.__stderr__)\n"
        "    _asrlab_emit({\n"
        "        'phase': 'vacuous',\n"
        "        'tests_run': result.testsRun,\n"
        "        'skipped': len(result.skipped),\n"
        "        'executed_non_skipped': non_skipped,\n"
        "        'passed': False,\n"
        "    }, 2)\n"
        "error_types = []\n"
        "for _, tb_text in result.errors:\n"
        "    lines = [ln.strip() for ln in tb_text.splitlines() if ln.strip()]\n"
        "    if lines:\n"
        "        error_types.append(lines[-1][:200])\n"
        "passed = bool(result.wasSuccessful())\n"
        "_asrlab_emit({\n"
        "    'phase': 'executed',\n"
        "    'tests_run': result.testsRun,\n"
        "    'failures': len(result.failures),\n"
        "    'errors': len(result.errors),\n"
        "    'skipped': len(result.skipped),\n"
        "    'executed_non_skipped': non_skipped,\n"
        "    'error_summaries': error_types[:8],\n"
        "    'passed': passed,\n"
        "}, 0 if passed else 1)\n"
    ).encode("utf-8")


def policy_receipt_sha(record):
    return digest(encoded(record))
