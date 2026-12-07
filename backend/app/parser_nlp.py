"""Stage 1 programmatic filtering, lemmatization, stop-word matching, and local embeddings."""

from __future__ import annotations

import hashlib
import logging
import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterable

import pymorphy3
import snowballstemmer

from .config import get_settings

log = logging.getLogger("parser.nlp")

_WORD_RE = re.compile(r"[^\W_]+")  # any alphabet, including Kazakh letters
_CYRILLIC_RE = re.compile(r"[а-яА-ЯёЁ]")
_KAZAKH_RE = re.compile(r"[әғқңөұүһі]")
_REGEX_LITERAL_RE = re.compile(r"^/(.+)/([imsx]*)$")

_morph: pymorphy3.MorphAnalyzer | None = None
_en_stemmer = snowballstemmer.stemmer("english")


def _get_morph() -> pymorphy3.MorphAnalyzer:
    global _morph
    if _morph is None:
        _morph = pymorphy3.MorphAnalyzer()
    return _morph


def normalize_text(text: str) -> str:
    return " ".join((text or "").strip().lower().split())


def compute_text_hash(text: str) -> str:
    return hashlib.sha256(normalize_text(text).encode("utf-8")).hexdigest()


@lru_cache(maxsize=16384)
def lemmatize_word(word: str) -> str:
    w = word.lower().replace("ё", "е")
    if not w:
        return ""
    if _KAZAKH_RE.search(w):
        return w  # no Kazakh morphology: the Russian one would mangle the word
    if _CYRILLIC_RE.search(w):
        parsed = _get_morph().parse(w)
        if parsed:
            return parsed[0].normal_form.replace("ё", "е")
        return w
    return _en_stemmer.stemWord(w)


def lemmatize_tokens(text: str) -> list[str]:
    return [lemmatize_word(m.group(0)) for m in _WORD_RE.finditer(text or "") if m.group(0)]


def lemmatize_text(text: str) -> str:
    return " ".join(lemmatize_tokens(text))


def _compile_regex_pattern(entry: str) -> re.Pattern[str] | None:
    s = entry.strip()
    if s.startswith("regex:"):
        pattern = s[6:].strip()
        if not pattern:
            return None
        try:
            return re.compile(pattern, re.IGNORECASE | re.UNICODE)
        except re.error:
            return None
    m = _REGEX_LITERAL_RE.match(s)
    if m:
        pattern, flag_str = m.group(1), m.group(2)
        flags = re.UNICODE
        if "i" in flag_str:
            flags |= re.IGNORECASE
        if "m" in flag_str:
            flags |= re.MULTILINE
        if "s" in flag_str:
            flags |= re.DOTALL
        try:
            return re.compile(pattern, flags)
        except re.error:
            return None
    return None


def invalid_regex_entry(stop_words: Iterable[str]) -> str | None:
    """First entry written as a regex that does not compile."""
    for raw in stop_words:
        entry = (raw or "").strip()
        looks_like_regex = entry.startswith("regex:") or _REGEX_LITERAL_RE.match(entry)
        if looks_like_regex and _compile_regex_pattern(entry) is None:
            return entry
    return None


def match_stop_word(text: str, text_lemmas: list[str], stop_words: Iterable[str]) -> str | None:
    """Return the first matching stop-word/regex entry, or None."""
    if not stop_words:
        return None
    lemma_set = set(text_lemmas)
    joined_lemmas = f" {' '.join(text_lemmas)} " if text_lemmas else ""

    for raw in stop_words:
        entry = (raw or "").strip()
        if not entry:
            continue
        rx = _compile_regex_pattern(entry)
        if rx is not None:
            if rx.search(text):
                return entry
            continue
        sw_lemmas = lemmatize_tokens(entry)
        if not sw_lemmas:
            continue
        if len(sw_lemmas) == 1:
            if sw_lemmas[0] in lemma_set:
                return entry
        else:
            phrase = f" {' '.join(sw_lemmas)} "
            if phrase in joined_lemmas:
                return entry
    return None


# --- Local embeddings -------------------------------------------------------

_fastembed_model = None
_fastembed_model_name: str | None = None
_fastembed_unavailable = False


