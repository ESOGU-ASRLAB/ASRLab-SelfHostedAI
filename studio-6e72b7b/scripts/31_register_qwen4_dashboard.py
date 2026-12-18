"""Register the accepted local Qwen4 tag and verify the authenticated overview."""
import json
import os
from pathlib import Path
import sys
from urllib.request import ProxyHandler, Request, build_opener

from benchmarks.qwen4_local_acceptance import MANIFEST, MODEL

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / 'configs/model_candidates.json'
AREA = Path('/srv/asrlab-data/qwen4-evaluation')


def overview():
    token = (ROOT / 'state/native_openclaw/dashboard.key').read_text().strip()
    request = Request('http://127.0.0.1:19001/api/overview',
                      headers={'Authorization': f'Bearer {token}'})
    with build_opener(ProxyHandler({})).open(request, timeout=10) as response:
        return json.load(response)


def atomic(path, body):
    staged = path.with_name(f'.{path.name}.qwen4-{os.getpid()}')
    try:
        with staged.open('xb') as output:
            output.write(body)
            output.flush()
            os.fsync(output.fileno())
        staged.chmod(path.stat().st_mode & 0o777)
        staged.replace(path)
    finally:
        staged.unlink(missing_ok=True)


def main(evidence, action):
    backup = evidence / 'model_candidates.before.json'
    if action == 'rollback':
        atomic(CONFIG, backup.read_bytes())
        return
    if action != 'register':
        raise ValueError('Expected register or rollback')
    suite = json.loads((evidence / 'acceptance/summary.json').read_bytes())
    gates = {'smoke', 'intervals', 'window', 'tool_call', 'tool_result', 'openclaw'}
    if not all(suite.get(gate, {}).get('passed') is True for gate in gates):
        raise ValueError('The acceptance checks are incomplete')
    previous = CONFIG.read_bytes()
    config = json.loads(previous)
    before = overview()['models']
    live = build_opener(ProxyHandler({}))
    with live.open('http://127.0.0.1:11434/api/tags', timeout=10) as response:
        digests = {item['name']: item['digest'] for item in json.load(response)['models']}
    if len(before) != 3 or 'Qwen4' in config['candidates'] or digests.get(MODEL) != MANIFEST:
        raise ValueError('Unexpected dashboard or local model state before registration')
    manifest = json.loads((AREA / 'registry-pinned.json').read_bytes())
    config['candidates']['Qwen4'] = {
        'architecture': 'qwen4exp',
        'declared_bytes': sum(row['size'] for row in [manifest['config'], *manifest['layers']]),
        'license': 'Apache-2.0',
        'manifest': manifest,
        'manifest_sha256': MANIFEST,
        'ollama_version': '0.40.21',
        'quantization': 'Q4_K_M',
        'source': 'https://ollama.com/library/qwen4:35b-a3b-q4_K_M',
        'tag': MODEL,
    }
    with backup.open('xb') as output:
        output.write(previous)
    try:
        atomic(CONFIG, (json.dumps(config, indent=2, sort_keys=True) + '\n').encode())
        after = overview()
        if after['models'] != [*before, MODEL] or MODEL not in after['model_timeouts']:
            raise ValueError('Dashboard did not publish the exact four selectable models')
        (evidence / 'dashboard-models.json').write_text(json.dumps(after['models'], indent=2) + '\n')
        print('Authenticated dashboard published four pinned local models.')
    except Exception:
        atomic(CONFIG, previous)
        raise


if __name__ == '__main__':
    main(Path(sys.argv[1]), sys.argv[2])
