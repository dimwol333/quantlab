"""Text utilities: normalisation, fingerprints, near-duplicate detection, entity
matching and the default extractive summary. All pure functions."""

from __future__ import annotations

import hashlib
import html
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from app.core.enums import ImpactLevel

_TAG = re.compile(r"<[^>]+>")
_NON_WORD = re.compile(r"[^a-z0-9]+")
_SPACES = re.compile(r"\s+")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_COMPANY_SUFFIX = re.compile(
    r"(?:[\s,]+(?:inc|incorporated|corp|corporation|co|company|ltd|plc|llc|group|holdings)\.?"
    r"|\s*&)$",
    re.I,
)


def strip_html(text: str) -> str:
    return _SPACES.sub(" ", html.unescape(_TAG.sub(" ", text))).strip()


def normalize(text: str) -> str:
    return _SPACES.sub(" ", _NON_WORD.sub(" ", text.lower())).strip()


def content_hash(title: str, text: str) -> str:
    return hashlib.sha256(normalize(f"{title} {text}").encode()).hexdigest()


def shingles(text: str, size: int) -> frozenset[str]:
    words = normalize(text).split()
    if len(words) <= size:
        return frozenset([" ".join(words)]) if words else frozenset()
    return frozenset(" ".join(words[i : i + size]) for i in range(len(words) - size + 1))


def jaccard(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


@dataclass(frozen=True, slots=True)
class Candidate:
    article_id: int
    content_hash: str
    shingles: frozenset[str]


def find_duplicate(
    new_hash: str, new_shingles: frozenset[str], candidates: Iterable[Candidate], threshold: float
) -> tuple[int, float] | None:
    """Return (article_id, similarity) of the best match at or above ``threshold``.

    An identical content hash is similarity 1.0. Ties resolve to the lowest id
    (the earliest stored article), which keeps the result deterministic.
    """
    best: tuple[int, float] | None = None
    for c in sorted(candidates, key=lambda c: c.article_id):
        sim = 1.0 if c.content_hash == new_hash else jaccard(new_shingles, c.shingles)
        if sim >= threshold and (best is None or sim > best[1]):
            best = (c.article_id, sim)
    return best


def _contains(haystack: str, phrase: str) -> bool:
    return re.search(rf"(?<![a-z0-9]){re.escape(phrase.lower())}(?![a-z0-9])", haystack) is not None


def company_core_name(name: str) -> str | None:
    core = name.strip().rstrip(".,")
    for _ in range(3):
        stripped = _COMPANY_SUFFIX.sub("", core).strip().rstrip(".,")
        if stripped == core:
            break
        core = stripped
    return core if len(core) >= 4 else None


@dataclass(frozen=True, slots=True)
class UniverseSymbol:
    ticker: str
    asset_class: str  # "STOCK" | "FX"
    name: str | None
    base_currency: str | None
    quote_currency: str | None


def match_assets(
    title: str,
    text: str,
    related_tickers: Sequence[str],
    universe: Sequence[UniverseSymbol],
    currency_keywords: Mapping[str, Sequence[str]],
) -> tuple[list[str], list[str]]:
    """Return (affected universe symbols, currencies mentioned).

    Stocks: provider-tagged ticker, the ticker as an upper-case word, or the
    company's core name. FX: a currency keyword or ISO code mentioned marks the
    currency; every universe pair containing it is affected. A pair written as
    EUR/USD, EURUSD or EUR_USD also counts.
    """
    raw = f"{title} {text}"
    lower = raw.lower()
    related = {t.upper() for t in related_tickers}
    currencies: set[str] = set()
    for code, words in currency_keywords.items():
        if re.search(rf"\b{code}\b", raw) or any(_contains(lower, w) for w in words):
            currencies.add(code)
    affected: set[str] = set()
    for sym in universe:
        if sym.asset_class == "STOCK":
            core = company_core_name(sym.name or "")
            if (
                sym.ticker in related
                or re.search(rf"(?<![A-Za-z0-9]){re.escape(sym.ticker)}(?![A-Za-z0-9])", raw)
                or (core is not None and _contains(lower, core))
            ):
                affected.add(sym.ticker)
        else:
            b, q = sym.base_currency or "", sym.quote_currency or ""
            pair_written = re.search(rf"\b{b}[/_]?{q}\b", raw) is not None
            if pair_written or b in currencies or q in currencies:
                affected.add(sym.ticker)
            if pair_written:
                currencies.update({b, q})
    return sorted(affected), sorted(currencies)


def impact_level(
    title: str,
    affected: Sequence[str],
    high: Sequence[str],
    medium: Sequence[str],
    mentioned_in_title: bool,
) -> ImpactLevel:
    """HIGH: a high-impact keyword in the title and an affected asset.
    MEDIUM: an asset mentioned in the title, or a medium keyword in the title.
    LOW: everything else."""
    t = title.lower()
    if affected and any(_contains(t, k) for k in high):
        return ImpactLevel.HIGH
    if (affected and mentioned_in_title) or any(_contains(t, k) for k in medium):
        return ImpactLevel.MEDIUM
    return ImpactLevel.LOW


def extractive_summary(title: str, text: str, max_chars: int) -> str:
    """Title plus the leading sentence(s) of the stored text, cut at ``max_chars``."""
    title = title.strip()
    body = strip_html(text)
    out = title
    for sentence in _SENTENCE_END.split(body):
        sentence = sentence.strip()
        if not sentence or normalize(sentence) == normalize(title):
            continue
        joiner = " " if out.endswith((".", "!", "?")) else ". "
        candidate = f"{out}{joiner}{sentence}" if out else sentence
        if len(candidate) > max_chars:
            break
        out = candidate
    if len(out) > max_chars:
        out = out[: max_chars - 1].rstrip() + "…"
    return out or "(no text)"
