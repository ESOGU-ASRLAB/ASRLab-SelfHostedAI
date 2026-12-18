"""Pull the pinned ASRLab models through the local Ollama API and log progress."""

import argparse
from datetime import datetime
import hashlib
import json
import msvcrt
import tempfile
from itertools import count
from pathlib import Path
import re
from shutil import disk_usage
from time import monotonic, sleep
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener


ROOT = Path(__file__).resolve().parent
LOG_DIR = ROOT / "model-downloads"
GIB = 2**30
RESERVE = 15 * GIB
API = "http://127.0.0.1:11434"
OPENER = build_opener(ProxyHandler({}))
MODELS = {
    "qwen2.5-coder:7b": "dae161e27b0e90dd1856c8bb3209201fd6736d8eb66298e75ed87571486f4364",
    "nemotron-3.5-lightning:30b-a3b-q4_K_M": "e7a64ff15fb174c42b4f463e5c888c4f2c7b9cabf9e8d65a1c0874405426c1b2",
    "qwen4:35b-a3b-q4_K_M": "2590105c1e3ff8b0af8a47323af2ad954b1d4d547ff93b56ec765f9967d397cd",
    "qwen2.5-coder:14b": "9ec8897f747e246e970bc5cfdda85d22f1123dc2e3d34978a010a75968716849",
}


def log(message):
    stamp = datetime.now().astimezone().isoformat(timespec="seconds")
    line = f"{stamp} {message}"
    with (LOG_DIR / "ilerleme.log").open("a", encoding="utf-8") as stream:
        stream.write(line + "\n")
    print(line, flush=True)


def installed():
    with OPENER.open(f"{API}/api/tags", timeout=8) as response:
        return {row["name"]: row["digest"] for row in json.load(response)["models"]}


def manifest(tag, expected):
    path = ROOT / "registry-manifests" / (tag.replace(":", "--") + ".json")
    if path.stat().st_size > 64 * 1024:
        raise ValueError(f"{tag}: unexpected manifest size")
    contents = path.read_bytes()
    if hashlib.sha256(contents).hexdigest() != expected:
        raise ValueError(f"{tag}: manifest SHA-256 mismatch")
    data = json.loads(contents)
    layers = {}
    for layer in [data["config"], *data["layers"]]:
        digest, size = layer["digest"], layer["size"]
        if not re.fullmatch(r"sha256:[a-f0-9]{64}", digest) or not isinstance(size, int) or size < 1:
            raise ValueError(f"{tag}: invalid layer metadata")
        layers[digest] = size
    return layers


def native_spans(blob, size):
    spans = []
    partial = blob.with_name(blob.name + "-partial")
    if partial.is_file() and partial.stat().st_size == size:
        for part in blob.parent.glob(blob.name + "-partial-*"):
            if not part.is_file() or part.stat().st_size > 4096:
                continue
            try:
                with part.open("rb") as stream:
                    metadata = stream.read(4097)
                if len(metadata) > 4096:
                    continue
                value = {key.casefold(): data for key, data in json.loads(metadata).items()}
                offset = value["offset"]
                length = value["size"]
                completed = value["completed"]
                if all(type(item) is int for item in (offset, length, completed)):
                    if 0 <= offset < size and 0 < completed <= length <= size - offset:
                        spans.append((offset, offset + completed))
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
    merged = []
    for start, end in sorted(spans):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(end, merged[-1][1]))
        else:
            merged.append((start, end))
    return partial, merged


def completed_bytes(blob_dir, digest, size):
    blob = blob_dir / digest.replace(":", "-")
    if blob.is_file() and blob.stat().st_size == size:
        return size
    _, spans = native_spans(blob, size)
    return sum(end - start for start, end in spans)


def pull(tag, layers, model_store, initial):
    payload = json.dumps({"model": tag, "stream": True}).encode("utf-8")
    request = Request(f"{API}/api/pull", data=payload, headers={"Content-Type": "application/json"})
    bytes_by_digest = initial.copy()
    total = sum(layers.values())
    last_progress = last_report = monotonic()
    phase = None
    with OPENER.open(request, timeout=45) as response:
        for line in response:
            update = json.loads(line)
            if update.get("error"):
                reason = re.sub(r"https?://\S+", "[URL]", update["error"].splitlines()[0])
                raise RuntimeError(reason[:320])
            status = update.get("status", "")
            digest = update.get("digest", "")
            complete = update.get("completed")
            now = monotonic()
            if digest in layers and isinstance(complete, int):
                complete = min(complete, layers[digest])
                if complete > bytes_by_digest[digest]:
                    bytes_by_digest[digest] = complete
                    last_progress = now
            elif status in {"verifying sha256 digest", "writing manifest"} and status != phase:
                last_progress = now
            if status != phase and not status.startswith("pulling sha256:"):
                if status in {"pulling manifest", "verifying sha256 digest", "writing manifest"}:
                    log(f"[AŞAMA] {tag} · {status}")
                phase = status
            if status == "success":
                return
            if now - last_report >= 10:
                current = sum(bytes_by_digest.values())
                log(f"[İNDİRİLİYOR] {tag} · {current/GIB:.2f}/{total/GIB:.2f} GiB · %{100*current/total:.1f}")
                last_report = now
                if disk_usage(model_store).free < RESERVE:
                    raise OSError("15 GiB boş alan sınırına ulaşıldı")
            if now - last_progress >= 150:
                raise TimeoutError("150 saniyedir model verisi ilerlemedi")
    raise RuntimeError("Ollama indirme onayı vermeden bağlantıyı kapattı")


