"""Run and record a bounded local-only Qwen4 smoke, coding and tool-call trial."""
import ast
from hashlib import sha256
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from urllib.error import HTTPError
from urllib.request import Request, ProxyHandler, build_opener
from uuid import uuid4

from benchmarks.model_transport import openclaw_call
from orchestrator.pilot_sandbox import run_fixture

MODEL = 'qwen4:35b-a3b-q4_K_M'
MANIFEST = '2590105c1e3ff8b0af8a47323af2ad954b1d4d547ff93b56ec765f9967d397cd'
CODES = (
    (
        'intervals',
        'Write exactly one Python function def merge_intervals(intervals):. Given pairs '
        'of integer endpoints, return a list of sorted tuples merging overlapping or touching '
        'closed intervals. Return [] for empty input. Do not mutate the input. Use no imports. '
        'Return only Python source.',
        '''self.assertEqual(merge_intervals([(8, 10), (2, 4), (4, 6), (5, 8), (12, 13)]), [(2, 10), (12, 13)])
        self.assertEqual(merge_intervals([]), [])
        self.assertEqual(merge_intervals([(-5, -3), (-4, 0), (0, 0)]), [(-5, 0)])
        original = [[3, 4], [1, 2], [1, 2]]
        self.assertEqual(merge_intervals(original), [(1, 2), (3, 4)])
        self.assertEqual(original, [[3, 4], [1, 2], [1, 2]])''',
        'merge_intervals', 'intervals'
    ),
    (
        'window',
        'Write exactly one Python function def longest_unique_span(text):. Return the '
        'maximum length of a contiguous substring with no repeated Unicode code point, '
        'using O(n) time and treating case as distinct. Return 0 for an empty string. '
        'Use no imports. Return only Python source.',
        '''self.assertEqual(longest_unique_span("abba"), 2)
        self.assertEqual(longest_unique_span(""), 0)
        self.assertEqual(longest_unique_span("é🐈ß🐈漢A"), 4)
        self.assertEqual(longest_unique_span("abcabcbb"), 3)
        self.assertEqual(longest_unique_span("aAàA"), 3)
        self.assertEqual(longest_unique_span("x" * 50000 + "y"), 2)''',
        'longest_unique_span', 'text'
    ),
)
SAFE_CALLS = {'dict', 'enumerate', 'len', 'list', 'max', 'min', 'range', 'reversed', 'set',
              'sorted', 'str', 'tuple', 'zip'}
SAFE_METHODS = {'add', 'append', 'clear', 'get', 'pop', 'sort', 'update'}
TOOL = {
    'type': 'function',
    'function': {
        'name': 'read_fixture_temperature',
        'description': 'Read the measured Celsius temperature of a synthetic fixture.',
        'parameters': {
            'type': 'object', 'properties': {'fixture': {'type': 'string'}},
            'required': ['fixture'], 'additionalProperties': False,
        },
    },
}


