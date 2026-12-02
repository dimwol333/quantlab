"""Export ProsusAI/finbert to ONNX for local CPU inference.

Writes /models/finbert/{model.onnx, tokenizer.json, config.json, EXPORT_INFO.json}
and checks that the ONNX output matches PyTorch on sample sentences before
finishing.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import numpy as np
import onnxruntime as ort
import torch
import transformers
from transformers import AutoModelForSequenceClassification, AutoTokenizer

MODEL_ID = "ProsusAI/finbert"
OUT = Path("/models/finbert")
SAMPLES = [
    "Company profits rose sharply and the outlook was raised.",
    "The bank reported heavy losses and cut its dividend.",
    "The meeting is scheduled for Tuesday.",
]


def main() -> None:
    tmp = OUT.with_name("finbert.tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    tokenizer = AutoTokenizer.from_pretrained(MODEL_ID)
    model = AutoModelForSequenceClassification.from_pretrained(MODEL_ID).eval()
    enc = tokenizer(SAMPLES, return_tensors="pt", padding=True, truncation=True, max_length=256)
    with torch.no_grad():
        torch.onnx.export(
            model,
            (enc["input_ids"], enc["attention_mask"], enc["token_type_ids"]),
            str(tmp / "model.onnx"),
            input_names=["input_ids", "attention_mask", "token_type_ids"],
            output_names=["logits"],
            dynamic_axes={n: {0: "batch", 1: "sequence"} for n in
                          ("input_ids", "attention_mask", "token_type_ids")} | {"logits": {0: "batch"}},
            opset_version=17,
            dynamo=False,
        )
        reference = model(**enc).logits.numpy()
    tokenizer.backend_tokenizer.save(str(tmp / "tokenizer.json"))
    (tmp / "config.json").write_text(json.dumps(
        {"model_id": MODEL_ID, "id2label": {str(k): v for k, v in model.config.id2label.items()}},
        indent=2))
    session = ort.InferenceSession(str(tmp / "model.onnx"), providers=["CPUExecutionProvider"])
    onnx_logits = session.run(None, {k: v.numpy() for k, v in enc.items()})[0]
    diff = float(np.max(np.abs(onnx_logits - reference)))
    if diff > 1e-3:
        raise SystemExit(f"ONNX output differs from PyTorch by {diff}")
    (tmp / "EXPORT_INFO.json").write_text(json.dumps(
        {"model_id": MODEL_ID, "torch": torch.__version__, "transformers": transformers.__version__,
         "max_abs_logit_diff": diff}, indent=2))
    shutil.rmtree(OUT, ignore_errors=True)
    tmp.rename(OUT)
    print(f"exported {MODEL_ID} to {OUT} (max |onnx - torch| = {diff:.2e})")


if __name__ == "__main__":
    main()
