"""Fetch a pinned Ollama registry manifest's blobs into an isolated model store."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from urllib.parse import urlsplit

REGISTRY = 'https://registry.ollama.com/v2/library/qwen4'
MANIFEST_SHA256 = '2590105c1e3ff8b0af8a47323af2ad954b1d4d547ff93b56ec765f9967d397cd'
CHUNK_SIZE = 64 * 1024**2
RUNTIME_URL = 'https://github.com/ollama/ollama/releases/download/v0.40.21/ollama-linux-amd64.tar.zst'
RUNTIME_API_URL = 'https://api.github.com/repos/ollama/ollama/releases/assets/830550325'
RUNTIME_SIZE = 1678084821
RUNTIME_SHA256 = 'cd138f8e33433ad7d5c227859e7dc04f6333e69fb1ad1729da5d972602064d7b'


def curl_range(url, path, start, end, size, timeout):
    remainder = path.with_suffix('.tail')
    full_bytes = end - start + 1
    for attempt in range(3):
        have = path.stat().st_size if path.exists() else 0
        if have == full_bytes:
            return
        if have > full_bytes:
            path.unlink()
            have = 0
        offset = start + have
        target = remainder if have else path
        headers = ['-H', 'Accept: application/octet-stream'] if url == RUNTIME_API_URL else []
        result = subprocess.run(
            ['curl', '--disable', '--proto', '=https', '--proto-redir', '=https',
             '--silent', '--show-error', '--fail', '--location', '--connect-timeout', '15',
             '--max-time', str(timeout), '--range', f'{offset}-{end}', '--dump-header', '-',
             *headers, '--output', str(target), url],
            check=False, capture_output=True, text=True,
        )
        expected = f'content-range: bytes {offset}-{end}/{size}'
        if (expected in result.stdout.lower().splitlines() and target.is_file()
                and 0 < target.stat().st_size <= full_bytes - have):
            if have:
                with target.open('rb') as source, path.open('ab') as destination:
                    shutil.copyfileobj(source, destination)
            if path.stat().st_size == full_bytes:
                remainder.unlink(missing_ok=True)
                return
        elif not have:
            path.unlink(missing_ok=True)
        remainder.unlink(missing_ok=True)
        time.sleep(2**attempt)
    raise RuntimeError(f'The registry did not return expected bytes {start}–{end}')


def hash_file(path):
    hasher = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(4 * 1024**2), b''):
            hasher.update(block)
    return hasher.hexdigest()


def fetch(area, blob, url, digest, size, workers=16, chunk_size=CHUNK_SIZE, timeout=360):
    if blob.is_file() and blob.stat().st_size == size and hash_file(blob) == digest:
        return
    stage_name = digest if chunk_size == CHUNK_SIZE else f'{digest}-{chunk_size}'
    stage = area / 'download-parts' / stage_name
    stage.mkdir(parents=True, mode=0o700, exist_ok=True)
    ranges = [(start, min(size, start + chunk_size) - 1) for start in range(0, size, chunk_size)]

    def download(span):
        start, end = span
        path = stage / f'{start:012d}.chunk'
        if not path.is_file() or path.stat().st_size != end - start + 1:
            temporary = path.with_suffix('.part')
            curl_range(url, temporary, start, end, size, timeout)
            temporary.replace(path)
        return path

    print(f'Fetching {digest[:12]} ({size} bytes, {len(ranges)} ranges)', flush=True)
    partial = blob.with_suffix('.staged')
    try:
        with ThreadPoolExecutor(max_workers=workers) as pool, partial.open('wb') as output:
            hasher = hashlib.sha256()
            for index, path in enumerate(pool.map(download, ranges), 1):
                with path.open('rb') as stream:
                    for data in iter(lambda: stream.read(4 * 1024**2), b''):
                        hasher.update(data)
                        output.write(data)
                if index % 16 == 0:
                    print(f'{digest[:12]}: verified range response for {index}/{len(ranges)} ranges', flush=True)
        if partial.stat().st_size != size or hasher.hexdigest() != digest:
            raise ValueError(f'Blob {digest} failed size or SHA-256 verification')
        partial.replace(blob)
        for path in stage.glob('*.chunk'):
            path.unlink()
        stage.rmdir()
        print(f'Verified SHA-256 for {digest}', flush=True)
    finally:
        partial.unlink(missing_ok=True)


def fetch_blob(area, row):
    digest = row['digest'].removeprefix('sha256:')
    size = row['size']
    if not re.fullmatch('[a-f0-9]{64}', digest) or not isinstance(size, int) or size <= 0:
        raise ValueError('Invalid registry manifest entry')
    blob = area / 'models' / 'blobs' / f'sha256-{digest}'
    fetch(area, blob, f'{REGISTRY}/blobs/sha256:{digest}', digest, size)


def runtime(area):
    archive = area / 'ollama-linux-amd64.tar.zst'
    chunk_size = 8 * 1024**2
    if archive.is_file() and archive.stat().st_size < RUNTIME_SIZE:
        stage = area / 'download-parts' / f'{RUNTIME_SHA256}-{chunk_size}'
        stage.mkdir(parents=True, mode=0o700, exist_ok=True)
        with archive.open('rb') as stream:
            for start in range(0, archive.stat().st_size // chunk_size * chunk_size, chunk_size):
                path = stage / f'{start:012d}.chunk'
                data = stream.read(chunk_size)
                if not path.exists():
                    path.write_bytes(data)
    response = subprocess.run(
        ['curl', '--disable', '--proto', '=https', '-fsS', '--max-time', '20',
         '-H', 'Accept: application/octet-stream', '--dump-header', '-', '--output', '/dev/null',
         RUNTIME_API_URL], check=True, capture_output=True, text=True,
    )
    location = next((line.partition(':')[2].strip() for line in response.stdout.splitlines()
                     if line.lower().startswith('location:')), RUNTIME_URL)
    mirror = urlsplit(location)
    if mirror.scheme != 'https' or mirror.hostname not in {'github.com', 'release-assets.githubusercontent.com'}:
        raise ValueError('Unexpected runtime release asset endpoint')
    fetch(area, archive, location, RUNTIME_SHA256, RUNTIME_SIZE,
          workers=24, chunk_size=chunk_size, timeout=300)


def main(area):
    area = Path(area)
    raw = (area / 'registry-pinned.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError('Wrong Ollama manifest digest')
    manifest = json.loads(raw)
    (area / 'models' / 'blobs').mkdir(mode=0o700, exist_ok=True)
    for row in sorted([manifest['config'], *manifest['layers']], key=lambda row: -row['size']):
        fetch_blob(area, row)
    tag = area / 'models/manifests/registry.ollama.ai/library/qwen4/35b-a3b-q4_K_M'
    tag.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    tag.write_bytes(raw)
    print(f'Installed isolated Qwen4 manifest {MANIFEST_SHA256}', flush=True)


if __name__ == '__main__':
    if sys.argv[1] == '--runtime':
        runtime(Path(sys.argv[2]))
    else:
        main(sys.argv[1])