def local_api(port, endpoint, body=None, timeout=5):
    opener = build_opener(ProxyHandler({}))
    request = Request(f'http://127.0.0.1:{port}/api/{endpoint}',
                      data=None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type': 'application/json'})
    with opener.open(request, timeout=timeout) as response:
        return json.load(response)


def sample():
    mem = {}
    for line in Path('/proc/meminfo').read_text().splitlines():
        key, value = line.split(':', 1)
        if key in {'MemAvailable', 'MemTotal', 'SwapFree', 'SwapTotal'}:
            mem[key] = int(value.split()[0])
    swap = {}
    for line in Path('/proc/vmstat').read_text().splitlines():
        key, value = line.split()
        if key in {'pswpin', 'pswpout'}:
            swap[key] = int(value)
    gpu = subprocess.run(['nvidia-smi', '--query-gpu=memory.used,memory.total',
                          '--format=csv,noheader,nounits'], check=True, capture_output=True,
                         text=True, timeout=5)
    used, total = map(int, gpu.stdout.strip().split(','))
    return {'at': time.time(), **mem, **swap, 'vram_used_mib': used, 'vram_total_mib': total}


def check_candidate(text, name, parameter):
    match = re.fullmatch(r'\s*```(?:python)?[ \t]*\n([\s\S]+?)\n```\s*', text)
    code = match[1] if match else text.strip()
    module = ast.parse(code)
    if len(module.body) != 1 or not isinstance(module.body[0], ast.FunctionDef):
        raise ValueError('Expected a single top-level synchronous function')
    fn = module.body[0]
    signature = ast.parse(f'def {name}({parameter}): pass').body[0]
    if fn.name != name or fn.decorator_list or fn.returns or ast.dump(fn.args) != ast.dump(signature.args):
        raise ValueError('Function name or signature differs from the prompt')
    for node in ast.walk(fn):
        if isinstance(node, (ast.Import, ast.ImportFrom, ast.ClassDef, ast.Global, ast.Nonlocal,
                             ast.AsyncFunctionDef, ast.With, ast.AsyncWith)):
            raise ValueError(f'Unsupported construct {type(node).__name__}')
        if isinstance(node, ast.FunctionDef) and node is not fn:
            raise ValueError('Nested function definition')
        if isinstance(node, ast.Name) and node.id.startswith('_') and node.id != '_':
            raise ValueError('Private name')
        if isinstance(node, ast.Attribute) and node.attr not in SAFE_METHODS:
            raise ValueError('Unsupported attribute')
        if isinstance(node, ast.Call):
            callee = node.func
            if not (isinstance(callee, ast.Name) and callee.id in SAFE_CALLS
                    or isinstance(callee, ast.Attribute) and callee.attr in SAFE_METHODS):
                raise ValueError('Unsupported call')
    return (code + '\n').encode()


def save(path, record):
    path.write_text(json.dumps(record, indent=2, ensure_ascii=False) + '\n')


def check_openclaw(port, out):
    def backend(endpoint, body=None):
        return local_api(port, endpoint.removeprefix('/api/'), body, timeout=220)

    @contextmanager
    def stream(body):
        request = Request(f'http://127.0.0.1:{port}/api/chat', data=json.dumps(body).encode(),
                          headers={'Content-Type': 'application/json'})
        with build_opener(ProxyHandler({})).open(request, timeout=220) as response:
            yield response

    folder = out / 'openclaw'
    folder.mkdir(mode=0o700)
    if local_api(11434, 'ps').get('models'):
        raise RuntimeError('Another model residency prevents the OpenClaw compatibility check')
    reply, provider = openclaw_call(folder, MODEL, 'Reply with exactly the single word READY.',
                                   backend=backend, stream=stream)
    return {'passed': reply.strip() == 'READY', 'context_requested': 16384,
            'input_tokens': provider.get('prompt_eval_count'), 'output_tokens': provider.get('eval_count')}


def call(port, out, label, messages, context=4096, tokens=600, tools=None, think=False):
    request = {'model': MODEL, 'messages': messages, 'stream': False, 'think': think,
               'keep_alive': '3m',
               'options': {'num_ctx': context, 'num_predict': tokens, 'temperature': 0}}
    if tools:
        request['tools'] = tools
    save(out / f'{label}.request.json', request)
    before = sample()
    baseline_swap = before['pswpout']
    samples = [before]
    started = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(local_api, port, 'chat', request, 240)
        last_status = 0
        status = {}
        while not pending.done():
            time.sleep(0.75)
            reading = sample()
            samples.append(reading)
            if reading['MemAvailable'] < (1200 * 1024) or reading['pswpout'] - baseline_swap > 131072:
                subprocess.run(['systemctl', '--user', 'stop', 'asrlab-qwen4-evaluation.service'],
                               check=False, timeout=18)
                raise RuntimeError('Evaluation stopped at the RAM or swap-pressure threshold')
            if time.monotonic() - last_status >= 4:
                if local_api(11434, 'ps').get('models'):
                    subprocess.run(['systemctl', '--user', 'stop', 'asrlab-qwen4-evaluation.service'],
                                   check=False, timeout=18)
                    raise RuntimeError('An existing service model was loaded during the isolated trial')
                status = local_api(port, 'ps')
                last_status = time.monotonic()
        try:
            reply = pending.result()
        except HTTPError as error:
            save(out / f'{label}.error.json',
                 {'status': error.code, 'body': error.read(16384).decode(errors='replace')})
            save(out / f'{label}.resources.json', samples)
            raise
    wall = time.monotonic() - started
    final_status = local_api(port, 'ps')
    save(out / f'{label}.response.json', reply)
    save(out / f'{label}.resources.json', samples)
    save(out / f'{label}.allocation.json', final_status if final_status.get('models') else status)
    elapsed = reply.get('eval_duration', 0)
    metrics = {
        'context_requested': context, 'elapsed_seconds': wall, 'model_load_ns': reply.get('load_duration'),
        'input_tokens': reply.get('prompt_eval_count'), 'output_tokens': reply.get('eval_count'),
        'decode_tokens_per_second': reply.get('eval_count', 0) * 1e9 / elapsed if elapsed else None,
        'minimum_available_ram_kib': min(row['MemAvailable'] for row in samples),
        'peak_used_ram_kib': max(row['MemTotal'] - row['MemAvailable'] for row in samples),
        'peak_used_vram_mib': max(row['vram_used_mib'] for row in samples),
        'swap_in_pages': samples[-1]['pswpin'] - before['pswpin'],
        'swap_out_pages': samples[-1]['pswpout'] - before['pswpout'],
    }
    print(label, json.dumps(metrics), flush=True)
    return reply, metrics


def main(port, out):
    out.mkdir(mode=0o700)
    summary = {}
    try:
        observed = {m['name']: m['digest'] for m in local_api(port, 'tags')['models']}
        if observed != {MODEL: MANIFEST} or local_api(11434, 'ps').get('models'):
            raise ValueError('Isolated registry digest or single-model preflight failed')
        info = local_api(port, 'show', {'model': MODEL}, 15)
        caps = info.get('capabilities', [])
        save(out / 'model.json', {'manifest': MANIFEST, 'capabilities': caps, 'details': info.get('details')})
        result, summary['smoke'] = call(port, out, 'smoke', [
            {'role': 'user', 'content': 'Reply with exactly the single word READY.'}], tokens=64)
        summary['smoke']['passed'] = result['message']['content'].strip() == 'READY'
        for label, prompt, assertions, name, parameter in CODES:
            result, summary[label] = call(port, out, label, [{'role': 'user', 'content': prompt}], context=16384)
            try:
                candidate = check_candidate(result['message']['content'], name, parameter)
            except (SyntaxError, ValueError) as error:
                summary[label].update(passed=False, source_rejection=str(error))
                continue
            (out / f'{label}.py').write_bytes(candidate)
            fixture = (
                'import sys\nimport unittest\nsys.path.insert(0, "/inputs/app")\n'
                f'from candidate import {name}\n'
                f'class Acceptance(unittest.TestCase):\n    def test_contract(self):\n        {assertions}\n'
            ).encode()
            (out / f'{label}.fixture.txt').write_bytes(fixture)
            receipt = run_fixture({'candidate.py': candidate}, fixture, None, uuid4().hex,
                                  out / f'{label}.sandbox.log')
            summary[label].update(passed=receipt['exit_code'] == 0, sandbox=receipt)
        history = [{'role': 'user', 'content': 'Use the supplied tool to read fixture VALVE-17. '
                    'After you receive the result, answer with the temperature only.'}]
        response, summary['tool_call'] = call(port, out, 'tool_call', history, tools=[TOOL])
        message = response['message']
        calls = message.get('tool_calls') or []
        valid = len(calls) == 1 and calls[0]['function'].get('name') == TOOL['function']['name']
        valid = valid and calls[0]['function'].get('arguments') == {'fixture': 'VALVE-17'}
        summary['tool_call']['passed'] = valid
        if valid:
            history.extend([message, {'role': 'tool', 'tool_name': TOOL['function']['name'],
                                      'content': '{"temperature_c": 23}'}])
            answer, summary['tool_result'] = call(port, out, 'tool_result', history, tools=[TOOL])
            summary['tool_result']['passed'] = bool(re.fullmatch(
                r'23(?:\s*°?\s*C(?:elsius)?)?\.?', answer['message']['content'].strip(), re.I
            )) and not answer['message'].get('tool_calls')
        summary['openclaw'] = check_openclaw(port, out)
    finally:
        save(out / 'summary.json', summary)
        save(out / 'sha256.json', {str(p.relative_to(out)): sha256(p.read_bytes()).hexdigest()
                                  for p in sorted(out.rglob('*')) if p.is_file()})
    required = {'smoke', 'intervals', 'window', 'tool_call', 'tool_result', 'openclaw'}
    return 0 if required <= summary.keys() and all(summary[key]['passed'] for key in required) else 1


if __name__ == '__main__':
    raise SystemExit(main(int(sys.argv[1]), Path(sys.argv[2])))
