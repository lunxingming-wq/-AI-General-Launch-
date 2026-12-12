<p align="right">
  <strong>English</strong> | <a href="README_ZH.md">简体中文</a>
</p>

# qidong — llama.cpp Smart Windows Launcher

An out-of-the-box **Windows Local LLM (`GGUF` / `llama.cpp`) Launcher & Hardware Resource Orchestrator**.
Double-click `qidong.bat`, then walk through the interactive wizard (Model → Cleanup & Game Exemption → Strategy & Parallel Slots → Role → Length & Access Mode) to launch the inference engine and Web UI automatically.

---

## Chat and drawing on one GPU

Press **C** in the main menu or running model console to open ComfyUI. The [local workspace](http://127.0.0.1:8080/workspace.html) keeps chat and drawing in separate tabs. Set `COMFYUI_HOME` to your portable installation, or put it under `ComfyUI_windows_portable`.

**G** enables optional GPU handoff after installing both patches. Drawing waits for the current reply. **U** requests unloading from the console. After 15 idle minutes the model sleeps until the next chat request. Standard mode remains the default. See the [setup guide and source notices](extensions/README.md).

### Recording hot experts

1. Install the matching [engine and drawing extensions](extensions/README.md). Enable **G** at strategy confirmation. A stock installation leaves handoff off.
2. Choose recommended strategy **1**. For a fixed split (`-ncmoe`), press **H** to switch to the dynamic cache. Press **H** again to return to automatic placement. Plans that already use `--moe-cache-mib` record automatically. Full GPU, CPU-only, uncached and draft-model runs skip recording.
3. Generate a reply, then press **U** in the launcher or wait for idle unload. Send another message to the same model. The engine prints `Restored N hot experts` when it actually restores entries. New or changed models need to learn again.

Profiles stay on this computer. Restoring popular experts can reduce cache warm-up, but weights still need to load. Fixed placement may run faster for some workloads. H can shorten the context to fit the cache and returns to automatic placement if even 256 MiB cannot fit.

### Phones and startup checks

The chat page, `/mobile` and `/workspace.html` adapt to the visible browser area when the keyboard opens. In `/mobile`, scrolling up pauses automatic scrolling during generation. Scroll back to the bottom to resume. The **U** shortcut works only in the launcher console.

The launcher checks ports 8080 and 8081 before cleanup and prompts again for invalid model selections. It verifies process creation times during cleanup to avoid terminating unrelated apps after a PID is reused.

## Key Features

| Module | Capabilities |
| :--- | :--- |
| **Auto Engine & CUDA Fetcher** | `llama_fetcher.py` auto-detects CPU architecture (`x64`/`arm64`), GPU vendor (NVIDIA Compute Capability & driver CUDA version via `nvidia-smi`, AMD/Intel/Qualcomm Vulkan, or CPU), downloads matching `llama-server` + `cudart-llama-bin-*` zips from `ggml-org/llama.cpp` Releases (supporting direct `--tag` and `nightly-tag.txt` lookup), verifies SHA-256, supports resume/retry, and handles zip-slip-safe installation |
| **Built-in GGUF Model Downloader** | `model_fetcher.py` (`[D]` in menu) downloads `.gguf` models directly into `models/` using stdlib only — supports curated starter models, any Hugging Face repo ID (live file tree listing), multi-part split GGUFs, direct URLs, and one-key switching between **Global (`huggingface.co`)** and **Mainland China (`hf-mirror.com`)** |
| **Cross-Drive & Subfolder Model Manager** | `model_manager.py` scans `models/` and `model_dirs.txt` folders **plus 1-level subfolders** (zero-copy across drives, tagged `[Local]` / `[Drive X]`); automatically merges multi-part split GGUFs (`*-00001-of-0000N.gguf`); smartly matches `*mmproj*.gguf` vision projectors; profiles GGUF MoE/MLA headers to schedule RAM-fitting MoEs (`-ncmoe N -lm none -cram 1024`) and >RAM MoEs (`qwen4exp`/`qwen3next`/`glm5-next`/`deepseek2`/`qwen35moe` via `-cmoe --moe-cache-mib -lm mmap -lzm on -nr -cram 512`) |
| **Dynamic Hybrid CPU P/E-Core Policy** | `ai_cpu_policy.py` automatically detects hybrid Intel P-cores + E-cores (or uniform AMD/Intel CPUs) via Win32 `GetLogicalProcessorInformationEx`: pins inference 1-thread-per-physical-P-core, guides foreground desktop apps onto E-cores while running, and restores every modified thread via a crash-safe SQLite undo journal |
| **Real Multi-Vendor GPU & CPU Detection** | Reads real VRAM for NVIDIA (`nvidia-smi`), AMD & Intel GPUs (Windows Display Adapter 64-bit registry), and cleanly switches to safe CPU-only Pure RAM mode (`-ngl 0`) when no dedicated GPU is present |
| **PID-Isolated Cleanup & Game Exemption** | `memory_optimizer.py` uses per-window `.optimizer_state.<pid>.json` (zero blind global `taskkill`, port `8080`/`8081` conflict guard); pauses Wallpaper Engine with detached guardian restore; detects foreground Steam / Windows games and offers one-key exemption; closes configured apps in `cleanup_apps.txt` (Mode `[2]`) and **automatically relaunches closed standalone apps on exit** |
| **5 Dynamic Strategies + Parallel Slots** | Computes live `-ngl` GPU layers, `-nkvo` KV placement, and safe `-c` context size at every launch; supports **1–4 parallel generation slots (`-np`)** and `--jinja` template handling |
| **Chat Template Adaptation** | Uses `_active_template.jinja` for Qwen-family models and automatically switches to built-in GGUF chat templates for other architectures (Llama / Gemma / Mistral / DeepSeek, etc.) |
| **Dual Role Management** | Interactive CLI manager (`[M]`) and live Web UI Role Switcher modal: search, expand full prompt, create, edit, delete, hot-switch, **Native Default (No Role)**, and **Temporary Custom Role** |
| **Web, Mobile & OpenAI API Hub** | `server_core.py` provides Desktop UI (`/`), responsive Mobile Workstation (`/mobile`), OpenAI-compatible API (`/v1`), SQLite WAL chat history, burn-after-reading share links (`/share/{token}`), and optional lightweight **Access Token** protection |
| **Regional Remote Access & Launch-With-Tunnel** | `remote_access.py` (`[R]` in menu) detects LAN / Tailscale / EasyTier / ZeroTier endpoints, optionally fetches region-appropriate tools, can **launch Cloudflare Quick Tunnel together with the model** (`launch-model`), and automatically bypasses Clash/TUN Fake-IP (`198.18.0.0/15`) via the active physical NIC over HTTP/2 |

---

### Adaptive allocation

Choose one to four slots before confirming the strategy. The launcher reads the GGUF architecture, expert tensors, attention dimensions and trained context limit, then budgets total context against current memory. The summary shows the expected tokens per slot. The engine reports its actual allocation during loading. Missing attention metadata uses a size estimate. When only the display adapter capacity is available, the reported free VRAM is marked as estimated.

At strategy confirmation, **R** rereads the model and hardware resources. **P** changes the slot count. Restart also recalculates the budget. In the recommended dynamic cache plan, **4** sets a cap in multiples of 256 MiB, subject to available VRAM. Enter keeps the current setting and **A** restores automatic sizing. From 512 MiB, **B** compares the planned size against a smaller size near 75% and chooses the faster measured generation speed. This loads the model twice more. If neither trial yields usable timings, the planned size stays in effect. A startup allocation failure triggers one smaller retry. Unsupported tokenizers and architectures are reported separately.

## Requirements

- Windows 10 / 11 (x64 or ARM64)
- NVIDIA GPU, AMD/Intel GPU (Vulkan), or CPU-only PC
- **Python 3.9+**
  - During Python installation from [python.org](https://www.python.org/downloads/windows/), check **"Add python.exe to PATH"** — or extract a portable/embedded Python into `python\` inside this folder.
  - Standard library alone runs `qidong.bat`, `ai_cpu_policy.py`, `llama_fetcher.py`, `model_fetcher.py`, `remote_access.py`, `memory_optimizer.py`, and CLI role management.
  - Installing `requirements.txt` (`[I]` in main menu) enables the full Web Hub (`server_core.py`: persistent SQLite chats, online Web UI role editing, `/mobile`, burn-after-reading sharing, and optional Access Token auth). Without it, `qidong.bat` automatically falls back to native `llama-server` on port `8080`.

---

## Quick Start (Zero Manual File Hunting)

1. **Double-click `qidong.bat`**.
2. **Install `llama-server` & Runtime (`[F]`)**:
   - Press `F` to auto-detect your GPU/driver and download the matching `llama.cpp` Windows package + `cudart` runtime automatically (or skip — `qidong.bat` also auto-runs `llama_fetcher.py ensure` if `llama-server.exe` is missing at launch).
   - Manual option: extract matching `llama-bXXXX-bin-win-cuda-XX.Y-x64.zip` and `cudart-llama-bin-win-cuda-XX.Y-x64.zip` from [ggml-org/llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) alongside `qidong.bat` (keep the same CUDA version for both!).
3. **Add or Download Models (`[D]` or `model_dirs.txt`)**:
   - Press `D` to download a starter GGUF model (switch `[M]` between `huggingface.co` and `hf-mirror.com`), **OR**
   - Drop `.gguf` files directly into `models/`, **OR**
   - **Cross-Drive Zero-Copy Loading**: open `model_dirs.txt` and add absolute paths to existing model folders on any drive (e.g., `D:\AI\Models`, `E:\GGUF-Library`), one path per line.
4. **Install Optional Web Hub Dependencies (`[I]`)**:
   - Press `I` in the main menu to run `pip install -r requirements.txt` (lets you pick Official PyPI or China Tsinghua Mirror).
5. **Select a model and follow the interactive wizard** (Model → Optimization & Game Exemption → Strategy & Parallel Slots → Role → Length & Local/Tunnel Access).

---

## Optional Remote Access & Regional Software Guide (`[R]`)

Local PC (`http://127.0.0.1:8080`) and same-Wi-Fi LAN access (`http://<LAN-IP>:8080/mobile`) work **out of the box with zero extra software**.

If you want to chat with your home PC's LLM from your phone or laptop **outside your home Wi-Fi**, qidong relies on external networking tools rather than bundling a relay server. Press **`R`** in the main menu (or run `python remote_access.py menu`) for an **optional** helper with region-tailored recommendations and auto-downloaders:

| User Region | Recommended Software | Why / Features | Optional Setup via `[R]` |
| :--- | :--- | :--- | :--- |
| **Global / Overseas** | **Tailscale** *(Recommended)* | Private WireGuard P2P mesh VPN; install on PC + Phone and visit `http://<100.x.x.x>:8080/mobile` | `[1]` Guided setup / optional `winget install Tailscale.Tailscale` |
| **Mainland China** | **EasyTier** *(Recommended)* | Open-source decentralized P2P mesh VPN with CN-friendly public shared nodes; no overseas account required; Windows/Android/iOS support | `[2]` Auto-downloads portable `easytier-windows-*.zip` from `EasyTier/EasyTier` Releases (supports `--mirror`) into `tools/easytier/` |
| **Any Region (No Phone App)** | **Cloudflare Tunnel (`cloudflared`)** | Creates a temporary public HTTPS URL (`https://*.trycloudflare.com`) without installing any app on your phone; auto-bypasses Clash/TUN Fake-IP via physical NIC over HTTP/2 and shows live connection status / HTTP 429 retry notices | `[3]` Auto-downloads portable `cloudflared.exe` into `tools/cloudflared/`; `[6]` launches standalone or **with the model** |
| **Cross-Region Alternative** | **ZeroTier One** | Mature virtual LAN working across China and global networks | `[4]` Guided setup / optional `winget install ZeroTier.ZeroTierOne` |

> `network_helper.py` automatically detects active **LAN**, **Tailscale**, **EasyTier**, and **ZeroTier** IPs and prints them in the startup banner.

### Optional Remote Access Token (Security Protection)

By default, remote access authentication is **disabled** for maximum convenience on private home Wi-Fi or personal Tailscale/EasyTier networks.

If you connect over **public/shared Wi-Fi** or open a **Cloudflare Quick Tunnel**, enable the optional Access Token via `[R] -> [5]` (or `python remote_access.py token gen`, or set env var `WEB_ACCESS_TOKEN`):
- **Localhost (`127.0.0.1`) automatically stays password-free** on your host PC (unless `WEB_AUTH_LOCAL=1` is set).
- **Proxied / remote clients** (LAN, VPN, and Cloudflare Tunnel with `X-Forwarded-For` / `CF-Connecting-IP`) must authenticate via:
  - Browser unlock screen or `http://<IP>:8080/?token=<YOUR_TOKEN>` (sets an `HttpOnly` session cookie automatically), **OR**
  - Standard OpenAI API header `Authorization: Bearer <YOUR_TOKEN>` (simply paste the token as the API Key in Cherry Studio / OpenWebUI / Cursor!).

---

## CLI Tools Reference

```powershell
# 1. Hardware-adaptive llama.cpp engine & CUDA runtime fetcher
python llama_fetcher.py info                  # Inspect GPU, driver CUDA, local build & recommended package
python llama_fetcher.py install               # Download & install matching engine + cudart runtime
python llama_fetcher.py update                # Update to the latest compatible ggml-org/llama.cpp build
python llama_fetcher.py list                  # List available Windows variants in the latest release
# Optional flags: --variant cuda-13.5|cuda-12.4|vulkan|cpu  --tag bXXXX  --mirror <PREFIX>  -y

# 2. GGUF model downloader
python model_fetcher.py menu                  # Interactive starter repos / custom HF repo / direct URL
python model_fetcher.py list Qwen/Qwen2.5-3B-Instruct-GGUF --mirror cn
python model_fetcher.py download Qwen/Qwen2.5-3B-Instruct-GGUF --mirror cn

# 3. Optional remote access & access token helper
python remote_access.py status                # Show detected VPN/tunnel tools, IPs & token status
python remote_access.py install easytier      # Download portable EasyTier into tools/easytier/
python remote_access.py install cloudflared   # Download portable cloudflared into tools/cloudflared/
python remote_access.py token gen             # Generate optional .access_token
python remote_access.py token clear           # Disable optional .access_token
python remote_access.py tunnel                # Launch Cloudflare Quick Tunnel (prompts to enable token)

# 4. Dynamic CPU P/E-core topology check
python ai_cpu_policy.py --detect-bat          # Inspect detected hybrid P/E-core masks & thread flags
```

---

## Launcher Flow & Web Endpoints

1. **Select Model**: Pick model index, `F` (Engine/CUDA), `D` (Download Models), `R` (Remote Access/Token), `I` (Install Python Deps), or `0` (Exit).
2. **VRAM/RAM Optimization**: `[1]` Fast Deep Cleanup / `[2]` Aggressive Cleanup (reads `cleanup_apps.txt` & auto-relaunches closed standalone apps on exit) / `[3]` Gentle RAM Trim / `[4]` Skip. If an active foreground game is detected, offers one-key game exemption.
3. **Execution Strategy**: `[1]` Full-Speed VRAM / Adaptive MoE Hybrid (`-ncmoe` RAM-resident or `-cmoe -lm mmap`) / `[2]` VRAM Model + RAM KV (`-nkvo`) / `[3]` Balanced / `[4]` Custom VRAM Cap / `[5]` Pure RAM (CPU-only PCs automatically fall back safely to `-ngl 0`).
4. **Role Preset**: Choose preset from `role_setting.txt`, `N` (Native Default / No Role), `E` (Temporary Custom Role), or `M` (Role Manager).
5. **Max Output Length & Access Mode**:
   - Length: `1500` / `3000` / `7500` / `12000` / `-1` (Unlimited, default — recommended for thinking models) or custom integer.
   - Access Mode: `[1]` Local / LAN (default) or `[2]` Launch together with Cloudflare Quick Tunnel (`[R]` to configure).

| Endpoint | URL |
| :--- | :--- |
| Desktop Web UI | `http://127.0.0.1:8080/` |
| Mobile Workstation | `http://<LAN-OR-VPN-IP>:8080/mobile` (or `/m`) |
| OpenAI-Compatible API | `http://127.0.0.1:8080/v1` |
| Burn-After-Reading Share | `POST /api/links/create` → `/share/{token}` |

> Note: Sample role cards in `role_setting.txt` are preserved in their original form; you can freely edit or add roles in any language via CLI `[M]` or the Web UI Role Switcher button.

---

## Project Structure

```text
├── qidong.bat               # Main Windows launcher (ASCII/UTF-8, chcp 65001)
├── ai_cpu_policy.py         # Dynamic Hybrid CPU P-core / E-core affinity scheduler & SQLite undo journal
├── llama_fetcher.py         # Auto hardware detector & llama.cpp + CUDA runtime downloader
├── model_fetcher.py         # Optional GGUF downloader (Hugging Face / hf-mirror / direct URL)
├── remote_access.py         # Optional regional remote-access installer, tunnel-with-model & Access Token helper
├── model_manager.py         # Multi-drive + subfolder GGUF scanner, split-GGUF merger, MoE+PLE & mmproj planner
├── memory_optimizer.py      # PID-isolated VRAM/RAM cleanup, foreground game exemption & auto-restore guardian
├── role_manager.py          # CLI & Web UI role preset manager + Jinja template sync
├── server_core.py           # FastAPI Web & API Hub, optional auth middleware, /mobile UI & reverse proxy
├── db_manager.py            # SQLite WAL conversation store & burn-after-reading share links
├── network_helper.py        # LAN / Tailscale / EasyTier / ZeroTier IP detector
├── thinking_parser.py       # <think> reasoning tag parser
├── model_dirs.txt           # Cross-drive external model directory list
├── cleanup_apps.txt         # Editable background process list for Optimization Mode [2]
├── role_setting.txt         # Role preset cards
├── _active_template.jinja   # Custom Qwen chat template
├── requirements.txt         # Optional Python dependencies for Web Hub
├── README.md / README_ZH.md # Bilingual documentation
├── models/                  # Local .gguf model folder
└── web/                     # Static Web UI assets
```

---

## License

MIT License — see [LICENSE](LICENSE).
Static Web UI assets under `web/_app/` originate from [ggml-org/llama.cpp](https://github.com/ggml-org/llama.cpp) (MIT).
