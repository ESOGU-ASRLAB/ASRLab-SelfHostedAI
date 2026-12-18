"""Authenticated local text generation for the Studio conversation tab."""

from contextlib import closing
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
from threading import BoundedSemaphore, Thread
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener


OLLAMA = "http://127.0.0.1:11434"
LOCAL_HTTP = build_opener(ProxyHandler({}))
BILGE = Path.home() / "ASRLab-BILGE"
WORKER = Path(__file__).with_name("bilge_chat_worker.py")
RUNNING = BoundedSemaphore()
OLLAMA_MODELS = {
    "qwen4:35b-a3b-q4_K_M": "Qwen4 35B",
    "qwen2.5-coder:14b": "Qwen Coder 14B",
    "nemotron-3.5-lightning:30b-a3b-q4_K_M": "Nemotron 30B",
    "qwen2.5-coder:7b": "Qwen Coder 7B",
}
BILGE_MODELS = {
    "bilge-9b-base": ("BİLGE 9B Base", "completion", "base", "Bilge-9B-base"),
    "bilge-27b-translate": ("BİLGE 27B Translate", "translation", "translate", "Bilge-gemma3-27b-translate"),
}
PROFILES = {
    "medium": {"num_ctx": 8192, "num_predict": 1024, "native_tokens": 192},
    "high": {"num_ctx": 16384, "num_predict": 3072, "native_tokens": 384},
}


def ollama_request(path, body=None, timeout=6):
    payload = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    return LOCAL_HTTP.open(Request(OLLAMA + path, data=payload, headers=headers), timeout=timeout)


def installed_models():
    with ollama_request("/api/tags") as response:
        return {entry["name"] for entry in json.load(response)["models"]}


def native_python(venv):
    return BILGE / "venvs" / venv / "Scripts" / "python.exe"


def native_ready(venv, snapshot):
    if os.name != "nt" or not native_python(venv).is_file():
        return False
    if not (BILGE / "snapshots" / snapshot / ".asrlab_revision").is_file():
        return False
    if venv == "base":
        return (BILGE / "tools" / "Run-Bilge9B.py").is_file()
    return (BILGE / "evidence" / "bilge-27b-chat-ready").is_file()


def models_payload():
    try:
        installed = installed_models()
        ollama_online = True
    except (OSError, ValueError, KeyError):
        installed = set()
        ollama_online = False
    models = [
        {"id": tag, "label": label, "mode": "chat", "ready": True}
        for tag, label in OLLAMA_MODELS.items() if tag in installed
    ]
    models.extend(
        {"id": tag, "label": label, "mode": mode, "ready": native_ready(venv, snapshot)}
        for tag, (label, mode, venv, snapshot) in BILGE_MODELS.items()
    )
    return {"models": models, "ollama_online": ollama_online}


def parse_turn(body):
    if not isinstance(body, dict):
        raise ValueError("Geçersiz sohbet isteği.")
    model, effort, raw = body.get("model"), body.get("effort"), body.get("messages")
    if not isinstance(model, str) or not isinstance(effort, str) or effort not in PROFILES:
        raise ValueError("Model ve performans profili seç.")
    if not isinstance(raw, list) or not 1 <= len(raw) <= 24:
        raise ValueError("Sohbet geçmişi geçersiz veya çok uzun.")
    messages = []
    for item in raw:
        if not isinstance(item, dict) or item.get("role") not in ("user", "assistant"):
            raise ValueError("Geçersiz mesaj türü.")
        content = item.get("content")
        if not isinstance(content, str) or not content.strip() or len(content) > 12000:
            raise ValueError("Boş veya sınırı aşan mesaj.")
        messages.append({"role": item["role"], "content": content})
    if messages[-1]["role"] != "user":
        raise ValueError("Son mesaj kullanıcıya ait olmalı.")
    return model, effort, messages


