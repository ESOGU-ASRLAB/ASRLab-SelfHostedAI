"""Stream text from verified BİLGE snapshots over a local subprocess pipe."""

from contextlib import redirect_stdout
import json
import os
from pathlib import Path
import runpy
import sys


ROOT = Path.home() / "ASRLab-BILGE"
TRANSLATE = ROOT / "snapshots" / "Bilge-gemma3-27b-translate"
REVISION = "e9e6fcf101e386ae7d7c8f7b82dffa9afcb0a103"
os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                  HF_HUB_DISABLE_IMPLICIT_TOKEN="1", HF_HOME=str(ROOT / "venvs" / "chat-cache"))
for variable in ("HF_TOKEN", "HF_TOKEN_PATH"):
    os.environ.pop(variable, None)

import torch
from transformers import AutoModelForImageTextToText, AutoTokenizer, BitsAndBytesConfig, TextStreamer
from transformers.utils import logging as transformers_logging


transformers_logging.disable_progress_bar()


class ChatStreamer(TextStreamer):
    def on_finalized_text(self, text, stream_end=False):
        if text:
            print(json.dumps({"delta": text}, ensure_ascii=False), flush=True)


def load_translation():
    if (TRANSLATE / ".asrlab_revision").read_text(encoding="ascii").strip() != REVISION:
        raise RuntimeError("BİLGE 27B revizyonu doğrulanamadı.")
    if not (ROOT / "evidence" / "Bilge-gemma3-27b-translate.sha256.csv").is_file():
        raise RuntimeError("BİLGE 27B dosya doğrulaması bulunamadı.")
    if not torch.cuda.is_available():
        raise RuntimeError("BİLGE 27B için CUDA GPU gerekli.")

    with redirect_stdout(sys.stderr):
        tokenizer = AutoTokenizer.from_pretrained(TRANSLATE, local_files_only=True, trust_remote_code=False)
        model = AutoModelForImageTextToText.from_pretrained(
            TRANSLATE, local_files_only=True, trust_remote_code=False, use_safetensors=True,
            dtype=torch.bfloat16, device_map={"": 0}, attn_implementation="sdpa",
            quantization_config=BitsAndBytesConfig(
                load_in_4bit=True, bnb_4bit_quant_type="nf4", bnb_4bit_use_double_quant=True,
                bnb_4bit_compute_dtype=torch.bfloat16,
            ),
        )
    return tokenizer, model.eval()


def generate(tokenizer, model, mode, text, effort, tokens, stream=True):
    budget = 4096 if effort == "high" else 2048
    if mode == "translation":
        text = tokenizer.apply_chat_template([
            {"role": "system", "content": "You are a helpful assistant."},
            {"role": "user", "content": text},
        ], tokenize=False, add_generation_prompt=True)
    inputs = tokenizer(text, return_tensors="pt", add_special_tokens=mode != "translation")
    length = inputs["input_ids"].shape[1]
    if not 0 < length <= budget:
        raise RuntimeError(f"Bu profilde giriş en fazla {budget} token olabilir.")
    inputs = inputs.to(model.get_input_embeddings().weight.device)
    streamer = ChatStreamer(tokenizer, skip_prompt=True, skip_special_tokens=True) if stream else None
    with torch.inference_mode():
        output = model.generate(**inputs, max_new_tokens=tokens, do_sample=False, temperature=1.0,
                                top_p=1.0, streamer=streamer)
    result = tokenizer.decode(output[0, length:], skip_special_tokens=True)
    if not result.strip():
        raise RuntimeError("Model boş yanıt üretti.")
    return result


def main():
    mode = sys.argv[1]
    turn = json.load(sys.stdin)
    if mode == "completion":
        with redirect_stdout(sys.stderr):
            loader = runpy.run_path(str(ROOT / "tools" / "Run-Bilge9B.py"))["load_model"]
            tokenizer, model = loader()
    elif mode == "translation":
        tokenizer, model = load_translation()
    else:
        raise RuntimeError("Bilinmeyen BİLGE çalışma türü.")
    generate(tokenizer, model, mode, turn["text"], turn["effort"], turn["tokens"])


if __name__ == "__main__":
    try:
        main()
    except RuntimeError as error:
        print(json.dumps({"error": str(error).splitlines()[0][:180]}, ensure_ascii=False), flush=True)
        sys.exit(1)
