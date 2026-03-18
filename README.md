# AI IME v3 — 个人化 AI 输入法（后台模式）

> 在任意应用中监听击键 → N-gram 本地预测 + Gemini API 增强 → 悬浮候选词窗口

---

## v3 新功能 vs v2

| 改进项 | 说明 |
|--------|------|
| **jieba 中文分词** | 中文学习从字级升级为词级（"火锅" 作为整体学习，而非"火"→"锅"） |
| **GetKeyboardLayout 语言检测** | Windows 上直接查询系统 IME 当前语言，不再依赖字符内容猜测；pynput 无法正确反映切换后语言的 bug 被规避 |
| **正确的退格处理** | Backspace 从缓冲区删字，被删内容永远不会被学习 |
| **学习状态可视化** | 状态栏绿色闪光 "✓ 已学习"，常态显示 "已积累 N 句" |
| **数据库优化（三层）** | ① text_history inbox 模式：30 天后自动清理已训练句子；② N-gram 遗忘曲线：月度衰减 ×0.85，低频词组自动淡出；③ 衰减后执行 VACUUM 回收磁盘空间 |

---

## 安装

```bash
pip install google-generativeai pynput pystray Pillow pyperclip jieba
```

> **jieba 说明**：首次启动时会在后台预热词典（约 0.5 秒），不会阻塞界面。

---

## 运行

```bash
python main.py
```

启动后在系统托盘出现蓝色圆形图标。右键菜单提供暂停/设置/退出。

---

## 使用方式

| 操作 | 效果 |
|------|------|
| 正常在任意应用中打字 | 悬浮窗显示候选词 |
| **Tab** 或点击候选词 | 将预测词粘贴到当前光标处 |
| **Enter** 或句末标点 | 提交当前缓冲区，学习这句话 |
| **Shift 单击**（不配合其他键） | 手动切换 EN / ZH 模式 |
| **Esc / F1–F12** | 清空缓冲区，不学习 |
| 托盘右键 → 暂停 | 停止监听，悬浮窗隐藏 |
| 托盘右键 → 设置 | 填写 Gemini API Key、查看统计、手动维护 |

---

## Gemini API Key 获取

1. 访问 [aistudio.google.com](https://aistudio.google.com)
2. 左侧菜单 → **Get API Key** → Create API Key
3. 格式：`AIzaSy...`（免费额度：15 次/分钟，每天 1500 次）
4. 填入设置窗口并点击"保存 Key"

---

## 数据库维护逻辑

```
每次启动（后台静默）
  └── 清理 30 天前已训练的历史句子（text_history inbox 模式）

每 30 天（自动，或手动点"立即维护"）
  └── N-gram 计数 × 0.85（遗忘曲线）
  └── 删除 count < 1 的低频词对（偶发噪声约 4 个月后自然消失）
  └── VACUUM（回收磁盘空间）
  └── 更新 last_decay_date
```

**预期效果**：
- 3 个月后 text_history 稳定在几百 KB
- 1 年后 N-gram 模型反映最近 6 个月习惯，预测质量持续提升

---

## 从 v2 升级

直接将 v3 目录内容覆盖旧目录即可。  
首次启动时 `storage.py` 会自动迁移数据库（添加 `trained_at` 列），不会丢失现有学习数据。

---

## 文件结构

```
ai_ime_v3/
├── main.py                   # 入口，连接所有模块
├── requirements.txt
├── core/
│   ├── storage.py            # SQLite 持久化（含维护函数）
│   ├── ngram.py              # N-gram 模型 + jieba 分词
│   └── predictor.py          # 预测 + 学习 + 维护调度
└── background/
    ├── listener.py           # 全局键盘监听 + GetKeyboardLayout
    ├── overlay.py            # 悬浮候选词窗口
    ├── tray.py               # 系统托盘图标
    └── settings.py           # 设置窗口
```

---

## 后续路线图（v4+）

- TSF DLL (C++/Rust) → IPC → 真正的 Ghost Text（`ITfComposition`）
- 预测缓存切片：Gemini 预测完整句子后随用户打字滑动切片，减少 API 调用
- LoRA 微调（空闲时）→ WebDAV 权重同步
- OS 级密码框检测 + 应用黑名单（隐私防护）