def install_staged_manifest(tag, expected, layers, model_store):
    original = ROOT / "registry-manifests" / (tag.replace(":", "--") + ".json")
    body = original.read_bytes()
    if hashlib.sha256(body).hexdigest() != expected:
        raise ValueError(f"{tag}: manifest SHA-256 mismatch")

    repo, version = tag.split(":", 1)
    target = model_store / "manifests" / "registry.ollama.ai" / "library" / repo / version
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{tag}: different local manifest was preserved")
        return

    for digest, size in layers.items():
        layer = model_store / "blobs" / digest.replace(":", "-")
        if not layer.is_file() or layer.stat().st_size != size:
            raise OSError(f"{tag}: layer is incomplete ({digest})")
        with layer.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if f"sha256:{actual}" != digest:
            raise ValueError(f"{tag}: layer SHA-256 mismatch ({digest})")

    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=target.parent, prefix=".verified-", delete=False) as staging:
        staging.write(body)
        pending = Path(staging.name)
    try:
        pending.rename(target)
    except FileExistsError:
        pending.unlink()
        if hashlib.sha256(target.read_bytes()).hexdigest() != expected:
            raise ValueError(f"{tag}: different local manifest was preserved")


def staged_layer_bytes(blob_dir, digest, size):
    from asrlab_model_ranges import CHUNK

    blob = blob_dir / digest.replace(":", "-")
    staged = blob.with_name(blob.name + ".asrlab-download")
    checkpoint = blob.with_name(blob.name + ".asrlab-progress.json")
    if not staged.is_file() or not checkpoint.is_file():
        return 0
    checked = json.loads(checkpoint.read_text(encoding="ascii")).get("chunks", [])
    indices = {i for i in checked if type(i) is int and 0 <= i * CHUNK < size}
    return sum(min(CHUNK, size - i * CHUNK) for i in indices)


def run(model_store, range_download, retry_connection=False):
    tags = installed()
    blobs = model_store / "blobs"
    failed = []
    for tag, expected in MODELS.items():
        if tags.get(tag) == expected:
            log(f"[KURULU] {tag} · SHA-256 eşleşiyor")
            continue
        if tag in tags:
            log(f"[BEKLİYOR] {tag} · mevcut etiketin özeti farklı, mevcut model korundu")
            failed.append(tag)
            continue
        layers = manifest(tag, expected)
        for attempt in count(1):
            initial = {digest: completed_bytes(blobs, digest, size) for digest, size in layers.items()}
            if range_download:
                initial = {
                    digest: max(initial[digest], staged_layer_bytes(blobs, digest, size))
                    for digest, size in layers.items()
                }
            missing = sum(layers.values()) - sum(initial.values())
            free = disk_usage(model_store).free
            if free - missing < RESERVE:
                gap = (RESERVE + missing - free) / GIB
                log(f"[YER YETERSİZ] {tag} · 15 GiB rezerv için {gap:.2f} GiB daha gerekiyor")
                failed.append(tag)
                break
            log(f"[BAŞLADI] {tag} · {missing/GIB:.2f} GiB kaldı · {'bağlantı denemesi ' + str(attempt) if retry_connection else 'deneme ' + str(attempt) + '/3'}")
            try:
                if range_download:
                    from asrlab_model_ranges import stage_layers

                    stage_layers(tag, layers, model_store, native_spans, log, RESERVE)
                    install_staged_manifest(tag, expected, layers, model_store)
                else:
                    pull(tag, layers, model_store, initial)
                tags = installed()
                if tags.get(tag) != expected:
                    log(f"[DOĞRULANAMADI] {tag} · kurulu manifest özeti beklenen değerle eşleşmedi")
                    failed.append(tag)
                else:
                    log(f"[TAMAMLANDI] {tag} · SHA-256 eşleşiyor")
                break
            except (OSError, URLError, RuntimeError) as error:
                log(f"[TEKRAR] {tag} · {error}")
                if retry_connection and isinstance(error, (TimeoutError, URLError)):
                    delay = min(45 * attempt, 180)
                    log(f"[WAIT FOR CONNECTION] {tag} retry in {delay}s; partial data preserved")
                    sleep(delay)
                    continue
                if attempt >= 3:
                    failed.append(tag)
                    break
                sleep(15 * attempt)
    log("[BİTTİ] " + ("Eksik: " + ", ".join(failed) if failed else "Dört model de doğrulandı."))
    return bool(failed)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model-store", type=Path, required=True)
    parser.add_argument("--range-download", action="store_true")
    parser.add_argument("--retry-connection", action="store_true")
    args = parser.parse_args()
    LOG_DIR.mkdir(exist_ok=True)
    with (LOG_DIR / "queue.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("A model download queue is already running.")
        try:
            raise SystemExit(run(args.model_store, args.range_download, args.retry_connection))
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


if __name__ == "__main__":
    main()

