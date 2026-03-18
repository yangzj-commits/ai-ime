"""
N-gram model — v3

Changes vs v2:
  - Chinese tokenization: jieba word-segmentation replaces char-level loop.
    "火锅" is now learned as one token, not two chars "火"→"锅".
  - jieba lazy-load is pre-warmed in a background thread to avoid first-use lag.
  - NGramModel.reload_memory(): reload in-memory model from DB after decay.
  - tokenize() keeps punctuation-only tokens filtered (jieba emits them).
"""

import re
import threading
from collections import Counter, defaultdict
from typing import List

from .storage import TextStorage

# ── jieba pre-warming ─────────────────────────────────────────────
# jieba builds a 5MB prefix dict on first use (~0.5s).
# We kick this off in a daemon thread at import time so it's ready
# before the user types their first Chinese character.

def _preload_jieba():
    try:
        import jieba
        import logging
        jieba.setLogLevel(logging.WARNING)   # suppress "Building prefix dict…"
        jieba.initialize()                   # explicit warm-up
    except Exception:
        pass   # jieba not installed → fall back to char-level silently

threading.Thread(target=_preload_jieba, daemon=True).start()


# ── Tokenizer ─────────────────────────────────────────────────────

# Characters that are CJK Unified Ideographs (covers most Simplified/Traditional)
_CJK_RE = re.compile(r'[\u4e00-\u9fff\u3400-\u4dbf\uf900-\ufaff]')


def _tokenize_zh(text: str) -> List[str]:
    """Chinese word segmentation via jieba (falls back to char-level if unavailable)."""
    try:
        import jieba
        import logging
        jieba.setLogLevel(logging.WARNING)
        tokens = []
        for tok in jieba.cut(text, cut_all=False):
            tok = tok.strip()
            # Keep tokens that contain at least one CJK character or latin letter
            # (filters out pure-punctuation and whitespace tokens jieba emits)
            if tok and (_CJK_RE.search(tok) or re.search(r'[a-zA-Z]', tok)):
                tokens.append(tok.lower() if not _CJK_RE.search(tok) else tok)
        return tokens
    except ImportError:
        # Fallback: original char-level tokenization
        tokens = []
        for ch in text:
            if _CJK_RE.match(ch):
                tokens.append(ch)
            elif ch.isalpha():
                tokens.append(ch.lower())
        return tokens


def tokenize(text: str, language: str = "en") -> List[str]:
    """
    Tokenize text by language.
    Chinese (zh) → jieba word-level (falls back to char-level).
    English (en)  → word-level regex.
    """
    text = text.strip()
    if language == "zh":
        return _tokenize_zh(text)
    else:
        return re.findall(r"[a-zA-Z']+", text.lower())


# ── N-gram model ──────────────────────────────────────────────────

class NGramModel:
    """In-memory N-gram model with SQLite-backed persistence."""

    def __init__(self, storage: TextStorage, max_n: int = 3):
        self.storage = storage
        self.max_n   = max_n
        # { ngram_str: Counter({ next_token: count }) }
        self.memory: dict = defaultdict(Counter)
        self._load_from_db()

    def _load_from_db(self):
        self.memory.clear()
        for ngram, next_token, _lang, count in self.storage.get_all_ngrams():
            self.memory[ngram][next_token] += count

    def reload_memory(self):
        """Reload in-memory model from DB — called after decay to sync counts."""
        self._load_from_db()

    def train(self, text: str, language: str = "en") -> None:
        tokens = tokenize(text, language)
        if len(tokens) < 2:
            return

        for i in range(len(tokens)):
            for n in range(1, self.max_n + 1):
                if i + n >= len(tokens):
                    break
                key        = " ".join(tokens[i : i + n])
                next_token = tokens[i + n]
                self.memory[key][next_token] += 1
                self.storage.upsert_ngram(key, next_token, language)

        self.storage.commit()

    def predict(
        self, context: str, language: str = "en", top_k: int = 5
    ) -> List[str]:
        tokens = tokenize(context, language)
        if not tokens:
            return []

        candidates: Counter = Counter()

        # Longest match first (higher multiplier), fall back to shorter contexts
        for n in range(min(self.max_n, len(tokens)), 0, -1):
            key = " ".join(tokens[-n:])
            if key in self.memory:
                for word, cnt in self.memory[key].items():
                    candidates[word] += cnt * n   # length bonus

        return [w for w, _ in candidates.most_common(top_k)]
