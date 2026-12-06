# LearnEasy v2 — 方案 B：安卓手机 / 平板单机纯离线运行指南（Termux + 按需 Ollama）

本方案可让 **安卓手机 / 安卓平板彻底脱离家里电脑与互联网**，直接在设备本机完成：
- 离线导入教材 PDF、离线提取知识点/难点
- 离线智能组卷、离线参数化重绘数理化插图
- 离线 FSRS 错题复习
- **按需自动启停 Ollama**：在 LearnEasy「系统设置 → AI 引擎」中只要**任一角色选择了 `本机免费 Ollama`**，后台自动拉起本地 Ollama；一旦**全部切回云端模型**，立即自动关闭 Ollama 并释放手机内存与电量。

---

## 一、设备内存与模型建议

| 设备运行内存 | 推荐本地模型 | 模型体积 | 说明 |
| :--- | :--- | :--- | :--- |
| **4 GB ~ 6 GB** | `qwen2.5:1.5b` | 约 1.0 GB | 轻量不闪退，适合日常刷题、知识点问答 |
| **8 GB ~ 12 GB+** | `qwen2.5:3b` 或微调 `learneasy-k12` | 约 1.9 GB | 中文数理化理解与 JSON 出卷质量明显更好 |

> 如手机内存不足 6 GB，建议在家仍连接电脑端（点击 App 顶部 `🌐 服务器 → 🏠 家庭电脑局域网`），出门才切本机。

---

## 二、三步部署（免 Root）

### 第 1 步：安装 Termux
- 请从 **F-Droid** 或 **GitHub Releases (`termux/termux-app`)** 安装最新版 Termux（Google Play 版本已多年停更，请勿使用）。
- 若需要桌面一键启动图标，可顺手安装 **Termux:Widget**。

### 第 2 步：运行一键安装脚本
将本目录下的 `install_learneasy_termux.sh` 拷到手机或直接在 Termux 执行：

```bash
termux-setup-storage
bash install_learneasy_termux.sh
```

脚本会自动完成：
1. 安装 Termux 原生 Python 与 `ollama`；
2. 安装 LearnEasy 后端依赖；
3. 按设备内存自动拉取 `qwen2.5:1.5b` 或 `qwen2.5:3b`（拉完立即关闭临时进程，不常驻占内存）；
4. 生成 `learneasy-start`、`learneasy-stop`、`learneasy-import-gguf` 以及桌面快捷方式。

### 第 3 步：启动并连接 LearnEasy 安卓 App
1. 在 Termux 中运行：
   ```bash
   learneasy-start
   ```
2. 打开 **LearnEasy 安卓 App**（或手机浏览器打开 `http://127.0.0.1:8765`）：
   - 首次启动会自动探测本机 `http://127.0.0.1:8765` 并直连；
   - 也可随时点顶部 **`🌐 服务器`** 在 **「📱 本机单机离线 (`127.0.0.1:8765`)」** 和 **「🏠 家庭电脑局域网」** 之间一键切换，无需重复输 IP。

---

## 三、导入你在电脑/Colab 微调出的专属模型（GGUF）

将训练包导出的 `.gguf` 文件拷到手机 `Download` 目录，在 Termux 运行一行命令即可导入：

```bash
learneasy-import-gguf /sdcard/Download/learneasy-k12-q4_k_m.gguf learneasy-k12
```

导入后进入 LearnEasy「系统设置 → AI 引擎」，把模型选为 `本机免费 Ollama`（模型选 `learneasy-k12`）保存即可自动拉起使用；用完切回云端模型时，系统会自动关闭本地 Ollama 省电省内存。
