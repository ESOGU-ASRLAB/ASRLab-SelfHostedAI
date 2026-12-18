"""Verify an exact Ollama model-store copy, including blob digests and link topology."""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys


def digest_file(path):
    hasher = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(8 * 1024**2), b''):
            hasher.update(block)
    return hasher.hexdigest()


def tree(root):
    entries = {}
    inodes = {}
    root_device = root.stat().st_dev
    blobs = 0
    hashed_bytes = 0
    for path in [root, *sorted(root.rglob('*'))]:
        relative = path.relative_to(root).as_posix()
        metadata = path.lstat()
        if metadata.st_dev != root_device:
            raise ValueError(f'Cross-filesystem model entry {relative}')
        mode = metadata.st_mode
        xattrs = {
            name: hashlib.sha256(os.getxattr(path, name, follow_symlinks=False)).hexdigest()
            for name in os.listxattr(path, follow_symlinks=False)
        }
        row = {'mode': mode, 'uid': metadata.st_uid, 'gid': metadata.st_gid, 'xattrs': xattrs}
        if stat.S_ISREG(mode):
            previous = inodes.get(metadata.st_ino)
            if previous is None:
                digest = digest_file(path)
                inodes[metadata.st_ino] = (relative, digest)
                hashed_bytes += metadata.st_size
            else:
                row['hardlink'], digest = previous
            row.update(size=metadata.st_size, sha256=digest)
            blob = re.fullmatch(r'blobs/sha256-([0-9a-f]{64})', relative)
            if blob:
                blobs += 1
                if digest != blob[1]:
                    raise ValueError(f'Content-addressed blob has the wrong digest at {relative}')
        elif stat.S_ISLNK(mode):
            row['link'] = os.readlink(path)
            if Path(row['link']).is_absolute():
                raise ValueError(f'Absolute model link cannot be retained at {relative}')
            row['target'] = path.resolve(strict=True).relative_to(root).as_posix()
        elif not stat.S_ISDIR(mode):
            raise ValueError(f'Unsupported model entry {relative}')
        entries[relative] = row
    if not blobs:
        raise ValueError('The store contains no verified model blobs')
    return {'entries': entries, 'blobs': blobs, 'bytes_hashed': hashed_bytes}


def main(source, destination, receipt):
    original = tree(Path(source))
    copy = tree(Path(destination))
    changes = sorted(
        path for path in original['entries'].keys() | copy['entries'].keys()
        if original['entries'].get(path) != copy['entries'].get(path)
    )
    record = {'source': source, 'destination': destination, 'different_entries': changes,
              'source_verification': original, 'destination_verification': copy}
    Path(receipt).write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    if changes:
        raise ValueError(f'Model store comparison failed on {len(changes)} entries')
    print(f"Verified {original['blobs']} content-addressed blobs, "
          f"{len(original['entries'])} paths and {original['bytes_hashed']} bytes per store.")


if __name__ == '__main__':
    main(*sys.argv[1:])
