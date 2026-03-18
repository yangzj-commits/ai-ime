"""
AI IME 诊断工具 — diagnose.py
放到项目根目录运行：python diagnose.py

检查以下四层：
  1. 数据库内容：语言分布、N-gram 样本
  2. N-gram 预测测试：用数据库里实际存在的上下文测试预测
  3. 分词测试：验证训练时的 tokenize 和预测时的 tokenize 是否一致
  4. 缓冲区模拟：显示 pynput 实际能捕获什么
"""

import os
import sys
import sqlite3

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH  = os.path.join(BASE_DIR, "ime_demo.db")
sys.path.insert(0, BASE_DIR)

SEP = "─" * 60


def section(title):
    print(f"\n{SEP}")
    print(f"  {title}")
    print(SEP)


# ══════════════════════════════════════════════════════════════
# 1. 数据库内容检查
# ══════════════════════════════════════════════════════════════
section("1. 数据库内容")

conn = sqlite3.connect(DB_PATH)

total = conn.execute("SELECT COUNT(*) FROM text_history").fetchone()[0]
en    = conn.execute("SELECT COUNT(*) FROM text_history WHERE language='en'").fetchone()[0]
zh    = conn.execute("SELECT COUNT(*) FROM text_history WHERE language='zh'").fetchone()[0]
ng    = conn.execute("SELECT COUNT(*) FROM ngram_stats").fetchone()[0]

print(f"  句子总数   : {total}  (en={en}, zh={zh})")
print(f"  N-gram 总数: {ng}")

print("\n  最近 10 条训练句子：")
rows = conn.execute(
    "SELECT id, language, text FROM text_history ORDER BY id DESC LIMIT 10"
).fetchall()
for rid, lang, text in rows:
    preview = text[:60].replace("\n", "↵")
    print(f"    [{rid:4d}] [{lang}] {preview}")

print("\n  N-gram 计数最高的 20 条：")
rows = conn.execute(
    "SELECT ngram, next_token, language, count FROM ngram_stats "
    "ORDER BY count DESC LIMIT 20"
).fetchall()
for ngram, nxt, lang, cnt in rows:
    print(f"    [{lang}] '{ngram}' → '{nxt}'  (×{cnt})")

# ══════════════════════════════════════════════════════════════
# 2. 分词一致性测试
# ══════════════════════════════════════════════════════════════
section("2. 分词测试（训练与预测必须使用完全相同的 tokenizer）")

try:
    from core.ngram import tokenize

    test_cases = [
        ("hello world how are you", "en"),
        ("今天天气很好", "zh"),
        ("I went to the supermarket", "en"),
        ("我今天很开心", "zh"),
        ("the quick brown fox", "en"),
    ]

    for text, lang in test_cases:
        tokens = tokenize(text, lang)
        print(f"  [{lang}] '{text}'")
        print(f"         → {tokens}")

except Exception as e:
    print(f"  ✗ 无法导入 tokenizer: {e}")


# ══════════════════════════════════════════════════════════════
# 3. 直接测试 N-gram 预测
# ══════════════════════════════════════════════════════════════
section("3. N-gram 预测测试")

try:
    from core.storage import TextStorage
    from core.ngram   import NGramModel, tokenize

    storage = TextStorage(DB_PATH)
    model   = NGramModel(storage)

    print(f"  内存中加载了 {len(model.memory)} 个 N-gram key")

    # 用数据库里实际存在的句子反推上下文来测试
    sentences = conn.execute(
        "SELECT text, language FROM text_history ORDER BY id DESC LIMIT 5"
    ).fetchall()

    print("\n  用最近 5 条训练句子的前半段测试预测：")
    for text, lang in sentences:
        words = text.strip().split()
        if len(words) < 2:
            continue
        # 取前一半作为上下文
        ctx = " ".join(words[:max(1, len(words)//2)])
        preds = model.predict(ctx, lang, top_k=4)
        print(f"\n  训练句  : {text[:50]}")
        print(f"  上下文  : '{ctx}'  [{lang}]")
        print(f"  预测结果: {preds}")

    # 直接用 N-gram memory 里存在的 key 测试
    print("\n  直接用 N-gram 内存中的 key 测试（最高频）：")
    top_keys = sorted(
        model.memory.items(),
        key=lambda kv: sum(kv[1].values()),
        reverse=True
    )[:5]
    for key, counter in top_keys:
        top = counter.most_common(3)
        print(f"  '{key}' → {top}")

    storage.close()

except Exception as e:
    import traceback
    print(f"  ✗ 预测测试出错:")
    traceback.print_exc()


# ══════════════════════════════════════════════════════════════
# 4. Overlay 显示路径测试
# ══════════════════════════════════════════════════════════════
section("4. 关键问题：pynput 能否捕获中文 IME 输出的汉字？")

print("""
  这是最可能的根本问题，请阅读以下说明：

  【中文 IME 工作原理】
  你按下拼音键时（如 n-i-h-a-o），pynput 捕获的是原始按键：
    KeyCode(char='n') KeyCode(char='i') KeyCode(char='h') ...

  IME 拦截这些按键，在输入法候选框里显示候选词。
  当你从候选框选择"你好"后，IME 向目标应用发送"你好"。
  但 pynput 监听的是底层键盘 hook，它只看到了 n-i-h-a-o，
  看不到 IME 最终输出的汉字"你好"。

  【后果】
  数据库里存的是经过 on_learn 提交的文本（应该是完整句子含汉字），
  但 buffer 里实时积累的是拼音字母 n-i-h-a-o。
  N-gram 用 buffer 内容来查询 → 用拼音 key 查询 → 找不到汉字训练的 entry → 无预测。

  【验证方法】
  看上面第 1 节，N-gram 的 key 里是拼音字母还是汉字/英文单词？
  如果看到 'n i h a o' 这样的拼音 N-gram → 确认是这个问题。
  如果看到 '今天 天气' 这样的词语 N-gram → 这个问题不存在，另找原因。
""")

# 检查 N-gram key 里是否有 CJK 字符
zh_ngram_count = conn.execute(
    "SELECT COUNT(*) FROM ngram_stats WHERE language='zh'"
).fetchone()[0]
en_ngram_count = conn.execute(
    "SELECT COUNT(*) FROM ngram_stats WHERE language='en'"
).fetchone()[0]

sample_zh = conn.execute(
    "SELECT ngram, next_token FROM ngram_stats WHERE language='zh' LIMIT 5"
).fetchall()
sample_en = conn.execute(
    "SELECT ngram, next_token FROM ngram_stats WHERE language='en' LIMIT 5"
).fetchall()

print(f"  zh N-gram 数量: {zh_ngram_count}")
print(f"  en N-gram 数量: {en_ngram_count}")
print(f"\n  zh N-gram 样本: {sample_zh}")
print(f"  en N-gram 样本: {sample_en}")

has_cjk_in_zh = any(
    any("\u4e00" <= c <= "\u9fff" for c in row[0] + row[1])
    for row in sample_zh
)
print(f"\n  zh N-gram 里含有汉字: {'✓ 是' if has_cjk_in_zh else '✗ 否 — 说明存的是拼音，这就是问题所在'}")

conn.close()

# ══════════════════════════════════════════════════════════════
# 5. 总结
# ══════════════════════════════════════════════════════════════
section("5. 诊断完成，请把以上输出内容发给我")
print("  复制上面所有输出，告诉我看到的内容。\n")
