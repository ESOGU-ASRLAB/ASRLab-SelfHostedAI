"""ASRLab Agent Runner v0.1: isolated integration smoke test only."""
import argparse
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

from orchestrator.ported.queue_core import Queue

JOB = 'ASRLAB-SMOKE-001:agent_runner'
PHASE = 'agent_runner_smoke'
MODEL = 'nemotron-3.5-lightning:30b-a3b-q4_K_M'


def invoke(prompt, session):
    executable = shutil.which('openclaw.cmd' if sys.platform == 'win32' else 'openclaw')
    if not executable:
        raise RuntimeError('OpenClaw CLI not found')
    # The Windows .cmd shim may be interpreted by cmd.exe. Reject shell metacharacters
    # in paths; no agent-produced text is ever used as a command argument.
    if sys.platform == 'win32' and any(c in str(prompt) + executable for c in '&|<>^%!\r\n"'):
        raise ValueError('Unsupported shell metacharacter in CLI or prompt path')
    return subprocess.run([executable, 'agent', '--agent', 'requirements',
                           '--session-key', session, '--message-file', str(prompt),
                           '--timeout', '600', '--json'], capture_output=True, timeout=720,
                          check=False)


def run(control, workspace, call=invoke):
    control, workspace = Path(control).resolve(), Path(workspace).resolve()
    if not (workspace / 'AGENTS.md').is_file():
        raise ValueError('Requirements workspace not found')
    if control == workspace or control in workspace.parents or workspace in control.parents:
        raise ValueError('Control and agent directories must be separate')
    q = Queue(control / 'state' / 'RUNNER_SMOKE.sqlite3')
    q.enqueue(JOB, PHASE, blocked=False, max_retries=3, detail='Isolated smoke test only')
    jobs = q.jobs()
    if len(jobs) != 1 or jobs[0]['id'] != JOB:
        raise RuntimeError('Unexpected jobs in smoke database')
    job = q.claim()
    if job is None:
        print(json.dumps(q.jobs(), indent=2))
        return 0 if jobs[0]['status'] == 'SUCCEEDED' else 1
    token = job['run_token']
    evidence = control / 'logs' / ('runner-smoke-' + token)
    name = 'RUNNER_SMOKE_' + token + '.txt'
    expected = 'ASRLAB_RUNNER_READY_' + token
    output = workspace / name
    session = 'agent:requirements:runner-smoke-' + token
    try:
        evidence.mkdir(parents=True, exist_ok=False)
        if output.exists() or output.is_symlink():
            raise RuntimeError('Unexpected existing output')
        prompt = evidence / 'prompt.txt'
        prompt.write_text(f'Independent smoke test. Use the write tool to create only /workspace/{name} containing exactly {expected}. Read it back. Do not modify any other file or delegate. Return RUNNER_SMOKE_COMPLETE.', encoding='utf-8')
        result = call(prompt, session)
        (evidence / 'stdout.json').write_bytes(result.stdout)
        (evidence / 'stderr.txt').write_bytes(result.stderr)
        if result.returncode != 0:
            raise RuntimeError(f'CLI exit {result.returncode}; remote run status uncertain')
        log = json.loads(result.stdout.decode('utf-8-sig'))
        meta = log['result']['meta']
        receipt = meta['agentMeta']['terminalReceipt']
        effective = receipt['effective']
        if not (log['status'] == 'ok' and meta['aborted'] is False
                and meta['stopReason'] == 'stop'
                and log['runId'] == receipt['runId']
                and meta['systemPromptReport']['sessionKey'] == session
                and effective['provider'] == 'ollama' and effective['model'] == MODEL
                and meta['executionTrace']['fallbackUsed'] is False
                and meta['systemPromptReport']['sandbox']['sandboxed'] is True):
            raise RuntimeError('Unverified terminal receipt; manual reconciliation required')
        errors = []
        if not {'write', 'read'} <= set(receipt['successfulToolNames']):
            errors.append('Missing successful write/read receipt')
        if meta['toolSummary']['failures'] != 0:
            errors.append('Tool failures reported')
        if output.is_symlink() or not output.is_file():
            errors.append('Missing or invalid output file')
        else:
            raw = output.read_bytes()
            if raw not in {expected.encode(), (expected+'\n').encode(), (expected+'\r\n').encode()}:
                errors.append('Output content mismatch')
            (evidence / 'output.sha256').write_text(hashlib.sha256(raw).hexdigest()+'\n', encoding='ascii')
        detail = '; '.join(errors) if errors else 'Receipt and independent exact file validation passed'
        detail += f'; evidence={evidence.name}'
        status = q.finish(JOB, token, success=not errors, detail=detail)
        print(json.dumps({'status': status, 'attempt': job['attempts'], 'evidence': str(evidence), 'detail': detail}, indent=2))
        return 0 if status == 'SUCCEEDED' else 1
    except Exception as exc:
        # Do not release a running claim on timeout or ambiguous execution state.
        print(f'RUNNER_BLOCKED_FOR_RECONCILIATION: {type(exc).__name__}: {exc}', file=sys.stderr)
        return 2


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['run','status','audit'])
    parser.add_argument('--control', required=True, type=Path)
    parser.add_argument('--workspace', type=Path)
    args = parser.parse_args()
    if args.command == 'run':
        if args.workspace is None:
            parser.error('--workspace is required for run')
        return run(args.control, args.workspace)
    path = args.control / 'state' / 'RUNNER_SMOKE.sqlite3'
    if not path.is_file():
        parser.error('Smoke database does not exist')
    q = Queue(path)
    print(json.dumps(q.jobs() if args.command == 'status' else q.events(), indent=2))
    return 0

if __name__ == '__main__':
    sys.exit(main())
