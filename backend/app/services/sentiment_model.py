"""FinBERT sentiment, run locally with onnxruntime.

The model directory holds ``model.onnx``, ``tokenizer.json`` and
``config.json`` (with ``id2label``), produced by ``make finbert`` (see
docker/finbert/). Inference is CPU-only and single-threaded, so results are
reproducible. ``version`` is a hash of the model file and is stored with every
score.
"""

from __future__ import annotations

import hashlib
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from app.agents.news.models import SentimentProbs

logger = logging.getLogger(__name__)
REQUIRED_FILES = ("model.onnx", "tokenizer.json", "config.json")


class SentimentModel(Protocol):
    version: str

    def predict(self, texts: list[str]) -> list[SentimentProbs]:
        """Class probabilities for each text, in order."""


@dataclass(frozen=True, slots=True)
class ModelStatus:
    available: bool
    version: str | None
    model_dir: str
    reason: str | None


class FinBertOnnx:
    def __init__(self, model_dir: Path, max_length: int, batch_size: int) -> None:
        missing = [f for f in REQUIRED_FILES if not (model_dir / f).is_file()]
        if missing:
            raise FileNotFoundError(f"missing {', '.join(missing)} in {model_dir}")
        config = json.loads((model_dir / "config.json").read_text())
        id2label = {int(k): str(v).lower() for k, v in config["id2label"].items()}
        if set(id2label.values()) != {"positive", "negative", "neutral"}:
            raise ValueError(f"unexpected labels {sorted(id2label.values())}")
        self._index = {label: idx for idx, label in id2label.items()}
        self._tokenizer = Tokenizer.from_file(str(model_dir / "tokenizer.json"))
        pad_id = self._tokenizer.token_to_id("[PAD]")
        self._tokenizer.enable_padding(pad_id=0 if pad_id is None else pad_id, pad_token="[PAD]")  # noqa: S106
        self._tokenizer.enable_truncation(max_length=max_length)
        options = ort.SessionOptions()
        options.intra_op_num_threads = 1
        options.inter_op_num_threads = 1
        self._session = ort.InferenceSession(
            str(model_dir / "model.onnx"), sess_options=options, providers=["CPUExecutionProvider"]
        )
        self._inputs = {i.name for i in self._session.get_inputs()}
        self._batch = batch_size
        digest = hashlib.sha256((model_dir / "model.onnx").read_bytes()).hexdigest()
        self.version = f"finbert-onnx-{digest[:16]}"

    def predict(self, texts: list[str]) -> list[SentimentProbs]:
        out: list[SentimentProbs] = []
        for i in range(0, len(texts), self._batch):
            enc = self._tokenizer.encode_batch(texts[i : i + self._batch])
            ids = np.array([e.ids for e in enc], dtype=np.int64)
            feeds = {
                "input_ids": ids,
                "attention_mask": np.array([e.attention_mask for e in enc], dtype=np.int64),
                "token_type_ids": np.array([e.type_ids for e in enc], dtype=np.int64),
            }
            logits = self._session.run(None, {k: v for k, v in feeds.items() if k in self._inputs})[
                0
            ]
            logits = logits - logits.max(axis=1, keepdims=True)
            probs = np.exp(logits) / np.exp(logits).sum(axis=1, keepdims=True)
            for row in probs:
                p = {label: round(float(row[idx]), 6) for label, idx in self._index.items()}
                # Re-normalise after rounding so the three values sum to exactly 1.
                p["neutral"] = round(1.0 - p["positive"] - p["negative"], 6)
                out.append(SentimentProbs(**p))
        return out


@lru_cache(maxsize=4)
def _load(model_dir: str, mtime: float, max_length: int, batch_size: int) -> FinBertOnnx:
    del mtime  # part of the cache key: a re-exported model is reloaded
    return FinBertOnnx(Path(model_dir), max_length, batch_size)


def load_sentiment_model(
    model_dir: Path, max_length: int, batch_size: int
) -> tuple[FinBertOnnx | None, ModelStatus]:
    onnx_path = model_dir / "model.onnx"
    try:
        mtime = onnx_path.stat().st_mtime
        model = _load(str(model_dir), mtime, max_length, batch_size)
    except (OSError, ValueError, KeyError, RuntimeError) as exc:
        reason = f"FinBERT not available: {exc}. Run `make finbert` to export it."
        logger.warning(reason)
        return None, ModelStatus(False, None, str(model_dir), reason)
    return model, ModelStatus(True, model.version, str(model_dir), None)
