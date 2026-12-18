"""Private, one-request OpenClaw route with a native Ollama wire receipt."""
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
from threading import Event, Thread
from tempfile import TemporaryDirectory

from generators.packages import encoded
from orchestrator.runner import HTTP, Uncertain

ROOT = Path(__file__).resolve().parents[1]
OLLAMA = "http://127.0.0.1:11434"
RUNTIME = Path.home() / ".local/share/asrlab-openclaw"
CONTEXT, OUTPUT = 16384, 2048


def native(path, payload=None, timeout=300):
    data = encoded(payload) if payload is not None else None
    from urllib.request import Request
    request = Request(OLLAMA + path, data=data, headers={"Content-Type": "application/json"} if data else {})
    with HTTP.open(request, timeout=timeout) as response:
        return json.load(response)


@contextmanager
def native_stream(payload):
    from urllib.request import Request
    request = Request(OLLAMA + "/api/chat", data=encoded(payload), headers={"Content-Type":"application/json"})
    with HTTP.open(request, timeout=300) as response:
        yield response


def request_policy(body, model, prompt):
    if body.get("model") != model or body.get("tools") or body.get("think") not in (None, False):
        raise ValueError("Unexpected model, tools or thinking")
    if body.get("messages") != [{"role": "user", "content": prompt}]:
        raise ValueError("Provider prompt differs from the benchmark")
    options = body.get("options", {})
    if (options.get("num_ctx"), options.get("num_predict")) != (CONTEXT, OUTPUT):
        raise ValueError("Provider inference parameters differ from benchmark")


def gateway_output(envelope, model):
    if (envelope.get("ok"), envelope.get("transport"), envelope.get("provider"),
            envelope.get("model"), envelope.get("attempts")) != (True, "local", "ollama", model, []):
        raise Uncertain("OpenClaw receipt does not attest to the exact local model")
    return "".join(row["text"] for row in envelope["outputs"])


@contextmanager
def tap(folder, model, prompt, backend=native, stream=native_stream):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            return

        def reply(self, value):
            raw = encoded(value)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path not in ("/api/tags", "/api/version"):
                self.send_error(404)
                return
            self.reply(backend(self.path))

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size < 100000 or self.path not in ("/api/chat", "/api/show"):
                self.send_error(400)
                return
            body = json.loads(self.rfile.read(size))
            if self.path == "/api/show":
                if body.get("model", body.get("name")) != model:
                    self.send_error(400)
                    return
                self.reply(backend(self.path, body))
                return
            path = folder / "ollama-request.json"
            if path.exists():
                self.send_error(409)
                return
            path.write_bytes(encoded(body))
            try:
                request_policy(body, model, prompt)
                current = backend("/api/ps")["models"]
                if any(row["name"] != model for row in current) or len(current) > 1:
                    raise ValueError("Another model is resident")
            except (OSError, ValueError) as error:
                (folder/"wire-policy-rejection.txt").write_text(str(error))
                self.send_error(400)
                return
            if body.get("stream"):
                self.send_response(200)
                self.send_header("Content-Type", "application/x-ndjson")
                self.end_headers()
                fragments = []
                with stream(body) as source, (folder/"ollama-stream.ndjson").open("xb") as raw:
                    for line in source:
                        raw.write(line)
                        fragments.append(json.loads(line))
                        self.wfile.write(line)
                        self.wfile.flush()
                result = fragments[-1]
                result["message"]["content"] = "".join(r.get("message", {}).get("content", "") for r in fragments)
            else:
                result = backend(self.path, body)
                self.reply(result)
            (folder/"ollama-response.json").write_bytes(encoded(result))

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


