"""
清理坏数据 — cleanup_bad_data.py
放到项目根目录运行：python cleanup_bad_data.py

删除所有因 pynput 拼音捕获问题产生的垃圾训练数据。
保留：真实英文句子（含空格且全为 ASCII 字母/标点，非拼音堆叠）。
"""

import os
import re
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH  = os.path.join(BASE_DIR, "ime_demo.db")
SEP = "─" * 60


def is_real_english(text: str) -> bool:
    """
    判断是否为真实英文句子（而非拼音）。
    条件：
      - 含至少一个空格（多词）
      - 平均词长 ≤ 12（拼音连字往往很长）
      - 不含数字 1-5（IME候选词选择按键）
    """
    text = text.strip()
    if not text:
        return False
    # 含数字候选键（1-5）→ 拼音垃圾
    if re.search(r'[1-5]', text):
        return False
    # 无空格 → 可能是拼音连字
    words = text.split()
    if len(words) < 2:
        return False
    # 平均词长超过12 → 拼音堆叠
    avg_len = sum(len(w) for w in words) / len(words)
    if avg_len > 12:
        return False
    # 含非ASCII字符（汉字除外的奇怪符号）→ 跳过
    # 真实英文：全ASCII字母+常见标点
    ascii_alpha = sum(1 for c in text if c.isascii() and c.isalpha())
    total_alpha = sum(1 for c in text if c.isalpha())
    if total_alpha == 0:
        return False
    return ascii_alpha / total_alpha > 0.95


def is_real_chinese(text: str) -> bool:
    """判断是否含真实汉字（IME 最终输出，而非拼音）。"""
    cjk = sum(1 for c in text if "\u4e00" <= c <= "\u9fff")
    return cjk >= 2   # 至少两个汉字才算有意义


conn = sqlite3.connect(DB_PATH)

# ── 统计当前数据 ──────────────────────────────────────────────
total  = conn.execute("SELECT COUNT(*) FROM text_history").fetchone()[0]
ngrams = conn.execute("SELECT COUNT(*) FROM ngram_stats").fetchone()[0]
print(f"\n当前数据库：{total} 条句子，{ngrams} 条 N-gram\n")

# ── 分类所有句子 ──────────────────────────────────────────────
rows = conn.execute("SELECT id, text, language FROM text_history").fetchall()

keep_ids  = []
delete_ids = []
kept_samples = []

for rid, text, lang in rows:
    if is_real_chinese(text):
        keep_ids.append(rid)
        kept_samples.append(f"  [保留-zh] {text[:50]}")
    elif is_real_english(text):
        keep_ids.append(rid)
        kept_samples.append(f"  [保留-en] {text[:50]}")
    else:
        delete_ids.append(rid)

print(f"将保留 {len(keep_ids)} 条句子（真实中英文）")
print(f"将删除 {len(delete_ids)} 条句子（拼音/垃圾）")

if kept_samples:
    print("\n保留的句子：")
    for s in kept_samples[:20]:
        print(s)
else:
    print("\n⚠  没有找到可保留的真实句子，数据库将被完全清空。")

print()
confirm = input("确认清理？[y/N] ").strip().lower()
if confirm != "y":
    print("已取消。")
    conn.close()
    exit(0)

# ── 执行删除 ──────────────────────────────────────────────────
if delete_ids:
    placeholders = ",".join("?" * len(delete_ids))
    conn.execute(f"DELETE FROM text_history WHERE id IN ({placeholders})", delete_ids)

# 无论保留几条，N-gram 全部清空重建（避免拼音 N-gram 残留）
conn.execute("DELETE FROM ngram_stats")
conn.commit()

after_sentences = conn.execute("SELECT COUNT(*) FROM text_history").fetchone()[0]
print(f"\n清理完成：")
print(f"  句子：{total} → {after_sentences}")
print(f"  N-gram：{ngrams} → 0（将在下次启动 IME 后自动从保留句子重新训练）")

# ── 如果有保留句子，重新训练 N-gram ───────────────────────────
if after_sentences > 0:
    print("\n正在从保留句子重新训练 N-gram…")
    try:
        import sys
        sys.path.insert(0, BASE_DIR)
        from core.storage import TextStorage
        from core.ngram   import NGramModel

        storage = TextStorage(DB_PATH)
        model   = NGramModel(storage)

        kept_rows = conn.execute(
            "SELECT text, language FROM text_history"
        ).fetchall()

        for text, lang in kept_rows:
            model.train(text, lang)

        storage.close()
        new_ngrams = conn.execute("SELECT COUNT(*) FROM ngram_stats").fetchone()[0]
        print(f"  重新训练完成，N-gram: {new_ngrams} 条")
    except Exception as e:
        print(f"  重新训练失败（可稍后启动 IME 自动恢复）: {e}")

conn.close()
print("\n✅ 完成。")
