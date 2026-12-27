"""Isolated stdin/stdout worker. Only accepts preview bytes from the local backend."""

import base64
import io
import sys
from pathlib import Path

import torch
from PIL import Image
from safetensors.torch import load_file


def run():
    root = Path(__file__).resolve().parents[1] / ".local-v2/models/pixai"
    sys.path.insert(0, str(root))
    from tagger_pipeline import RescalePadProcessor, ViTDetCls, ViTDetClsConfig

    torch.set_num_threads(4)
    gpu = (
        sys.argv[1] == "cuda"
        and torch.cuda.is_available()
        and torch.cuda.mem_get_info()[0] > 3.5 * 1024**3
    )
    device = "cuda" if gpu else "cpu"
    conf = ViTDetClsConfig.from_pretrained(str(root), local_files_only=True)
    model = ViTDetCls(conf)
    model.load_state_dict(load_file(root / "model.safetensors"), strict=True)
    model.eval().to(device)
    processor = RescalePadProcessor(size=conf.img_size)
    print("READY", device, flush=True)
    with torch.inference_mode():
        for line in sys.stdin.buffer:
            with Image.open(io.BytesIO(base64.b64decode(line))) as image:
                x = processor(image, return_tensors="pt")["pixel_values"].to(device)
            with torch.autocast(device_type="cuda", dtype=torch.bfloat16, enabled=gpu):
                z = model.forward_feature(x)[-1].flatten(2).transpose(1, 2)
                f = model.head_pool(z)
                logits = model.head(f).float()
            combined = torch.cat([f.float(), logits.sigmoid()], dim=1)
            data = combined.cpu().numpy().astype("<f4").tobytes()
            print(base64.b64encode(data).decode("ascii"), flush=True)


if __name__ == "__main__":
    run()