def local_command(folder, port, model):
    config = json.loads((ROOT/"configs/openclaw.example.json").read_bytes())
    config["gateway"]["auth"]["token"] = secrets.token_urlsafe(40)
    config["agents"]["defaults"].update(workspace=str(folder/"workspace"),
        model={"primary":"ollama/"+model,"fallbacks":[]}, models={"ollama/"+model:{}})
    provider = config["models"]["providers"]["ollama"]
    provider["baseUrl"] = f"http://127.0.0.1:{port}"
    provider["models"][0].update(id=model,name=model,reasoning=False)
    config_path = folder/"isolated-openclaw.json"
    config_path.write_bytes(encoded(config))
    for name in ("home","state","tmp","workspace"):
        (folder/name).mkdir()
    env = {"HOME":str(folder/"home"),"PATH":str(RUNTIME/"node/bin")+":/usr/bin:/bin",
           "OPENCLAW_STATE_DIR":str(folder/"state"),"OPENCLAW_CONFIG_PATH":str(config_path),
           "TMPDIR":str(folder/"tmp"),"OPENCLAW_DISABLE_BONJOUR":"1"}
    command = [str(RUNTIME/"app/bin/openclaw"),"infer","model","run","--local","--model","ollama/"+model,
               "--thinking","off","--prompt-stdin","--json"]
    return command,env


def samples(stop, target):
    previous = None
    while not stop.is_set():
        cpu = [int(x) for x in Path("/proc/stat").read_text().splitlines()[0].split()[1:9]]
        idle = cpu[3]+cpu[4]
        total = sum(cpu)
        mem = {line.split(":")[0]:int(line.split()[1]) for line in Path("/proc/meminfo").read_text().splitlines()}
        swap = {key:int(value) for key,value in map(str.split,Path("/proc/vmstat").read_text().splitlines()) if key in ("pswpin","pswpout")}
        row = {"available_ram_kib":mem["MemAvailable"],"swap_used_kib":mem["SwapTotal"]-mem["SwapFree"],**swap}
        if previous and total != previous[0]:
            row["cpu_busy_percent"]=round(100*(1-(idle-previous[1])/(total-previous[0])),2)
        previous=(total,idle)
        try:
            query = subprocess.run(["nvidia-smi","--query-gpu=memory.used,utilization.gpu","--format=csv,noheader,nounits"],
                                   capture_output=True,text=True,timeout=2,check=True)
            row["vram_mib"],row["gpu_util_percent"]=map(int,query.stdout.splitlines()[0].split(","))
        except (OSError,ValueError,IndexError,subprocess.SubprocessError):
            pass
        target.append(row)
        stop.wait(.5)


def openclaw_call(folder, model, prompt, backend=native, stream=native_stream):
    stop=Event()
    memory=[]
    monitor=Thread(target=samples,args=(stop,memory),daemon=True)
    monitor.start()
    try:
        with TemporaryDirectory(prefix="asrlab-oc-eval-") as config, tap(folder,model,prompt,backend,stream) as port:
            cmd,env=local_command(Path(config),port,model)
            result=subprocess.run(cmd,input=prompt.encode(),env=env,capture_output=True,timeout=320)
    except subprocess.TimeoutExpired as error:
        (folder/"openclaw.partial").write_bytes(error.stdout or b"")
        raise Uncertain("OpenClaw call timed out") from error
    finally:
        stop.set()
        monitor.join(timeout=3)
        (folder/"resources.json").write_bytes(encoded(memory))
    (folder/"openclaw-response.json").write_bytes(result.stdout)
    (folder/"openclaw-stderr.txt").write_bytes(result.stderr)
    if result.returncode:
        raise Uncertain(f"OpenClaw exited {result.returncode}; review request and response receipts")
    envelope = json.loads(result.stdout)
    reply = gateway_output(envelope,model)
    provider=json.loads((folder/"ollama-response.json").read_bytes())
    if provider["model"] != model or provider["done"] is not True:
        raise Uncertain("Native terminal receipt did not identify the pinned model")
    if provider["message"]["content"] != reply:
        raise Uncertain("Decoded native Ollama and OpenClaw responses differ")
    return reply,provider
