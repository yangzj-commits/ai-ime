"""
Predictor — v3.3

变更（v3.3）：
  - PII 过滤：learn() 入口加正则过滤，含手机号/身份证/银行卡的句子
    直接丢弃，不写入数据库、不训练 N-gram
  - Gemini 版本更新：predict_api_async 统一使用 gemini-2.5-flash
    （settings.py 测试按钮已同步更新，两处保持一致）

变更（v3.2）：
  - Ollama 本地模型预测层（qwen2.5:1.5b）
  - predict_ollama_async：注入 N-gram hints + 历史写作风格样本到 prompt
  - keep_alive="10m"，零新增依赖（urllib.request）

变更（v3.1）：
  - Gemini API Key 持久化到 SQLite，重启自动加载
  - predict_api_async：on_api_status 回调
"""

import json
import re
import threading
import urllib.request
import urllib.error
from datetime import date
from typing import Callable, List, Optional

from .storage import TextStorage
from .ngram   import NGramModel

# ── 常量 ──────────────────────────────────────────────────────────
_MIN_LEARN_LEN   = 5
_API_KEY_SETTING = "gemini_api_key"

# ── Ollama 配置 ───────────────────────────────────────────────────
_OLLAMA_BASE         = "http://localhost:11434"
_OLLAMA_MODEL        = "qwen2.5:1.5b"
_OLLAMA_KEEP_ALIVE   = "10m"
_OLLAMA_TIMEOUT      = 4
_OLLAMA_NUM_PREDICT  = 60
_OLLAMA_TEMPERATURE  = 0.2

# ── PII 过滤正则 ──────────────────────────────────────────────────
# 命中任意一条则丢弃整句，不写入数据库
_PII_RE = re.compile(
    r'1[3-9]\d{9}'                                   # 中国大陆手机号（11位，1开头3-9）
    r'|\d{17}[\dXx]'                                 # 二代身份证（18位）
    r'|\d{15}'                                       # 一代身份证（15位纯数字）
    r'|\d{4}[\s\-]?\d{4}[\s\-]?\d{4}[\s\-]?\d{4}'  # 银行卡/信用卡（16位，含分隔符）
)


