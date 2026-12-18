"""Archive Ollama tag metadata and verify pinned manifest bytes without reading weights."""
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import sys
import tarfile
from urllib.request import ProxyHandler, build_opener

MODEL_ROOT = '/var/lib/ollama/models'
LIMIT = 1024 * 1024
DIGEST = re.compile(r'[a-f0-9]{64}')
BLOB = re.compile(r'blobs/sha256-([a-f0-9]{64})')
ROOTS = ('manifests', 'manifests-v2')
PINNED = {
    'qwen2.5-coder:14b': '9ec8897f747e246e970bc5cfdda85d22f1123dc2e3d34978a010a75968716849',
    'qwen2.5-coder:7b': 'dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364',
    'nemotron-3.5-lightning:30b-a3b-q4_K_M': 'e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2',
}


def privileged(*args):
    return subprocess.run(['sudo', '--', *args], check=True, capture_output=True, timeout=30).stdout


def bounded_blob(digest):
    if not DIGEST.fullmatch(digest):
        raise ValueError('Invalid local blob fingerprint')
    return privileged('/usr/bin/head', '-c', str(LIMIT + 1), MODEL_ROOT + '/blobs/sha256-' + digest)


def read_blob(digest, files, loader):
    if digest not in files:
        raw = loader(digest)
        if len(raw) > LIMIT or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError('Referenced manifest bytes are too large or failed SHA-256')
        if not isinstance(json.loads(raw), dict):
            raise ValueError('Referenced manifest is not a JSON object')
        files[digest] = raw
    return files[digest]


def manifest_bytes(archive, member, files, loader):
    if member.issym():
        target = member.linkname
        if target.startswith(MODEL_ROOT + '/'):
            target = target[len(MODEL_ROOT) + 1:]
        elif not target.startswith('/'):
            target = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), target))
        match = BLOB.fullmatch(target)
        if not match:
            raise ValueError('Tag symlink does not point to a content-addressed model-store blob')
        return read_blob(match[1], files, loader)
    if not (member.isfile() or member.islnk()):
        raise ValueError('Model tag is not a file')
    with archive.extractfile(member) as data:
        raw = data.read(LIMIT + 1)
    if len(raw) > LIMIT:
        raise ValueError('Named manifest exceeds the metadata size limit')
    return raw


def verify_tags(archive, expected, loader):
    blobs, results = {}, {}
    members = {member.name: member for member in archive.getmembers()}
    for tag, expected_digest in expected.items():
        model, variant = tag.split(':', 1)
        candidates = [
            f'{root}/{host}/library/{model}/{variant}'
            for root, hosts in (
                ('manifests-v2', ('ollama.com', 'registry.ollama.ai')),
                ('manifests', ('registry.ollama.ai', 'ollama.com')),
            )
            for host in hosts
        ]
        member = next((members[name] for name in candidates if name in members), None)
        if member is None:
            raise ValueError(f'Tag path missing for {tag}')
        raw = manifest_bytes(archive, member, blobs, loader)
        parent = json.loads(raw)
        if not isinstance(parent, dict):
            raise ValueError(f'Invalid named manifest for {tag}')
        parent_digest = hashlib.sha256(raw).hexdigest()
        accepted = {parent_digest}
        children = []
        if parent.get('mediaType') == 'application/vnd.ollama.manifest.list.v2+json':
            for child in parent['manifests']:
                ref = child.get('digest')
                if ref and ref.startswith('sha256:'):
                    digest = ref.removeprefix('sha256:')
                    read_blob(digest, blobs, loader)
                    accepted.add(digest)
                    children.append(digest)
        if expected_digest not in accepted:
            raise ValueError(f'{tag} archive does not match its pinned manifest digest')
        results[tag] = {'path': member.name, 'named_sha256': parent_digest,
                        'pinned_sha256': expected_digest, 'verified_child_blobs': children}
    return results, blobs


def main(folder):
    opener = build_opener(ProxyHandler({}))
    with opener.open('http://127.0.0.1:11434/api/tags', timeout=7) as reply:
        models = {row['name']: row['digest'] for row in json.load(reply)['models']}
    (folder / 'OLLAMA_REGISTRY_DIGESTS.json').write_text(json.dumps(models, indent=2) + '\n')
    if any(models.get(tag) != digest for tag, digest in PINNED.items()):
        raise ValueError('Local Ollama registry differs from the approved pinned model inventory')
    available = []
    for name in ROOTS:
        result = subprocess.run(['sudo', '--', '/usr/bin/test', '-d', MODEL_ROOT + '/' + name])
        if result.returncode == 0:
            available.append(name)
    if not available:
        raise ValueError('No readable Ollama manifest store')
    named = folder / 'OLLAMA_NAMED_MANIFESTS.tar'
    with named.open('xb') as output:
        subprocess.run(['sudo', '--', '/usr/bin/tar', '-C', MODEL_ROOT, '-cf', '-', *available],
                       check=True, stdout=output, timeout=30)
    with tarfile.open(named, 'r:') as archive:
        tags, blobs = verify_tags(archive, PINNED, bounded_blob)
    with tarfile.open(folder / 'OLLAMA_MANIFEST_BLOBS.tar', 'x:') as archive:
        for digest, raw in sorted(blobs.items()):
            info = tarfile.TarInfo(str(PurePosixPath('blobs', 'sha256-' + digest)))
            info.size, info.mode = len(raw), 0o600
            archive.addfile(info, io.BytesIO(raw))
    (folder / 'OLLAMA_MANIFEST_VERIFICATION.json').write_text(json.dumps(tags, indent=2) + '\n')
    print(f'Verified {len(tags)} pinned model manifest(s).')


if __name__ == '__main__':
    try:
        main(Path(sys.argv[1]))
    except (OSError, ValueError, KeyError, subprocess.SubprocessError, tarfile.TarError) as error:
        print(f'Ollama manifest check incomplete: {error}', file=sys.stderr)
        raise SystemExit(1)
