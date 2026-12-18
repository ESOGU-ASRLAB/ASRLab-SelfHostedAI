"""Run supplementary isolated Qwen4 checks: streaming TTFT, structured JSON, and test-feedback code repair."""
from hashlib import sha256
import json
from pathlib import Path
import re
import sys
import time
from urllib.request import ProxyHandler, Request, build_opener
from uuid import uuid4

from benchmarks.qwen4_local_acceptance import MANIFEST, MODEL, check_candidate, local_api, sample, save
from orchestrator.pilot_sandbox import run_fixture


def stream_chat(port, messages, context=16384, tokens=512, fmt=None):
    body = {
        'model': MODEL,
        'messages': messages,
        'stream': True,
        'think': False,
        'keep_alive': '3m',
        'options': {'num_ctx': context, 'num_predict': tokens, 'temperature': 0},
    }
    if fmt is not None:
        body['format'] = fmt
    req = Request(
        f'http://127.0.0.1:{port}/api/chat',
        data=json.dumps(body).encode(),
        headers={'Content-Type': 'application/json'},
    )
    before = sample()
    t0 = time.monotonic()
    ttft = None
    chunks = []
    final = {}
    with build_opener(ProxyHandler({})).open(req, timeout=240) as resp:
        for raw in resp:
            if not raw.strip():
                continue
            item = json.loads(raw)
            piece = (item.get('message') or {}).get('content') or ''
            if piece and ttft is None:
                ttft = time.monotonic() - t0
            if piece:
                chunks.append(piece)
            if item.get('done') is True:
                final = item
                break
    wall = time.monotonic() - t0
    after = sample()
    text = ''.join(chunks)
    pe_cnt = final.get('prompt_eval_count') or 0
    pe_ns = final.get('prompt_eval_duration') or 0
    ev_cnt = final.get('eval_count') or 0
    ev_ns = final.get('eval_duration') or 0
    metrics = {
        'context_requested': context,
        'elapsed_seconds': round(wall, 3),
        'ttft_seconds': round(ttft, 3) if ttft is not None else None,
        'model_load_seconds': round((final.get('load_duration') or 0) / 1e9, 3),
        'input_tokens': pe_cnt,
        'output_tokens': ev_cnt,
        'prompt_tokens_per_second': round(pe_cnt * 1e9 / pe_ns, 2) if pe_ns else None,
        'decode_tokens_per_second': round(ev_cnt * 1e9 / ev_ns, 2) if ev_ns else None,
        'done_reason': final.get('done_reason'),
        'peak_used_vram_mib': max(before['vram_used_mib'], after['vram_used_mib']),
        'min_available_ram_kib': min(before['MemAvailable'], after['MemAvailable']),
        'swap_out_pages': after['pswpout'] - before['pswpout'],
    }
    return text, body, final, metrics


def main(port, out):
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    observed = {m['name']: m['digest'] for m in local_api(port, 'tags')['models']}
    if observed != {MODEL: MANIFEST} or local_api(11434, 'ps').get('models'):
        raise ValueError('Isolated registry digest or single-model preflight failed')

    summary = {}

    # 1. Structured JSON generation + streaming TTFT at 16384 context
    json_prompt = (
        'Return ONLY a valid JSON object with exact keys "status", "module", "functions", and "offline". '
        'Set "status" to "ok", "module" to "math_utils.py", "functions" to ["clamp", "mean"], and "offline" to true.'
    )
    text, req, final, metrics = stream_chat(port, [{'role': 'user', 'content': json_prompt}],
                                            context=16384, tokens=256, fmt='json')
    save(out / 'structured_json.request.json', req)
    save(out / 'structured_json.response.json', {'text': text, 'final': final})
    parsed = None
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    expected = {'status': 'ok', 'module': 'math_utils.py', 'functions': ['clamp', 'mean'], 'offline': True}
    summary['structured_json'] = {**metrics, 'parsed': parsed, 'passed': parsed == expected}
    print('structured_json', json.dumps(summary['structured_json']), flush=True)

    # 2. Code repair using test feedback + streaming TTFT + rootless sandbox verification
    buggy = (
        'def clamp_values(values):\n'
        '    out = []\n'
        '    for v in values:\n'
        '        if v < 0:\n'
        '            out.append(0)\n'
        '        elif v > 10:\n'
        '            out.append(10)\n'
        '        else:\n'
        '            out.append(v)\n'
        '    return out\n'
    )
    repair_prompt = (
        'Repair this Python function def clamp_values(values): based on the failing unittest diagnostics below.\n'
        'Current buggy source:\n'
        f'```python\n{buggy}```\n'
        'Failing test diagnostics:\n'
        '1. FAIL test_upper_bound: clamp_values([-5, 0, 50, 100, 150]) returned [0, 0, 10, 10, 10] != [0, 0, 50, 100, 100] '
        '(upper bound must be 100, not 10).\n'
        '2. FAIL test_none_skipped: clamp_values([None, -2, 42, None, 120]) raised TypeError: '
        "'<' not supported between instances of 'NoneType' and 'int' (None entries must be skipped).\n"
        '3. Do not mutate the input list. Use no imports. Return ONLY the single repaired Python function.'
    )
    r_text, r_req, r_final, r_metrics = stream_chat(port, [{'role': 'user', 'content': repair_prompt}],
                                                    context=16384, tokens=512)
    save(out / 'code_repair.request.json', r_req)
    save(out / 'code_repair.response.json', {'text': r_text, 'final': r_final})
    try:
        candidate = check_candidate(r_text, 'clamp_values', 'values')
        (out / 'code_repair.py').write_bytes(candidate)
        fixture = (
            'import sys, unittest\n'
            'sys.path.insert(0, "/inputs/app")\n'
            'from candidate import clamp_values\n'
            'class RepairAcceptance(unittest.TestCase):\n'
            '    def test_bounds(self):\n'
            '        self.assertEqual(clamp_values([-5, 0, 50, 100, 150]), [0, 0, 50, 100, 100])\n'
            '    def test_none_skipped(self):\n'
            '        self.assertEqual(clamp_values([None, -2, 42, None, 120]), [0, 42, 100])\n'
            '    def test_empty_and_no_mutation(self):\n'
            '        orig = [None, -1, 101]\n'
            '        self.assertEqual(clamp_values(orig), [0, 100])\n'
            '        self.assertEqual(orig, [None, -1, 101])\n'
            '        self.assertEqual(clamp_values([]), [])\n'
        ).encode()
        receipt = run_fixture({'candidate.py': candidate}, fixture, None, uuid4().hex, out / 'code_repair.sandbox.log')
        summary['code_repair'] = {**r_metrics, 'passed': receipt['exit_code'] == 0, 'sandbox': receipt}
    except Exception as err:
        summary['code_repair'] = {**r_metrics, 'passed': False, 'error': str(err)}
    print('code_repair', json.dumps(summary['code_repair']), flush=True)

    save(out / 'summary.json', summary)
    save(out / 'sha256.json', {str(p.relative_to(out)): sha256(p.read_bytes()).hexdigest()
                               for p in sorted(out.rglob('*')) if p.is_file()})
    return 0 if all(summary[k]['passed'] for k in ('structured_json', 'code_repair')) else 1


if __name__ == '__main__':
    raise SystemExit(main(int(sys.argv[1]), Path(sys.argv[2])))