def ollama_events(model, effort, messages):
    profile = PROFILES[effort]
    with ollama_request("/api/show", {"model": model}) as response:
        info = json.load(response)
    body = {
        "model": model, "messages": messages, "stream": True, "keep_alive": 0,
        "options": {key: profile[key] for key in ("num_ctx", "num_predict")},
    }
    if "thinking" in info.get("capabilities", []):
        params = info.get("supported_parameters") or {}
        think = params.get("think", {}) if isinstance(params, dict) else {}
        values = think.get("values", []) if isinstance(think, dict) else []
        body["think"] = effort if effort in values else effort == "high"
    yield {"status": "Model yanıt hazırlıyor…"}
    with ollama_request("/api/chat", body, timeout=240) as response:
        for line in response:
            row = json.loads(line)
            if row.get("error"):
                raise RuntimeError("Ollama modeli çalıştıramadı.")
            content = row.get("message", {}).get("content")
            if content:
                yield {"delta": content}
            if row.get("done"):
                yield {"done": True, "tokens": row.get("eval_count")}
                return
    raise RuntimeError("Ollama yanıtı erken sonlandı.")


def native_events(venv, mode, effort, messages):
    try:
        with ollama_request("/api/ps") as response:
            if json.load(response).get("models"):
                raise RuntimeError("BİLGE için GPU belleği gerekiyor. Ollama’daki model oturumu bitince tekrar dene.")
    except (URLError, TimeoutError):
        pass
    yield {"status": "BİLGE GPU belleğine yükleniyor…"}
    prompt = json.dumps({"text": messages[-1]["content"], "effort": effort,
                         "tokens": PROFILES[effort]["native_tokens"]}, ensure_ascii=False)
    command = [str(native_python(venv)), "-I", "-X", "utf8", str(WORKER), mode]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                          encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW) as process:
        rows = Queue()

        def collect():
            try:
                for line in process.stdout:
                    rows.put(line)
            finally:
                rows.put(None)

        reader = Thread(target=collect, daemon=True)
        reader.start()
        deadline = monotonic() + 420
        try:
            process.stdin.write(prompt)
            process.stdin.close()
            while True:
                try:
                    line = rows.get(timeout=3)
                except Empty:
                    if monotonic() >= deadline:
                        raise RuntimeError("BİLGE modelinin çalışması zaman aşımına uğradı.")
                    yield {"heartbeat": True}
                    continue
                if line is None:
                    break
                event = json.loads(line)
                yield event
                if event.get("error"):
                    return
            if process.wait(timeout=5) != 0:
                raise RuntimeError("BİLGE modeli çalıştırılamadı. GPU belleğini kontrol et.")
            yield {"done": True}
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join(timeout=3)


def chat_response(handler, host, max_request):
    origin = f"http://{host}:{handler.server.server_port}"
    if (handler.headers.get("Origin") != origin or
            handler.headers.get_content_type() != "application/json"):
        handler.json(403, {"error": "İstek Studio sayfasından gelmeli."})
        return
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= max_request:
            raise ValueError("Mesaj ve sohbet geçmişi boyut sınırını aşıyor.")
        model, effort, messages = parse_turn(json.loads(handler.rfile.read(length)))
    except (ValueError, OSError) as error:
        handler.json(400, {"error": str(error)[:160]})
        return
    if not any(item["id"] == model and item["ready"] for item in models_payload()["models"]):
        handler.json(409, {"error": "Seçilen model şu anda hazır değil."})
        return
    if not RUNNING.acquire(blocking=False):
        handler.json(409, {"error": "Bir yanıt zaten hazırlanıyor."})
        return

    def send(event):
        handler.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
        handler.wfile.flush()

    try:
        handler.close_connection = True
        handler.send_response(200)
        handler.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Connection", "close")
        handler.end_headers()
        if model in BILGE_MODELS:
            _, mode, venv, _ = BILGE_MODELS[model]
            events = native_events(venv, mode, effort, messages)
        else:
            events = ollama_events(model, effort, messages)
        with closing(events):
            for event in events:
                send(event)
    except (BrokenPipeError, ConnectionResetError):
        pass
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        message = str(error) if type(error) is RuntimeError else "Yerel model yanıtı tamamlanamadı."
        try:
            send({"error": message})
        except OSError:
            pass
    finally:
        RUNNING.release()