def _ollama_post(payload: dict, timeout: float = _OLLAMA_TIMEOUT) -> dict:
    url  = f"{_OLLAMA_BASE}/api/generate"
    data = json.dumps(payload).encode("utf-8")
    req  = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _ollama_get_tags(timeout: float = 3.0) -> dict:
    req = urllib.request.Request(f"{_OLLAMA_BASE}/api/tags", method="GET")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class Predictor:
    """
    三层预测架构：
      1. N-gram（<1ms，即时，本地）
      2. Ollama 本地 AI（~300ms–1s，异步，橙色）
      3. Gemini API（~800ms，异步，青色，需 Key）

    数据安全：
      - PII 过滤：手机号 / 身份证 / 银行卡 → 不学习
      - 密码框检测：由 listener.py 负责（UIACapture + Win32 ES_PASSWORD）
    """

    def __init__(self, api_key: Optional[str] = None):
        self.storage = TextStorage()
        self.ngram   = NGramModel(self.storage)

        self.api_key = (
            api_key.strip() if api_key and api_key.strip()
            else self.storage.get_setting(_API_KEY_SETTING) or None
        )
        if self.api_key:
            print(f"[Predictor] Gemini key loaded (…{self.api_key[-4:]})")
        else:
            print("[Predictor] No Gemini key — Gemini layer disabled.")

        self.ollama_ok: bool = False

        self._api_cache:      dict           = {}
        self._pending_api:    set            = set()
        self._ollama_cache:   dict           = {}
        self._pending_ollama: set            = set()
        self._maint_lock:     threading.Lock = threading.Lock()

        threading.Thread(
            target=self._startup_ollama, daemon=True, name="OllamaStartup"
        ).start()

    # ══════════════════════════════════════════════════════════════
    #  Ollama 内部工具
    # ══════════════════════════════════════════════════════════════

    def _check_ollama_available(self) -> bool:
        try:
            data   = _ollama_get_tags(timeout=3.0)
            models = [m.get("name", "") for m in data.get("models", [])]
            base   = _OLLAMA_MODEL.split(":")[0]
            tag    = _OLLAMA_MODEL.split(":")[-1]
            for name in models:
                if name == _OLLAMA_MODEL or name.startswith(f"{base}:{tag}"):
                    return True
            print(f"[Predictor] Ollama running but '{_OLLAMA_MODEL}' not found. "
                  f"Run: ollama pull {_OLLAMA_MODEL}")
            return False
        except (urllib.error.URLError, OSError):
            print("[Predictor] Ollama not running — local AI layer disabled.")
            return False
        except Exception as e:
            print(f"[Predictor] Ollama check error: {e}")
            return False

    def _warmup_ollama(self) -> None:
        try:
            _ollama_post({
                "model":      _OLLAMA_MODEL,
                "prompt":     "",
                "stream":     False,
                "keep_alive": _OLLAMA_KEEP_ALIVE,
            }, timeout=10.0)
            print(f"[Predictor] Ollama '{_OLLAMA_MODEL}' warmed up.")
        except Exception as e:
            print(f"[Predictor] Ollama warmup failed: {e}")

    def _startup_ollama(self) -> None:
        self.ollama_ok = self._check_ollama_available()
        if self.ollama_ok:
            self._warmup_ollama()
            print("[Predictor] Ollama layer ready.")

    def _get_recent_sentences(self, language: str, n: int = 5) -> List[str]:
        """从数据库取最近 n 条同语言训练句，注入 Ollama prompt 作风格参考。"""
        try:
            rows = self.storage.conn.execute(
                "SELECT text FROM text_history "
                "WHERE language = ? ORDER BY id DESC LIMIT ?",
                (language, n),
            ).fetchall()
            return [r[0] for r in rows]
        except Exception:
            return []

    # ══════════════════════════════════════════════════════════════
    #  Layer 1 — N-gram
    # ══════════════════════════════════════════════════════════════

    def predict_local(
        self, context: str, language: str = "en", top_k: int = 5
    ) -> List[str]:
        return self.ngram.predict(context, language, top_k)

    # ══════════════════════════════════════════════════════════════
    #  Layer 2 — Ollama（注入 N-gram hints + 历史风格）
    # ══════════════════════════════════════════════════════════════

    def predict_ollama_async(
        self,
        context:          str,
        language:         str = "en",
        ngram_hints:      Optional[List[str]] = None,
        callback:         Optional[Callable[[List[str]], None]] = None,
        on_ollama_status: Optional[Callable[[str], None]]       = None,
    ) -> None:
        if not self.ollama_ok:
            if on_ollama_status: on_ollama_status("unavailable")
            return
        if not context.strip():
            return

        cache_key = context[-100:] + "|" + language
        if cache_key in self._ollama_cache:
            if callback: callback(self._ollama_cache[cache_key])
            if on_ollama_status: on_ollama_status("cache")
            return
        if cache_key in self._pending_ollama:
            return

        self._pending_ollama.add(cache_key)
        if on_ollama_status: on_ollama_status("pending")

        recent = self._get_recent_sentences(language, n=5)

        def _worker():
            try:
                parts = []
                parts.append(
                    "你是一个个人化输入法预测引擎，专门为这位用户预测下一个词或短语。"
                    if language == "zh" else
                    "You are a personalized input method predictor for this specific user."
                )

                if recent:
                    if language == "zh":
                        parts.append("\n该用户的历史输入样本（用于了解其写作风格）：")
                        for s in recent[:5]:
                            parts.append(f"  · {s[:60]}")
                    else:
                        parts.append("\nUser's recent typing samples (for style reference):")
                        for s in recent[:5]:
                            parts.append(f"  · {s[:60]}")

                if ngram_hints:
                    hint_str = "、".join(ngram_hints) if language == "zh" \
                               else ", ".join(f'"{h}"' for h in ngram_hints)
                    if language == "zh":
                        parts.append(
                            f"\n统计模型已根据规律推测出候选词：{hint_str}\n"
                            f"请在此基础上，结合用户风格和当前上下文，"
                            f"给出 3 个最合适的预测词或短语。"
                            f"可以包含上述候选词，也可以提供更好的替代。"
                        )
                    else:
                        parts.append(
                            f"\nN-gram suggests: {hint_str}\n"
                            f"Based on these hints and user style, provide 3 best predictions. "
                            f"May include or improve on the hints."
                        )
                else:
                    parts.append(
                        "\n请预测用户接下来最可能输入的 3 个词或短语。" if language == "zh"
                        else "\nPredict the 3 most likely next words or phrases."
                    )

                ctx_text = context[-200:]
                if language == "zh":
                    parts.append(f"\n当前输入内容：\"{ctx_text}\"")
                    parts.append(
                        "\n要求：只输出 JSON 数组，3 个简短字符串，"
                        "不要解释，不要换行。示例：[\"今天\", \"明天\", \"一起\"]"
                    )
                else:
                    parts.append(f"\nCurrent input: \"{ctx_text}\"")
                    parts.append(
                        "\nOutput ONLY a JSON array of 3 short strings. No explanation. "
                        "Example: [\"great\", \"the best\", \"really\"]"
                    )

                result = _ollama_post({
                    "model":      _OLLAMA_MODEL,
                    "prompt":     "\n".join(parts),
                    "stream":     False,
                    "format":     "json",
                    "keep_alive": _OLLAMA_KEEP_ALIVE,
                    "options": {
                        "temperature": _OLLAMA_TEMPERATURE,
                        "num_predict": _OLLAMA_NUM_PREDICT,
                        "top_p":       0.9,
                    },
                }, timeout=_OLLAMA_TIMEOUT)

                raw   = result.get("response", "").strip()
                start = raw.find("[")
                end   = raw.rfind("]") + 1
                if 0 <= start < end:
                    preds = json.loads(raw[start:end])
                    preds = [str(p).strip() for p in preds if str(p).strip()]
                    if preds:
                        self._ollama_cache[cache_key] = preds
                        if callback: callback(preds)
                        if on_ollama_status: on_ollama_status("ok")
                        return

                if on_ollama_status: on_ollama_status("error")

            except urllib.error.URLError:
                self.ollama_ok = False
                print("[Predictor] Ollama connection lost.")
                if on_ollama_status: on_ollama_status("error")
            except Exception as exc:
                print(f"[Predictor] Ollama error: {type(exc).__name__}: {exc}")
                if on_ollama_status: on_ollama_status("error")
            finally:
                self._pending_ollama.discard(cache_key)

        threading.Thread(target=_worker, daemon=True, name="OllamaPredict").start()

    # ══════════════════════════════════════════════════════════════
    #  Layer 3 — Gemini API（gemini-2.5-flash）
    # ══════════════════════════════════════════════════════════════

    def predict_api_async(
        self,
        context:       str,
        language:      str = "en",
        callback:      Optional[Callable[[List[str]], None]] = None,
        on_api_status: Optional[Callable[[str], None]]       = None,
    ) -> None:
        if not self.api_key or not context.strip():
            return

        cache_key = context[-150:] + "|" + language
        if cache_key in self._api_cache:
            if callback: callback(self._api_cache[cache_key])
            if on_api_status: on_api_status("cache")
            return
        if cache_key in self._pending_api:
            return

        self._pending_api.add(cache_key)
        if on_api_status: on_api_status("pending")

        def _worker():
            try:
                from google import genai
                client    = genai.Client(api_key=self.api_key)
                lang_name = "Chinese" if language == "zh" else "English"
                prompt = (
                    f"You are an input method predictor. "
                    f"The user is typing in {lang_name}. "
                    f"Predict the next 3 most likely words or short phrases.\n\n"
                    f'Recent text: "{context[-300:]}"\n\n'
                    f"Reply ONLY with a JSON array of 3 short strings. "
                    f'Example: ["hello", "world", "foo"]'
                )
                response = client.models.generate_content(
                    model="gemini-2.5-flash",   # 统一使用 2.5-flash
                    contents=prompt,
                )
                raw = response.text.strip().replace("```json","").replace("```","").strip()
                start = raw.find("["); end = raw.rfind("]") + 1
                if 0 <= start < end:
                    preds = json.loads(raw[start:end])
                    preds = [str(p).strip() for p in preds if str(p).strip()]
                    self._api_cache[cache_key] = preds
                    if callback: callback(preds)
                    if on_api_status: on_api_status("ok")
                else:
                    if on_api_status: on_api_status("error")
            except Exception as exc:
                print(f"[Predictor] Gemini error: {type(exc).__name__}: {exc}")
                if on_api_status: on_api_status("error")
            finally:
                self._pending_api.discard(cache_key)

        threading.Thread(target=_worker, daemon=True).start()

    # ══════════════════════════════════════════════════════════════
    #  学习（含 PII 过滤）
    # ══════════════════════════════════════════════════════════════

    def learn(self, text: str, language: str = "en") -> None:
        text = text.strip()
        if len(text) < _MIN_LEARN_LEN:
            return

        # ── PII 过滤 ──────────────────────────────────────────────
        # 匹配手机号 / 身份证 / 银行卡 → 整句丢弃，不写 DB，不训练 N-gram
        if _PII_RE.search(text):
            print(f"[Predictor] PII detected in input, skipping learn.")
            return

        with self._maint_lock:
            row_id = self.storage.save_text(text, language)
            self.ngram.train(text, language)
            self.storage.mark_trained(row_id)

    # ══════════════════════════════════════════════════════════════
    #  维护 / 杂项
    # ══════════════════════════════════════════════════════════════

    def run_maintenance(self, force_decay: bool = False) -> dict:
        result = {"history_deleted": 0, "ngrams_updated": 0,
                  "ngrams_deleted": 0, "vacuumed": False}
        with self._maint_lock:
            result["history_deleted"] = self.storage.cleanup_old_history(days=30)
            today_str  = date.today().isoformat()
            last_decay = self.storage.get_setting("last_decay_date", "")
            should_decay = (
                force_decay or not last_decay
                or (date.today() - date.fromisoformat(last_decay)).days >= 30
            )
            if should_decay:
                upd, dlt = self.storage.apply_ngram_decay(factor=0.85, min_count=1)
                result["ngrams_updated"] = upd
                result["ngrams_deleted"] = dlt
                self.ngram.reload_memory()
                self.storage.vacuum()
                result["vacuumed"] = True
                self.storage.set_setting("last_decay_date", today_str)
                print(f"[Maintenance] Decay: {upd} updated, {dlt} deleted.")
            print(f"[Maintenance] History cleaned: {result['history_deleted']} rows.")
        return result

    def get_stats(self) -> dict:
        s = self.storage.get_stats()
        s["ollama_ok"] = self.ollama_ok
        return s

    def clear_data(self):
        with self._maint_lock:
            self.storage.clear()
            self.ngram.memory.clear()
            self._api_cache.clear()
            self._ollama_cache.clear()

    def set_api_key(self, key: str):
        key = key.strip()
        self.api_key = key or None
        self._api_cache.clear()
        if key:
            self.storage.set_setting(_API_KEY_SETTING, key)
        else:
            try:
                self.storage.conn.execute(
                    "DELETE FROM app_settings WHERE key = ?", (_API_KEY_SETTING,))
                self.storage.conn.commit()
            except Exception:
                pass

    def close(self):
        self.storage.close()
