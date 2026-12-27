"""Offline Qwen3-VL inference. Runs only in the personal edition's PyTorch environment."""

import base64
import io
import json
import sys

import torch
from PIL import Image
from transformers import AutoProcessor, LogitsProcessor, Qwen3VLForConditionalGeneration


class ThinkingLimit(LogitsProcessor):
    def __init__(self, start, end):
        self.start = start
        self.end = end

    def __call__(self, ids, scores):
        if (
            ids.shape[1] == self.start + 768
            and not ids[0, self.start :].eq(self.end).any()
        ):
            scores.fill_(-float("inf"))
            scores[0, self.end] = 0
        return scores


def run(folder, variant, device):
    torch.set_num_threads(4)
    if device == "cuda" and (
        not torch.cuda.is_available() or torch.cuda.mem_get_info()[0] < 6 * 1024**3
    ):
        device = "cpu"
    dtype = (
        torch.float32
        if device == "cpu"
        else torch.bfloat16
        if torch.cuda.is_bf16_supported()
        else torch.float16
    )
    processor = AutoProcessor.from_pretrained(folder, local_files_only=True)
    model = (
        Qwen3VLForConditionalGeneration.from_pretrained(
            folder,
            dtype=dtype,
            attn_implementation="sdpa",
            local_files_only=True,
            use_safetensors=True,
        )
        .eval()
        .to(device)
    )
    end = (
        processor.tokenizer.convert_tokens_to_ids("</think>")
        if variant == "thinking"
        else None
    )
    print("READY", device, flush=True)
    with torch.inference_mode():
        for line in sys.stdin.buffer:
            data = json.loads(line)
            images = []
            for encoded in data["images"]:
                with Image.open(io.BytesIO(base64.b64decode(encoded))) as im:
                    im.thumbnail((768, 768))
                    images.append(im.convert("RGB"))
            content = [{"type": "image"} for _ in images]
            content.append({"type": "text", "text": data["prompt"]})
            text = processor.apply_chat_template(
                [{"role": "user", "content": content}],
                tokenize=False,
                add_generation_prompt=True,
            )
            inputs = processor(text=[text], images=images, return_tensors="pt").to(
                device
            )
            width = inputs.input_ids.shape[1]
            result = model.generate(
                **inputs,
                do_sample=False,
                max_new_tokens=1152 if end else 384,
                logits_processor=[ThinkingLimit(width, end)] if end else [],
            )
            ids = result[0, width:].tolist()
            if end:
                ids = ids[ids.index(end) + 1 :] if end in ids else []
            text = processor.tokenizer.decode(ids, skip_special_tokens=True).strip()
            print(json.dumps(text), flush=True)


if __name__ == "__main__":
    run(*sys.argv[1:])
