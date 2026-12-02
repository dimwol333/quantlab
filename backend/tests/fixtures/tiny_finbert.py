"""Build a tiny FinBERT-shaped ONNX model and tokenizer for tests.

It is not FinBERT: the weights are hand-set so the words "good"/"profit" push
towards positive and "bad"/"loss" towards negative. The interface matches
the real export (inputs input_ids, attention_mask, token_type_ids; output
logits with three classes; config.json id2label), so tests exercise the
production tokenise -> onnxruntime -> softmax path end to end.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper
from tokenizers import Tokenizer, models, normalizers, pre_tokenizers

VOCAB = {"[PAD]": 0, "[UNK]": 1, "[CLS]": 2, "[SEP]": 3, "good": 4, "bad": 5, "profit": 6,
         "loss": 7, "beats": 8, "misses": 9}  # fmt: skip


def build(model_dir: Path, *, with_token_type_ids: bool = True,
          labels: tuple[str, str, str] = ("positive", "negative", "neutral")) -> Path:  # fmt: skip
    model_dir.mkdir(parents=True, exist_ok=True)
    tok = Tokenizer(models.WordLevel(vocab=VOCAB, unk_token="[UNK]"))
    tok.normalizer = normalizers.Lowercase()
    tok.pre_tokenizer = pre_tokenizers.Whitespace()
    tok.save(str(model_dir / "tokenizer.json"))

    emb = np.zeros((len(VOCAB), 3), dtype=np.float32)
    emb[:, 2] = 0.5  # unknown words lean neutral
    emb[0] = 0.0
    for word, row in (("good", [3, 0, 0]), ("profit", [2, 0, 0]), ("beats", [2, 0, 0]),
                      ("bad", [0, 3, 0]), ("loss", [0, 2, 0]), ("misses", [0, 2, 0])):  # fmt: skip
        emb[VOCAB[word]] = row
    inputs = [
        helper.make_tensor_value_info("input_ids", TensorProto.INT64, ["b", "s"]),
        helper.make_tensor_value_info("attention_mask", TensorProto.INT64, ["b", "s"]),
    ]
    if with_token_type_ids:
        inputs.append(
            helper.make_tensor_value_info("token_type_ids", TensorProto.INT64, ["b", "s"])
        )
    nodes = [
        helper.make_node("Gather", ["emb", "input_ids"], ["g"], axis=0),
        helper.make_node("Cast", ["attention_mask"], ["m"], to=TensorProto.FLOAT),
        helper.make_node("Unsqueeze", ["m", "axes"], ["mu"]),
        helper.make_node("Mul", ["g", "mu"], ["gm"]),
        helper.make_node("ReduceSum", ["gm", "ax1"], ["logits"], keepdims=0),
    ]
    graph = helper.make_graph(
        nodes, "tiny_finbert", inputs,
        [helper.make_tensor_value_info("logits", TensorProto.FLOAT, ["b", 3])],
        [numpy_helper.from_array(emb, "emb"),
         numpy_helper.from_array(np.array([2], dtype=np.int64), "axes"),
         numpy_helper.from_array(np.array([1], dtype=np.int64), "ax1")],
    )  # fmt: skip
    model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)])
    model.ir_version = 8
    onnx.checker.check_model(model)
    onnx.save(model, str(model_dir / "model.onnx"))
    (model_dir / "config.json").write_text(
        json.dumps({"id2label": {str(i): lab for i, lab in enumerate(labels)}})
    )
    return model_dir
