<p align="right">
  <a href="README.md">English</a> | <strong>简体中文</strong>
</p>

# qidong — llama.cpp Windows 智能启动中心

一个开箱即用的 **Windows 本地大模型（GGUF / llama.cpp）智能启动与硬件资源调度工具**。  
双击 `qidong.bat`，按交互式向导依次选择（选模型 → 清理与游戏豁免 → 策略与并发路数 → 角色 → 长度 / 访问方式），即可一键启动推理引擎、桌面/手机 Web 界面与 OpenAI 兼容接口。

---

## 聊天和绘图共用显卡

在主菜单或语言模型运行中的控制台按 **C**，即可打开或复用 ComfyUI。设置环境变量 `COMFYUI_HOME` 指向便携版根目录，也可将便携版放在启动器旁的 `ComfyUI_windows_portable` 目录。打开[本机工作页](http://127.0.0.1:8080/workspace.html)即可切换聊天和绘图。

普通模式默认开启。装好两端补丁后，在策略确认页按 **G** 开启自动交接。绘图会等当前回复完成，语言模型闲置 15 分钟自动卸载，控制台按 **U** 也可主动卸载。下次发消息自动唤醒。详见[安装步骤和组件许可](extensions/README.md)。

### 热专家记录怎么用

1. 按[扩展安装指南](extensions/README.md)安装匹配的引擎与绘图扩展。在策略确认页开启 **G**。普通安装默认关闭联动。
2. 选推荐策略 **1**。若显示固定分层（`-ncmoe`），按 **H** 切换到动态缓存，再按一次恢复自动策略。已有 `--moe-cache-mib` 的方案自动记录。全显存、纯 CPU、无专家缓存或使用草稿模型时不会记录。
3. 生成一次回复后，在启动器窗口按 **U**，或等待空闲卸载。下一次给同一模型发消息，查看引擎输出的 `Restored N hot experts`。这是实际恢复数量。首次学习、模型变更、没有有效记录时需要重新积累。

记录只留在本机，按模型区分。它能帮助恢复常用专家，权重仍需加载。固定分层有时更快，建议用自己的常见任务对比两种模式。显存紧张时 H 可能缩短上下文，连 256 MiB 都分配不了时会恢复自动策略。

### 手机页面与启动保护

手机浏览器打开 `/`、`/mobile` 或 `/workspace.html` 时，页面会按键盘弹出后的可见高度调整。轻量页 `/mobile` 在你翻看历史时暂停自动跟随，滚回底部后继续。**U** 快捷键只在启动器控制台生效。

启动前检查 8080 和 8081 端口，避免清理后才发现已有服务。输入无效模型编号时会重新提示。退出时核对进程创建时间，减少 PID 被复用后误关其他程序的风险。

## 核心功能一览

| 模块 | 说明 |
| :--- | :--- |
| **硬件自适应引擎拉取器** | `llama_fetcher.py`（主菜单 `[F]`）自动检测 CPU 架构（`x64`/`arm64`）、NVIDIA 算力与驱动 CUDA 版本（`nvidia-smi`）、AMD/Intel/高通 GPU 或纯 CPU，自动从 `ggml-org/llama.cpp` Releases 成对下载匹配的 `llama-server` 与 `cudart-llama-bin-*`（支持直连 `--tag` 与 `nightly-tag.txt` 解析），支持 SHA-256 校验、断点续传与防路径穿越解压 |
| **内置 GGUF 模型下载器** | `model_fetcher.py`（主菜单 `[D]`）纯标准库下载 `.gguf` 模型到 `models/`：内置轻量入门模型仓库、支持任意 Hugging Face 仓库实时拉取文件列表、自动成套下载分卷模型、支持直链下载，并可一键切换 **国际官方 (`huggingface.co`)** 与 **国内镜像 (`hf-mirror.com`)** |
| **跨硬盘与子目录模型管理** | `model_manager.py` 扫描 `models/` 及 `model_dirs.txt` 配置目录及**一级子目录**（机械盘/移动硬盘跨盘零复制，带 `[Local]` / `[Drive X]` 标签）；自动合并分卷 GGUF（`*-00001-of-0000N.gguf`）；智能匹配对应 `*mmproj*.gguf` 视觉组件；自动解析 GGUF 专家与 MLA 结构：可入内存的中大型 MoE（如 GLM-4.7-Flash / Qwen-35B）走 `-ncmoe N -lm none -cram 1024` 消除机械盘 mmap 掉速，超内存 MoE（如 Qwen3.8-Flash-Next / GLM-5.3 `glm5-next`）走 `-cmoe --moe-cache-mib -lm mmap -lzm on -nr -cram 512` |
| **动态大小核 CPU 绑核策略** | `ai_cpu_policy.py` 通过 Win32 `GetLogicalProcessorInformationEx` 自动识别 Intel 混合大小核或 AMD/常规多核 CPU：推理自动按物理大核每核 1 线程绑定，混合架构下运行期间将前台桌面应用临时引导至能效小核，并用 SQLite 日志确保崩溃/强退后完整还原线程亲和性 |
| **全硬件真实显存识别** | 精确识别 NVIDIA（`nvidia-smi`）、AMD / Intel 独立显存（读取 Windows 64 位显示适配器注册表，不封顶 4GB），无独显时诚实识别为纯 CPU 模式（`0 GB`）并自动强制 `-ngl 0` 防 OOM |
| **按窗口 PID 隔离清理与游戏豁免** | `memory_optimizer.py` 采用 `.optimizer_state.<pid>.json` 隔离多窗口（零全局 `taskkill`，具备 `8080`/`8081` 端口冲突保护）；自动检测前台 Steam / Windows 游戏并提供一键豁免；模式 `[2]` 关闭 `cleanup_apps.txt` 中的后台应用，并**在退出时自动拉回本次关闭的独立应用**与壁纸 |
| **5 种动态策略 + 多路并发** | 每次启动动态计算 `-ngl`、`-nkvo` 与安全 `-c` 上下文；支持 **1~4 路并发生成 (`-np`)** 与 `--jinja` 模板支持 |
| **对话模板自适应** | Qwen 系列使用内置 Jinja 模板；Llama / Gemma / Mistral / DeepSeek 等非 Qwen 架构自动使用 GGUF 内置原生模板 |
| **双端角色卡管理** | 命令行 `[M]` 与网页右上角浮窗双端支持：搜索、展开全文、新建、编辑、删除、热切换、**原生默认（无角色）**、**临时自定义角色（可转存永久）** |
| **Web / 移动端 / API 中枢** | `server_core.py` 提供桌面页 `/`、手机端 `/mobile`、OpenAI 接口 `/v1`、SQLite WAL 持久化会话、主动停止生成、阅后即焚分享 `/share/{token}`，以及**可选访问密钥保护** |
| **多地区远程访问与随模型启动隧道** | `remote_access.py`（主菜单 `[R]`）自动检测 LAN / Tailscale / EasyTier / ZeroTier 地址，支持**随模型同步启停 Cloudflare 临时公网隧道**（`launch-model`），并在检测到 Clash/TUN Fake-IP（`198.18.0.0/15`）时自动绑定物理网卡走 HTTP/2 连接 |

---

### 自适应分配

确认策略前选择 1 至 4 路并发。启动器读取 GGUF 架构、专家张量、注意力维度和训练上下文上限，按当前可用内存和显存分配总上下文，并显示预计每路可用的 token 数。引擎加载时会报告实际分配。模型缺少注意力元数据时使用估算；只能读到显卡总容量时会标注显存为估算值。

在策略确认页按 **R** 重读模型与硬件资源，按 **P** 修改并发路数。重启时也会重算预算。使用推荐策略的动态专家缓存时，按 **4** 输入 256 MiB 的正整数倍作为上限，回车保留，**A** 恢复自动。实际分配受显存预算限制。缓存达到 512 MiB 后，按 **B** 可在启动时对比当前容量和约 75% 的较小容量，选择实测生成较快的一档。测试会额外加载两次模型，两档都无有效数据时沿用原计划。启动分配失败时降低内存需求并重试一次。架构或分词器不受支持时单独提示。

## 环境要求

- Windows 10 / 11（x64 或 ARM64）
- NVIDIA 显卡、AMD/Intel 显卡（Vulkan）或纯 CPU 电脑
- **Python 3.9+**
  - 从 [python.org](https://www.python.org/downloads/windows/) 安装时请务必勾选 **"Add python.exe to PATH"**；或直接将嵌入式便携 Python 解压至本目录 `python\` 文件夹下。
  - 仅靠 Python 标准库即可运行启动器、引擎拉取、模型下载、远程工具助手、显存优化与命令行角色管理。
  - 在主菜单按 **`[I]`** 一键安装 `requirements.txt`（可选官方源或国内清华源）后，启用完整 `server_core.py` Web 中枢；未安装时自动降级为 `llama-server` 原生界面（端口 `8080`）。

---

## 快速上手（零手动找文件）

1. **双击运行 `qidong.bat`**。
2. **安装推理引擎与 CUDA 运行时（主菜单按 `F`）**：
   - 自动检测本机显卡与驱动并下载匹配的 `llama.cpp` 与 `cudart` 运行时压缩包（未安装时直接启动模型也会自动触发 `llama_fetcher.py ensure`）。
   - 也可手动从 [ggml-org/llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) 下载同版本引擎包与 `cudart` 包解压到与 `qidong.bat` 同级目录（注意引擎与 `cudart` 的 CUDA 版本必须一致）。
3. **准备或下载模型（按 `D` 或配置 `model_dirs.txt`）**：
   - 按 `D` 进入模型下载器，可按 `[M]` 切换国内高速镜像 `hf-mirror.com` 下载入门模型或任意 Hugging Face 仓库；
   - 或直接把 `.gguf` 文件放入 `models/`；
   - **跨硬盘加载**：编辑 `model_dirs.txt`，每行填一个已有模型目录绝对路径（如 `D:\AI\Models`），启动器直接跨盘读取无需复制。
4. **一键安装可选 Web 中枢依赖（主菜单按 `I`）**：
   - 按 `I` 可选清华镜像源或官方 PyPI 安装 `fastapi`、`uvicorn`、`aiohttp`。
5. **选择模型，按交互向导完成启动**（清理与游戏豁免 → 策略与并发路数 → 角色 → 长度 / 本地或公网隧道）。

---

## 可选远程访问软件指南（按国家/地区推荐，主菜单 `[R]`）

本机访问（`http://127.0.0.1:8080`）与同一 Wi-Fi 下的手机局域网访问（`http://<局域网IP>:8080/mobile`）**开箱即用，无需任何外部软件**。

若希望出门在外通过手机/笔记本远程访问家里电脑上的本地大模型，可通过主菜单 **`[R]`**（或运行 `python remote_access.py menu`）按所在地区**可选**安装或自动拉取外部组网/穿透工具：

| 适用地区 | 推荐外部软件 | 特点与适用场景 | `[R]` 菜单可选拉取/配置 |
| :--- | :--- | :--- | :--- |
| **海外 / 国际用户** | **Tailscale** *(首选)* | 私有 WireGuard P2P 虚拟局域网，电脑和手机登录同一账号即可访问 `http://<100.x.x.x>:8080/mobile` | `[1]` 引导安装 / 可选调用 `winget install Tailscale.Tailscale` |
| **中国大陆用户** | **EasyTier** *(首选)* | 开源去中心化 P2P 异地组网，支持国内公共共享节点、无需海外账号，支持 Windows/Android/iOS | `[2]` 自动从 `EasyTier/EasyTier` Releases 拉取便携版至 `tools/easytier/`（支持 `--mirror`） |
| **任意地区（手机免装 App）** | **Cloudflare Tunnel (`cloudflared`)** | 一条命令生成临时 HTTPS 公网链接（`https://*.trycloudflare.com`），手机浏览器直接打开；遇到 Clash/TUN Fake-IP 自动绑定物理网卡走 HTTP/2，实时显示连接状态与 HTTP 429 限流提示 | `[3]` 自动拉取便携 `cloudflared.exe` 至 `tools/cloudflared/`；`[6]` 单独或**随模型同步启动** |
| **跨区备选** | **ZeroTier One** | 成熟 P2P 虚拟局域网，国内与海外均可使用 | `[4]` 引导安装 / 可选调用 `winget install ZeroTier.ZeroTierOne` |

> `network_helper.py` 启动时会自动检测并打印已激活的 **局域网 / Tailscale / EasyTier / ZeroTier** 访问地址。

### 可选远程访问密钥保护（默认关闭，零打扰）

- 在自家 Wi-Fi 或个人 Tailscale / EasyTier 私有网下，默认无需密钥即可直接访问。
- 如果在 **公共/公司 Wi-Fi** 使用，或开启了 **Cloudflare Tunnel 公网临时链接**，强烈建议在 `[R] -> [5]` 开启可选访问密钥（或执行 `python remote_access.py token gen` / 设置环境变量 `WEB_ACCESS_TOKEN`）：
  - **本机电脑访问 `127.0.0.1:8080` 默认自动免密**（无需每次输入密码，如需本机也鉴权可设 `WEB_AUTH_LOCAL=1`）。
  - **局域网 / VPN / Cloudflare 隧道转发过来的远程请求**均受保护：手机浏览器打开后输入一次密钥（或访问 `?token=密钥`）即写入 `HttpOnly` Cookie 保持登录；Cherry Studio / Cursor 等 OpenAI 客户端直接把该密钥填进 `API Key`（`Authorization: Bearer`）即可无缝调用。

---

## 常用命令行参考

```powershell
# 1. 硬件自适应引擎与 CUDA 运行时拉取器
python llama_fetcher.py info                  # 查看识别到的显卡、驱动 CUDA、当前版本与推荐包
python llama_fetcher.py install               # 下载并安装匹配的引擎 + cudart 运行时
python llama_fetcher.py update                # 检查并更新到最新兼容构建
python llama_fetcher.py list                  # 列出最新 Release 中可用的 Windows 变体

# 2. GGUF 模型下载器
python model_fetcher.py menu                  # 交互式模型下载菜单（支持一键切换国内 hf-mirror.com）
python model_fetcher.py download Qwen/Qwen2.5-3B-Instruct-GGUF --mirror cn

# 3. 可选远程访问与访问密钥助手
python remote_access.py status                # 查看已安装的远程工具、IP 与密钥状态
python remote_access.py install easytier      # 自动拉取便携版 EasyTier（可加 --mirror 加速）
python remote_access.py install cloudflared   # 自动拉取便携版 cloudflared
python remote_access.py token gen             # 生成可选访问密钥 (.access_token)
python remote_access.py token clear           # 关闭密钥保护
python remote_access.py tunnel                # 启动 Cloudflare Quick Tunnel（未设密钥会自动提醒）

# 4. 动态 CPU 大小核拓扑检测
python ai_cpu_policy.py --detect-bat          # 查看自动识别的大小核掩码与推荐线程参数
```

---

## 启动流程与访问入口

1. **选择模型**：输入序号，或按 `F`（引擎与 CUDA）、`D`（下载模型）、`R`（远程访问/密钥）、`I`（安装 Web 依赖）、`0`（退出）。
2. **显存与内存优化**：`[1]` 极速深度清理 / `[2]` 极限清理（读取 `cleanup_apps.txt`，退出时自动拉回本次关闭的独立应用）/ `[3]` 温和清理内存 / `[4]` 跳过。若检测到前台有 Steam/Windows 游戏运行，会自动提示一键豁免该游戏及子进程。
3. **运行策略**：`[1]` 全显存加速 / 自适应 MoE 混合（`-ncmoe` 常驻或 `-cmoe -lm mmap`） / `[2]` 显存装模型 + 内存装 KV (`-nkvo`) / `[3]` 均衡共存 / `[4]` 自定义显存上限 / `[5]` 纯内存（无独显电脑自动安全回退 `-ngl 0`）。
4. **角色设定**：选择 `role_setting.txt` 中的预设，或按 `N`（原生默认/无角色）、`E`（临时自定义）、`M`（角色管理中心）。
5. **输出长度与访问方式**：
   - 生成长度：`1500` / `3000` / `7500` / `12000` / `-1`（不限制，默认推荐给带思考过程的模型）或自定义整数；
   - 访问方式：`[1]` 本机 / 局域网（默认）或 `[2]` 随模型同步启动 Cloudflare 临时公网隧道（按 `R` 可先配置密钥/工具）。

| 入口 | 地址 |
| :--- | :--- |
| 桌面端 Web UI | `http://127.0.0.1:8080/` |
| 手机 / 平板工作站 | `http://<局域网或VPN地址>:8080/mobile`（或 `/m`） |
| OpenAI 兼容接口 | `http://127.0.0.1:8080/v1` |
| 阅后即焚分享链接 | `POST /api/links/create` → `/share/{token}` |

> 注：`role_setting.txt` 中的示例角色卡保持原样保留；你可通过命令行 `[M]` 或网页右上角角色按钮自由增删改任意语言的角色。

---

## 目录结构

```text
├── qidong.bat               # 主启动脚本（GitHub 开源版为英文 ASCII + chcp 65001）
├── ai_cpu_policy.py         # 动态大小核 CPU 亲和性调度器与 SQLite 恢复日志
├── llama_fetcher.py         # 硬件自适应 llama.cpp + CUDA 运行时拉取器
├── model_fetcher.py         # 可选 GGUF 模型下载器（Hugging Face / hf-mirror / 直链）
├── remote_access.py         # 可选多地区远程访问软件拉取、随模型启停隧道与密钥助手
├── model_manager.py         # 跨盘/子目录模型扫描、分卷合并、MoE+PLE 与 mmproj 智能匹配
├── memory_optimizer.py      # 按窗口 PID 隔离清理、前台游戏豁免、应用自动拉回与壁纸守护
├── role_manager.py          # 角色卡管理、模板同步与网页悬浮窗注入
├── server_core.py           # FastAPI Web & API 中枢、可选密钥中间件、移动端页面与反向代理
├── db_manager.py            # SQLite WAL 会话与阅后即焚分享链接
├── network_helper.py        # LAN / Tailscale / EasyTier / ZeroTier 地址检测
├── thinking_parser.py       # <think> 思考过程解析器
├── model_dirs.txt           # 跨硬盘外部模型目录配置文件
├── cleanup_apps.txt         # 极限清理模式 [2] 可自定义后台进程白名单
├── role_setting.txt         # 角色卡预设文件（保留原始示例角色卡）
├── _active_template.jinja   # Qwen 系列自定义对话模板
├── requirements.txt         # 可选 Python 依赖清单
├── README.md / README_ZH.md # 中英双语说明文档
├── models/                  # 本地 .gguf 模型目录
└── web/                     # Web UI 静态资源
```

---

## 开源协议

MIT License — 详见 [LICENSE](LICENSE)。  
`web/_app/` 下的静态界面资源来源于 [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp)（MIT）。
