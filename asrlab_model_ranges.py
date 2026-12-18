"""Download approved Ollama blobs in verified resumable HTTP ranges on Windows."""

from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import nullcontext
from functools import partial
import hashlib
import json
import os
from pathlib import Path
from shutil import disk_usage
import subprocess
from time import monotonic, sleep


CHUNK = 16 * 1024**2
WORKERS = 6
GIB = 1024**3
CURL = Path(os.environ["SystemRoot"]) / "System32" / "curl.exe"


def fetch_range(url, temporary, start, end, size):
    """Resume a range only when the server confirms its exact offset and length."""
    for attempt in range(5):
        have = temporary.stat().st_size if temporary.is_file() else 0
        if have == end - start:
            return temporary
        offset = start + have
        target = temporary.with_suffix(".tail") if have else temporary
        expected = f"content-range: bytes {offset}-{end-1}/{size}".encode()
        process = subprocess.run(
            [str(CURL), "--disable", "--silent", "--fail", "--location",
             "--proto", "=https", "--proto-redir", "=https",
             "--connect-timeout", "8", "--max-time", "45",
             "--range", f"{offset}-{end-1}", "--dump-header", "-",
             "--output", str(target), url],
            capture_output=True, check=False, creationflags=subprocess.CREATE_NO_WINDOW,
        )
        length = target.stat().st_size if target.is_file() else 0
        if expected in process.stdout.lower().splitlines() and 0 < length <= end - offset:
            if have:
                with temporary.open("ab") as combined, target.open("rb") as tail:
                    combined.write(tail.read())
                target.unlink()
            if temporary.stat().st_size == end - start:
                return temporary
        else:
            target.unlink(missing_ok=True)
        sleep(min(2**attempt, 8))
    raise TimeoutError(f"Resmî sunucu {start}-{end-1} aralığını tamamlamadı")


def write_checkpoint(path, completed, reuse):
    pending = path.with_suffix(".tmp")
    pending.write_text(json.dumps({"chunks": sorted(completed), "reuse": reuse}), encoding="ascii")
    pending.replace(path)


def stage_blob(tag, digest, size, blob, native_spans, log, reserve, fetcher):
    if blob.is_file() and blob.stat().st_size == size:
        return
    stage = blob.with_name(blob.name + ".asrlab-download")
    state = blob.with_name(blob.name + ".asrlab-progress.json")
    raw = json.loads(state.read_text(encoding="ascii")) if state.is_file() and stage.is_file() else {}
    ranges = [(offset, min(offset + CHUNK, size)) for offset in range(0, size, CHUNK)]
    completed = {i for i in raw.get("chunks", []) if type(i) is int and 0 <= i < len(ranges)}
    reuse = raw.get("reuse", True)
    native, spans = native_spans(blob, size)
    if stage.is_file() and stage.stat().st_size > size:
        raise OSError("Beklenmeyen geçici model dosyası boyutu")
    repo, _ = tag.split(":", 1)
    url = f"https://registry.ollama.com/v2/library/{repo}/blobs/{digest}"
    started = last_report = monotonic()
    seeded = 0
    with stage.open("r+b" if stage.exists() else "w+b") as output:
        if not raw and reuse and spans:
            with native.open("rb") as source:
                for i, (start, end) in enumerate(ranges):
                    if any(left <= start and right >= end for left, right in spans):
                        source.seek(start)
                        data = source.read(end - start)
                        if len(data) == end - start:
                            output.seek(start)
                            output.write(data)
                            completed.add(i)
                            seeded += len(data)
            output.flush()
            write_checkpoint(state, completed, reuse)
        if seeded:
            log(f"[DEVAM] {tag} · eski indirmeden {seeded/GIB:.2f} GiB yeniden kullanılıyor")
        written = sum(ranges[i][1] - ranges[i][0] for i in completed)
        initial = written
        waiting = [i for i in range(len(ranges)) if i not in completed]
        with ThreadPoolExecutor(max_workers=WORKERS) as workers:
            for offset in range(0, len(waiting), WORKERS):
                if disk_usage(blob.parent).free < reserve + WORKERS * CHUNK:
                    raise OSError("15 GiB boş alan sınırına ulaşıldı")
                batch = waiting[offset:offset + WORKERS]
                futures = {
                    workers.submit(
                        fetcher, url, stage.with_name(f"{stage.name}.{i}.part"), *ranges[i], size
                    ): i
                    for i in batch
                }
                for future in as_completed(futures):
                    i = futures[future]
                    part = future.result()
                    start, end = ranges[i]
                    data = part.read_bytes()
                    if len(data) != end - start:
                        raise IOError("Aralık boyutu doğrulanamadı")
                    output.seek(start)
                    output.write(data)
                    output.flush()
                    completed.add(i)
                    write_checkpoint(state, completed, reuse)
                    part.unlink()
                    written += len(data)
                    now = monotonic()
                    if now - last_report >= 10 or written == size:
                        speed = (written - initial) / max(now - started, 1) / 1024**2
                        log(f"[İNDİRİLİYOR] {tag} · {written/GIB:.2f}/{size/GIB:.2f} GiB · %{100*written/size:.1f} · {speed:.1f} MiB/sn")
                        last_report = now
    log(f"[SHA-256] {tag} · {digest[7:19]}")
    with stage.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    if f"sha256:{actual}" != digest:
        write_checkpoint(state, set(), False)
        raise RuntimeError("Dosyanın SHA-256 özeti uyuşmadı; mevcut Ollama dosyaları korundu")
    stage.replace(blob)
    state.unlink(missing_ok=True)


def stage_layers(tag, layers, model_store, native_spans, log, reserve):
    use_httpx = os.environ.get("ASRLAB_RANGE_TRANSPORT") == "httpx"
    context = nullcontext()
    if use_httpx:
        from model_http_ranges import fetch_bytes, open_range_client

        def fetch_with_client(client, url, temporary, start, end, size):
            have = temporary.stat().st_size if temporary.is_file() else 0
            if have > end - start:
                raise OSError("Saved Ollama range exceeds expected size")
            if have < end - start:
                data = fetch_bytes(client, url, start + have, end, size)
                with temporary.open("ab") as part:
                    part.write(data)
            return temporary

        context = open_range_client()
    with context as client:
        fetcher = partial(fetch_with_client, client) if use_httpx else fetch_range
        blobs = model_store / "blobs"
        for digest, size in layers.items():
            stage_blob(tag, digest, size, blobs / digest.replace(":", "-"), native_spans, log, reserve, fetcher)