def _get_fastembed_model():
    global _fastembed_model, _fastembed_model_name, _fastembed_unavailable
    if _fastembed_unavailable:
        return None
    settings = get_settings()
    if settings.EMBEDDING_PROVIDER == "tfidf":
        return None
    model_name = settings.FASTEMBED_MODEL
    if _fastembed_model is not None and _fastembed_model_name == model_name:
        return _fastembed_model
    try:
        from fastembed import TextEmbedding  # type: ignore[import-not-found]

        _fastembed_model = TextEmbedding(model_name=model_name)
        _fastembed_model_name = model_name
        return _fastembed_model
    except Exception as e:
        if settings.EMBEDDING_PROVIDER == "fastembed":
            log.warning("fastembed requested but unavailable (%s); falling back to tfidf", e)
        _fastembed_unavailable = True
        return None


def _build_sparse_vector(text: str) -> Counter[str]:
    tokens = lemmatize_tokens(text)
    vec: Counter[str] = Counter()
    # Word unigrams (higher weight)
    for tok in tokens:
        vec[f"w:{tok}"] += 2.0
    # Word bigrams
    for i in range(len(tokens) - 1):
        vec[f"b:{tokens[i]}_{tokens[i + 1]}"] += 1.5
    # Character 3-4 grams over lemmatized words (captures morphological roots across languages)
    for tok in tokens:
        if len(tok) >= 3:
            padded = f"<{tok}>"
            for n in (3, 4):
                if len(padded) >= n:
                    for i in range(len(padded) - n + 1):
                        vec[f"c{n}:{padded[i : i + n]}"] += 0.5
    return vec


def _sparse_cosine(a: Counter[str], b: Counter[str]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(val * b[k] for k, val in a.items() if k in b)
    if dot <= 0.0:
        return 0.0
    norm_a = math.sqrt(sum(v * v for v in a.values()))
    norm_b = math.sqrt(sum(v * v for v in b.values()))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def _dense_cosine(a, b) -> float:
    dot = float(sum(float(x) * float(y) for x, y in zip(a, b)))
    norm_a = math.sqrt(sum(float(x) * float(x) for x in a))
    norm_b = math.sqrt(sum(float(y) * float(y) for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm_a * norm_b)))


def compute_similarity(text: str, reference_text: str) -> float:
    """Compute cosine similarity in [0.0, 1.0] using fastembed if available, else lemmatized vector."""
    if not text.strip() or not reference_text.strip():
        return 0.0
    fe = _get_fastembed_model()
    if fe is not None:
        try:
            embs = list(fe.embed([text, reference_text]))
            if len(embs) == 2:
                return _dense_cosine(embs[0], embs[1])
        except Exception as e:
            log.warning("fastembed embed failed (%s); falling back to tfidf", e)
    return _sparse_cosine(_build_sparse_vector(text), _build_sparse_vector(reference_text))


@dataclass
class Stage1Result:
    passed: bool
    reason: str | None = None
    embedding_score: float | None = None
    text_hash: str = ""


def evaluate_stage1(
    *,
    text: str,
    is_reply: bool,
    is_quote_post: bool,
    min_length: int,
    allow_quote_posts: bool,
    stop_words: list[str],
    reference_text: str,
    embedding_threshold: float,
    existing_hashes: set[str],
) -> Stage1Result:
    cleaned = (text or "").strip()
    thash = compute_text_hash(cleaned)

    if is_reply:
        return Stage1Result(passed=False, reason="is_reply", text_hash=thash)
    if not cleaned:
        return Stage1Result(passed=False, reason="empty_text", text_hash=thash)
    if len(cleaned) < max(0, min_length):
        return Stage1Result(passed=False, reason=f"too_short (<{min_length})", text_hash=thash)
    if is_quote_post and not allow_quote_posts:
        return Stage1Result(passed=False, reason="quote_post_disabled", text_hash=thash)
    if thash in existing_hashes:
        return Stage1Result(passed=False, reason="duplicate_text", text_hash=thash)

    lemmas = lemmatize_tokens(cleaned)
    matched_sw = match_stop_word(cleaned, lemmas, stop_words)
    if matched_sw is not None:
        return Stage1Result(passed=False, reason=f"stop_word:{matched_sw}", text_hash=thash)

    emb_score: float | None = None
    if reference_text.strip() and embedding_threshold > 0:
        emb_score = round(compute_similarity(cleaned, reference_text), 4)
        if emb_score < embedding_threshold:
            return Stage1Result(
                passed=False,
                reason=f"low_similarity ({emb_score:.2f} < {embedding_threshold:.2f})",
                embedding_score=emb_score,
                text_hash=thash,
            )

    return Stage1Result(passed=True, embedding_score=emb_score, text_hash=thash)
