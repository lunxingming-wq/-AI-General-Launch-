# qidong 与 ComfyUI 共用显卡

## 先用普通模式

把 ComfyUI 便携版放在启动器旁的 `ComfyUI_windows_portable` 文件夹中，或将环境变量 `COMFYUI_HOME` 设为包含 `ComfyUI/main.py` 和 `python_embeded/python.exe` 的目录。已有服务监听本机 8188 时，启动器直接复用。

- 在主菜单或模型运行中的控制台按 **C** 打开绘图。也可运行 `qidong.bat /comfy`。
- Web 中枢运行时，在本机打开 [聊天与绘图](http://127.0.0.1:8080/workspace.html)。中枢未启动时，C 打开 [独立绘图页](http://127.0.0.1:8188/)。
- 普通模式不会自动为绘图腾出显存。启动器不会将 ComfyUI 转发到公网。网页输入框里的 C 和 U 不触发控制台快捷键。

## 可选的自动交接

需要 Windows、同一用户账户下运行的两端程序、能构建对应版本的 llama.cpp 源码，以及单独的 ComfyUI 源码副本。发行包只提供补丁。两端都安装后，在策略确认页按 **G** 开启。默认关闭。

聊天完成当前回复后，绘图任务可以取得显卡。语言模型空闲 15 分钟后也会卸载。按控制台 **U** 或本机工作页的卸载按钮可主动请求卸载。绘图队列清空约 8 秒后释放缓存，下一条推理请求会重新载入语言模型。支持专家缓存时，启动器按模型文件记录常用专家编号，重新加载仍需要时间。缓存记录保存在 `%LOCALAPPDATA%\qidong\gpu-handoff`，不包含聊天正文。

### 1. 构建匹配的引擎

保留普通引擎和原版 ComfyUI。下面在启动器目录执行 PowerShell，使用同级目录中的干净源码副本。请先准备好 Git、CMake、Visual Studio C++ 工具链和所选后端的依赖。示例选择 CUDA。纯 CPU 构建可将 `GGML_CUDA` 改为 `OFF`。任一命令出错时停止，尤其要检查补丁是否匹配。构建目录应为新目录。

```powershell
$Project = (Get-Location).Path
$Core = (Resolve-Path ..\llama.cpp).Path
$Rev = '1579b0254'
$Patch = Join-Path $Project 'extensions\llama.cpp'
$Build = Join-Path $Core 'build-qidong'
$Out = Join-Path $Project 'tools\gpu-handoff'
git -C $Core checkout --detach $Rev
git -C $Core apply --check "$Patch\llama-$Rev.patch" "$Patch\llama-idle-control.patch"
git -C $Core apply "$Patch\llama-$Rev.patch" "$Patch\llama-idle-control.patch"
cmake -S $Core -B $Build -DBUILD_SHARED_LIBS=ON -DGGML_CUDA=ON -DLLAMA_BUILD_SERVER=ON
cmake --build $Build --config Release --target llama-server
New-Item -ItemType Directory -Force -Path $Out
Copy-Item "$Build\bin\Release\*.dll" $Out
Copy-Item "$Build\bin\Release\llama-server-idle.exe" $Out
```

补丁适配 [llama.cpp](https://github.com/ggml-org/llama.cpp) 的 `1579b0254` 与 `7f6ead10d`，任选其一，配合通用的 `llama-idle-control.patch`。使用对应版本的普通引擎，确保 CUDA 运行库可用。注册会记录普通引擎路径和本机 `llama.dll` 的 SHA-256，用于检测后续变动。它无法替你确认自编译引擎使用了哪份源码。普通引擎升级后需要重新匹配。

### 2. 安装绘图端补丁

适配 [ComfyUI](https://github.com/Comfy-Org/ComfyUI) 提交 `eee59185ff4f43ae2d9ad122b245619d27d9daad`。请在未运行的独立便携版副本上操作。若你的 ComfyUI 放在其他目录，将第一行换成实际路径。

```powershell
$env:COMFYUI_HOME = (Resolve-Path .\ComfyUI_windows_portable).Path
$Worker = Join-Path $env:COMFYUI_HOME 'ComfyUI'
$Patch = Join-Path $Project 'extensions\comfyui'
git -C $Worker apply --check "$Patch\worker.patch"
git -C $Worker apply "$Patch\worker.patch"
Copy-Item "$Patch\qidong_drawing.py" $Worker
```

### 3. 注册并验证

将 `--original` 后的路径换成启动器使用的普通引擎路径。用同一个 PowerShell 窗口启动，以便继承环境变量。检查通过后重启绘图端，选择语言模型并按 G。已在 8188 运行的旧进程不会自动加载新补丁。

```powershell
python gpu_handoff.py --register $Rev --original .\llama-server.exe
python gpu_handoff.py --check
.\qidong.bat
```

回退时按 G 关闭联动，使用保留的普通引擎与原版 ComfyUI。测试可以在项目根目录运行 `python -m unittest discover`。

### 验证本地热专家记录

在推荐策略确认页开启 **G**。固定分层模型可按 **H** 切到动态专家缓存。查看最终参数中是否包含正数 `--moe-cache-mib`。完成回复后按控制台 **U**，再发一条消息。首次学习和找到已有文件都会有提示，恢复成功以引擎的 `Restored N hot experts` 为准。直接强行关闭进程可能丢失最近的统计。

`%LOCALAPPDATA%\qidong\gpu-handoff\*.hot` 按模型及各分卷的实际路径、大小和修改时间区分。文件含层数、专家编号和使用分数，不含对话文本或模型权重。不要把个人记录或 `engine.json` 放入发布包。关闭引擎后可删除本机的 `.hot` 文件重新学习。目录联接与其真实路径会识别为同一位置，仍校验标准引擎的 DLL 指纹。

## English

Press **C** in the main menu or running model console to start or reuse local ComfyUI. Set `COMFYUI_HOME` to a portable installation or put it under `ComfyUI_windows_portable`. The shared workspace opens on localhost port 8080. Without the web hub, C opens ComfyUI on port 8188. Standard mode works without patches and does not manage GPU ownership.

Automatic handoff is opt-in. Use clean, separate source copies and the three PowerShell blocks above. Build the matching shared llama.cpp server from revision `1579b0254` or `7f6ead10d`, apply the worker patch to ComfyUI revision `eee59185ff4f43ae2d9ad122b245619d27d9daad`, and register the path to the standard engine built from that same revision. Stop if any command fails. Restart ComfyUI after patching and run both programs under the same Windows account. Registration records the original DLL hash to detect upgrades. Rebuild and register again after changing the engine.

Enable **G** at strategy confirmation. Drawing waits for the active reply and takes priority over new inference. The model also sleeps after 15 idle minutes or on **U** in the console. The worker releases its cache about 8 seconds after the drawing queue empties. The next chat request wakes the model. Supported MoE models keep local hot-expert profiles. Disable G and use your unmodified copies to revert.

### Verify local expert profiles

With **G** enabled in recommended mode, **H** switches a fixed split to a dynamic cache. Look for a positive `--moe-cache-mib`. Finish a reply, press **U** in the console, then send another message. The launcher reports whether it found a file. The engine reports the actual count with `Restored N hot experts`. Forced termination may lose recent statistics.

`%LOCALAPPDATA%\qidong\gpu-handoff\*.hot` files are keyed by each model shard's resolved path, size and modification time. They contain layer and expert identifiers and usage scores, without conversation text or model weights. Keep these files and `engine.json` out of distributions. Stop the engine and remove its profile to reset learning. Directory junctions resolve to the same location while the standard DLL fingerprint is still checked.

## Source notices

The llama.cpp patches are distributed with the [ggml authors' MIT license](llama.cpp/LICENSE). The [ComfyUI integration](comfyui/) is distributed under its [GPLv3 license](comfyui/LICENSE). The launcher retains its [MIT license](../LICENSE). No third-party executables, model weights, GPU runtimes or personal configuration files are included.
