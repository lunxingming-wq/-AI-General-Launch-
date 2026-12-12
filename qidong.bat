@echo off
setlocal EnableDelayedExpansion

chcp 65001 >nul
title Local LLM Smart Launcher (Adaptive Hardware & Hybrid CPU Edition)
color 0B

cd /d "%~dp0"
if not defined QIDONG_ECORE_CHILD set "QIDONG_DRAW_PATH=%PATH%"
set "BASE_DIR=%~dp0"

rem =====================================================
rem Auto-Detect Available Python Environment
rem =====================================================
set "PYTHON="
if exist "%~dp0venv\Scripts\python.exe" set "PYTHON=%~dp0venv\Scripts\python.exe"
if not defined PYTHON if exist "%~dp0.venv\Scripts\python.exe" set "PYTHON=%~dp0.venv\Scripts\python.exe"
if not defined PYTHON if exist "%~dp0python\python.exe" set "PYTHON=%~dp0python\python.exe"
if not defined PYTHON if exist "%~dp0runtime\python.exe" set "PYTHON=%~dp0runtime\python.exe"
if not defined PYTHON (
    where python.exe >nul 2>nul && (
        for /f "delims=" %%P in ('where python.exe 2^>nul') do (
            echo %%P | findstr /i "WindowsApps" >nul
            if errorlevel 1 (
                "%%P" -c "exit(0)" >nul 2>nul
                if not errorlevel 1 if not defined PYTHON set "PYTHON=%%P"
            )
        )
    )
)
if not defined PYTHON set "PYTHON=python"

"%PYTHON%" -c "exit(0)" >nul 2>nul
if errorlevel 1 (
    cls
    echo ============================================================
    echo [Error] No working Python 3.9+ environment was detected!
    echo ============================================================
    echo  qidong requires Python 3.9+ ^(standard library only for the
    echo  launcher, hardware auto-fetcher, and model downloader^).
    echo.
    echo  Options:
    echo   1. Download from https://www.python.org/downloads/windows/
    echo      ^(IMPORTANT: check "Add python.exe to PATH" during setup^)
    echo   2. Or extract an embedded/portable Python into "%~dp0python\"
    echo   3. Or press [W] below to install Python 3.12 via winget
    echo.
    set "py_fix="
    set /p py_fix=Press [W] to install via winget, or Enter to exit: 
    if /I "!py_fix!"=="W" (
        winget install --id Python.Python.3.12 -e
        echo.
        echo Please close and re-open qidong.bat after installation completes.
    )
    pause
    exit /b 1
)

rem =====================================================
rem Dynamic CPU Topology Detection (Hybrid P/E-Cores vs Uniform)
rem =====================================================
set "CPU_IS_HYBRID=0"
set "CPU_P_THREADS=4"
set "CPU_P_MASK=0"
set "CPU_E_MASK=0"
set "CPU_DESC=Auto CPU threads"
set "CPU_FLAGS="
if /I "%~1"=="/comfy" (
    "%PYTHON%" "%~dp0comfy_launcher.py"
    exit /b !errorlevel!
)
for /f "usebackq tokens=1,2,3,4,5,6,7 delims=|" %%A in (`""%PYTHON%" "%~dp0ai_cpu_policy.py" --detect-bat --include-affinity" 2^>nul`) do (
    set "CPU_IS_HYBRID=%%A"
    set "CPU_P_THREADS=%%B"
    set "CPU_P_MASK=%%C"
    set "CPU_E_MASK=%%D"
    set "CPU_DESC=%%E"
    set "CPU_FLAGS=%%F"
    if not defined QIDONG_ECORE_CHILD set "QIDONG_DRAW_AFFINITY=%%G"
)

if "!CPU_IS_HYBRID!"=="1" if not "!CPU_E_MASK!"=="0" if not defined QIDONG_ECORE_CHILD (
    set "QIDONG_ECORE_CHILD=1"
    start "" /b /wait /affinity !CPU_E_MASK! "%ComSpec%" /d /s /c ""%~f0" %*"
    exit /b !errorlevel!
)
set "QIDONG_ECORE_CHILD="

rem =====================================================
rem Locate llama-server Directory & Mount CUDA Runtime DLLs
rem =====================================================
set "LLAMA_DIR=%~dp0"
if not exist "%~dp0llama-server.exe" (
    for /d %%L in ("%~dp0llama-*bin*") do (
        if exist "%%~fL\llama-server.exe" set "LLAMA_DIR=%%~fL"
    )
)
if "!LLAMA_DIR:~-1!"=="\" set "LLAMA_DIR=!LLAMA_DIR:~0,-1!"
set "PATH=%LLAMA_DIR%;%PATH%"
for /d %%C in ("%~dp0cudart-llama-bin-*") do set "PATH=%%~fC;!PATH!"

set "REMOTE_PENDING="
set "NEED_REOPT=0"
set "opt_choice=4"

rem =====================================================
rem 1. Model Selection Main Menu
rem =====================================================
:SELECT_MODEL
set m_count=0
for /f "usebackq tokens=1,2,3,4,5,6,7,8,9,10,11,12,13 delims=|" %%A in (`""%PYTHON%" "%~dp0model_manager.py" --list" 2^>nul`) do (
    set /a m_count+=1
    set "MODEL_!m_count!=%%B"
    set "MODEL_PATH_!m_count!=%%B"
    set "MODEL_NAME_!m_count!=%%C"
    set "MODEL_SIZE_!m_count!=%%D"
    set "MODEL_OVERSIZED_!m_count!=%%E"
    set "MODEL_HIGH_NGL_!m_count!=%%F"
    set "MODEL_LOW_NGL_!m_count!=%%G"
    set "MODEL_BLOCKS_!m_count!=%%H"
    set "MODEL_REMAIN_HIGH_!m_count!=%%I"
    set "MODEL_REMAIN_LOW_!m_count!=%%J"
    set "MODEL_PURE_RAM_CTX_!m_count!=%%K"
    set "MODEL_PURE_RAM_CTX_LABEL_!m_count!=%%L"
    set "MODEL_REMAIN_RAM_!m_count!=%%M"
)

if !m_count!==0 goto EMPTY_MODEL_MENU

cls
echo ============================================================
echo              Local LLM Smart Launcher - Models
echo  Engine Dir: !LLAMA_DIR!
echo  CPU Policy: !CPU_DESC!
echo ============================================================
for /L %%I in (1,1,!m_count!) do (
    echo  [%%I] !MODEL_NAME_%%I! ^(!MODEL_SIZE_%%I!^)
)
echo ------------------------------------------------------------
echo  [F] Install / Update llama-server ^& CUDA runtime ^(auto-detect HW^)
echo  [D] Download GGUF models ^(Hugging Face / China hf-mirror / URL^)
echo  [C] Start / open local ComfyUI
echo  [R] Remote Access ^& Security ^(Tailscale / EasyTier / Tunnel + Token^)
echo  [I] Install Web Hub Python dependencies ^(requirements.txt^)
echo  [0] Exit
echo ============================================================
echo.
:MODEL_INPUT
set "m_choice="
set /p m_choice=Select a model or action ^(Enter for [1]^): 
if defined m_choice set "m_choice=!m_choice: =!"
if "!m_choice!"=="" set "m_choice=1"
if /I "!m_choice!"=="F" goto MENU_FETCH_ENGINE
if /I "!m_choice!"=="D" goto MENU_DOWNLOAD
if /I "!m_choice!"=="C" goto MENU_COMFY
if /I "!m_choice!"=="R" goto MENU_REMOTE
if /I "!m_choice!"=="I" goto INSTALL_DEPS
if "!m_choice!"=="0" (
    "%PYTHON%" "%~dp0memory_optimizer.py" --restore
    exit /b 0
)

set "bad=!m_choice!"
for /l %%D in (0,1,9) do if defined bad set "bad=!bad:%%D=!"
if defined bad goto BAD_MODEL
if "!m_choice:~0,1!"=="0" goto BAD_MODEL
if !m_choice! GTR !m_count! goto BAD_MODEL
if not defined MODEL_!m_choice! goto BAD_MODEL
goto PICK_MODEL
:BAD_MODEL
echo Choose a menu letter or a number from 1 to !m_count!.
goto MODEL_INPUT
:PICK_MODEL
if not exist "!MODEL_PATH_%m_choice%!" (
    echo Model file moved. Press any key to refresh.
    pause >nul
    goto SELECT_MODEL
)
set "MODEL=!MODEL_PATH_%m_choice%!"
set "MODEL_NAME=!MODEL_NAME_%m_choice%!"
set "MODEL_SIZE=!MODEL_SIZE_%m_choice%!"
set "IS_OVERSIZED=!MODEL_OVERSIZED_%m_choice%!"
set "HIGH_NGL=!MODEL_HIGH_NGL_%m_choice%!"
set "LOW_NGL=!MODEL_LOW_NGL_%m_choice%!"
set "BLOCKS=!MODEL_BLOCKS_%m_choice%!"
set "REMAIN_HIGH=!MODEL_REMAIN_HIGH_%m_choice%!"
set "REMAIN_LOW=!MODEL_REMAIN_LOW_%m_choice%!"
set "PURE_RAM_CTX=!MODEL_PURE_RAM_CTX_%m_choice%!"
set "PURE_RAM_CTX_LABEL=!MODEL_PURE_RAM_CTX_LABEL_%m_choice%!"
set "REMAIN_RAM=!MODEL_REMAIN_RAM_%m_choice%!"

:: Smart multimodal vision projector matching (prevents mismatching unrelated mmproj)
set "MMPROJ="
for /f "usebackq delims=" %%M in (`""%PYTHON%" "%~dp0model_manager.py" --find-mmproj "!MODEL!"" 2^>nul`) do (
    if exist "%%~fM" set "MMPROJ=%%~fM"
)
goto SELECT_OPTIMIZE

:EMPTY_MODEL_MENU
cls
echo ============================================================
echo   No GGUF model files found in "models\" or "model_dirs.txt"
echo ============================================================
echo   Place .gguf files into "models\", add external disk paths
echo   to "model_dirs.txt", or download a starter model below:
echo.
echo  [D] Download GGUF models ^(Hugging Face / China hf-mirror / URL^)
echo  [F] Install / Update llama-server ^& CUDA runtime ^(auto-detect HW^)
echo  [C] Start / open local ComfyUI
echo  [R] Remote Access ^& Security ^(optional regional VPN/Tunnel + Token^)
echo  [I] Install Web Hub Python dependencies ^(requirements.txt^)
echo  [0] Exit
echo ============================================================
echo.
:EMPTY_INPUT
set "empty_choice="
set /p empty_choice=Select option ^(default 0^): 
if defined empty_choice set "empty_choice=!empty_choice: =!"
if /I "!empty_choice!"=="D" goto MENU_DOWNLOAD
if /I "!empty_choice!"=="F" goto MENU_FETCH_ENGINE
if /I "!empty_choice!"=="C" goto MENU_COMFY
if /I "!empty_choice!"=="R" goto MENU_REMOTE
if /I "!empty_choice!"=="I" goto INSTALL_DEPS
if defined empty_choice if not "!empty_choice!"=="0" goto EMPTY_INPUT
exit /b 0

:MENU_FETCH_ENGINE
cls
"%PYTHON%" "%~dp0llama_fetcher.py" menu --dir "%LLAMA_DIR%"
echo.
pause
goto SELECT_MODEL

:MENU_DOWNLOAD
cls
"%PYTHON%" "%~dp0model_fetcher.py" menu
echo.
pause
goto SELECT_MODEL

:MENU_COMFY
"%PYTHON%" "%~dp0comfy_launcher.py"
echo.
if !m_count!==0 goto EMPTY_INPUT
goto MODEL_INPUT

:MENU_REMOTE
cls
netstat -ano 2>nul | findstr /R /C:":8080 .*LISTENING" >nul
if not errorlevel 1 (
    "%PYTHON%" "%~dp0remote_access.py" menu
) else (
    "%PYTHON%" "%~dp0remote_access.py" menu --select-for-launch
    if "!errorlevel!"=="6" (
        set "REMOTE_PENDING=1"
        goto SELECT_MODEL
    )
)
echo.
pause
goto SELECT_MODEL

:INSTALL_DEPS
cls
echo ============================================================
echo        Install Web Hub Python Dependencies ^(Optional^)
echo ============================================================
echo  Python  : %PYTHON%
echo  Packages: fastapi, uvicorn, aiohttp ^(from requirements.txt^)
echo.
echo  [1] Official PyPI ^(Global^)
echo  [2] Tsinghua Mirror ^(Mainland China - pypi.tuna.tsinghua.edu.cn^)
echo  [0] Back
echo ============================================================
echo.
set "pip_choice="
set /p pip_choice=Select mirror ^(default 1^): 
if defined pip_choice set "pip_choice=!pip_choice: =!"
if "!pip_choice!"=="0" goto SELECT_MODEL
if "!pip_choice!"=="" set "pip_choice=1"
echo.
if "!pip_choice!"=="2" (
    "%PYTHON%" -m pip install -r "%~dp0requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
) else (
    "%PYTHON%" -m pip install -r "%~dp0requirements.txt"
)
echo.
pause
goto SELECT_MODEL

rem =====================================================
rem 2. VRAM & RAM Deep Cleanup (Per-Session Isolated Guardian)
rem =====================================================
:SELECT_OPTIMIZE
cls
"%PYTHON%" "%~dp0memory_optimizer.py" --menu "!MODEL_NAME!" "!MODEL_SIZE!"
echo.
set "opt_choice="
set /p opt_choice=Select optimization mode ^(Enter for [1]^): 
if defined opt_choice set "opt_choice=!opt_choice: =!"
if "!opt_choice!"=="0" (
    "%PYTHON%" "%~dp0memory_optimizer.py" --restore
    set "m_choice="
    goto SELECT_MODEL
)
if "!opt_choice!"=="" set "opt_choice=1"
if not "!opt_choice!"=="1" if not "!opt_choice!"=="2" if not "!opt_choice!"=="3" if not "!opt_choice!"=="4" (
    echo [Tip] Invalid input. Enter 1-4, or 0 to return to model selection.
    timeout /t 2 >nul 2>nul
    goto SELECT_OPTIMIZE
)
call :CHECK_AI_PORTS
if errorlevel 1 goto SELECT_MODEL
if "!opt_choice!"=="4" (
    set "NEED_REOPT=0"
    echo.
    echo [Info] Keeping current memory/VRAM state unchanged...
    timeout /t 1 >nul 2>nul
    goto SELECT_STRATEGY
)
"%PYTHON%" "%~dp0memory_optimizer.py" --optimize !opt_choice! --ask-game-exception
if "!errorlevel!"=="10" goto SELECT_OPTIMIZE
if errorlevel 1 goto OPTIMIZE_FAILED
set "NEED_REOPT=0"
goto SHOW_STRATEGY

rem =====================================================
rem 3. Execution Strategy & VRAM Allocation Menu
rem =====================================================
:SELECT_STRATEGY
cls
:SHOW_STRATEGY
echo.
echo ============================================================
echo Selected Model: !MODEL_NAME! ^(!MODEL_SIZE!^)
if defined MMPROJ echo Vision Component: !MMPROJ!
echo ============================================================
echo.
if "!IS_OVERSIZED!"=="1" goto OVERSIZED_MENU

echo Choose a runtime strategy:
echo.
echo [1] Full-Speed VRAM Mode ^(Model ^& Context fully on GPU^)
echo [2] Model in VRAM + KV Cache in RAM ^(Long-Context Split Mode, -nkvo^)
echo [3] Balanced Multitask Mode ^(Reserves ~4GB VRAM for foreground apps^)
echo [4] Custom VRAM Cap Mode ^(Enter exact VRAM budget in GB^)
echo [5] Pure RAM Compute Mode ^(0 VRAM Used^)
echo.
echo ------------------------------------------------------------
echo [0] Back to VRAM/RAM Optimization
echo ============================================================
set "s_choice="
set /p s_choice=Select strategy ^(default 1^): 
if defined s_choice set "s_choice=!s_choice: =!"
if "!s_choice!"=="0" goto BACK_TO_OPTIMIZE
if "!s_choice!"=="" set "s_choice=1"
if "!s_choice!"=="4" goto CUSTOM_VRAM_MENU
goto APPLY_STRATEGY

:OVERSIZED_MENU
echo Large / MoE model detected ^(!MODEL_SIZE!^). Available hybrid strategies:
echo.
echo [1] Max GPU Acceleration / Adaptive MoE ^(GPU layers, -ncmoe RAM, or -cmoe mmap^)
echo [2] Model in VRAM + KV Cache in RAM ^(32K-64K long context, KV in RAM^)
echo [3] Balanced Hybrid Mode ^(Reserves ~4-5GB VRAM for foreground apps^)
echo [4] Custom VRAM Cap Mode ^(Enter exact VRAM limit in GB^)
echo [5] Pure RAM Extreme Mode ^(0 VRAM Used + SSD mmap^)
echo.
echo ------------------------------------------------------------
echo [0] Back to VRAM/RAM Optimization
echo ============================================================
set "s_choice="
set /p s_choice=Select strategy ^(recommended 1^): 
if defined s_choice set "s_choice=!s_choice: =!"
if "!s_choice!"=="0" goto BACK_TO_OPTIMIZE
if "!s_choice!"=="" set "s_choice=1"
if "!s_choice!"=="4" goto CUSTOM_VRAM_MENU
goto APPLY_STRATEGY

:OPTIMIZE_FAILED
echo.
echo [Error] Optimization failed; review the messages above. Press any key to return.
pause >nul
:BACK_TO_OPTIMIZE
"%PYTHON%" "%~dp0memory_optimizer.py" --restore
set "NEED_REOPT=1"
set "opt_choice="
goto SELECT_OPTIMIZE

:CUSTOM_VRAM_MENU
cls
echo ============================================================
echo Current Model: !MODEL_NAME! ^(!MODEL_SIZE!^)
echo Select target VRAM limit ^(GB, KV cache stays in RAM^):
echo ============================================================
echo  [1] 2.5 GB   [2] 4.0 GB   [3] 6.0 GB   [4] 8.0 GB   [5] Custom Input
echo  [0] Back to Strategy Selection
echo ============================================================
set "v_choice="
set /p v_choice=Select preset or type GB directly ^(default 3^): 
if defined v_choice set "v_choice=!v_choice: =!"
if "!v_choice!"=="0" goto SELECT_STRATEGY
if "!v_choice!"=="" set "v_choice=3"
set "TARGET_VRAM=6.0"
if "!v_choice!"=="1" set "TARGET_VRAM=2.5"
if "!v_choice!"=="2" set "TARGET_VRAM=4.0"
if "!v_choice!"=="3" set "TARGET_VRAM=6.0"
if "!v_choice!"=="4" set "TARGET_VRAM=8.0"
if "!v_choice!"=="5" goto CUSTOM_VRAM_INPUT
if not "!v_choice!"=="1" if not "!v_choice!"=="2" if not "!v_choice!"=="3" if not "!v_choice!"=="4" set "TARGET_VRAM=!v_choice!"
goto APPLY_STRATEGY

:CUSTOM_VRAM_INPUT
set "input_vram="
set /p input_vram=Enter target VRAM size in GB ^(e.g. 6.5^): 
if defined input_vram set "TARGET_VRAM=!input_vram!"
goto APPLY_STRATEGY

:APPLY_STRATEGY
set "QIDONG_HOT_EXPERTS="
if not defined QIDONG_GPU_HANDOFF set "QIDONG_GPU_HANDOFF=0"
set "QIDONG_EXPERT_MIB="
set "QIDONG_COMPARE_CACHE="
:SELECT_PARALLEL
echo.
echo Choose parallel generation slots ^(1, 2, 3, or 4^). Multiple slots share model ^& context.
set "PARALLEL_SLOTS=1"
set /p PARALLEL_SLOTS=Enter slots ^(Enter for 1, 0 to go back^):
if defined PARALLEL_SLOTS set "PARALLEL_SLOTS=!PARALLEL_SLOTS: =!"
if "!PARALLEL_SLOTS!"=="0" goto SELECT_STRATEGY
for %%S in (1 2 3 4) do if "!PARALLEL_SLOTS!"=="%%S" goto CALC_CURRENT_STRATEGY
echo [Tip] Please enter an integer between 1 and 4.
goto SELECT_PARALLEL

:CALC_CURRENT_STRATEGY
set "NGL="
echo.
echo Calculating optimal layer offload and context capacity...
if not defined TARGET_VRAM set "TARGET_VRAM=0.0"
for /f "usebackq tokens=1,2,3,4,5,6,7,8 delims=:" %%A in (`""%PYTHON%" "%~dp0model_manager.py" --calc-strategy "!MODEL!" "!s_choice!" "!IS_OVERSIZED!" "!TARGET_VRAM!" "!opt_choice!" "!PARALLEL_SLOTS!""`) do (
    set "NGL=%%A"
    set "CTX=%%B"
    set "MODE=%%C"
    set "EXTRA_FLAGS=%%D"
    set "REMAIN_LAYERS=%%E"
    set "MODEL_VRAM_EST=%%F"
    set "APPLIED_VRAM=%%G"
    set "TOTAL_BLOCKS=%%H"
)
set "QIDONG_REFRESH_PROFILE="
if not defined NGL (
    set "QIDONG_RESTART="
    echo Cannot fit or calculate this configuration. Select a different strategy.
    pause
    goto SELECT_STRATEGY
)
set /a SLOT_CTX=CTX/PARALLEL_SLOTS
echo Total context !CTX!, !PARALLEL_SLOTS! slots, !SLOT_CTX! tokens per slot.
if not defined MODE set "MODE=Default Hybrid Mode"
if not defined EXTRA_FLAGS set "EXTRA_FLAGS="
if "!EXTRA_FLAGS!"=="-" set "EXTRA_FLAGS="
if not defined REMAIN_LAYERS set "REMAIN_LAYERS=0"
if not defined MODEL_VRAM_EST set "MODEL_VRAM_EST=0"
if not defined APPLIED_VRAM set "APPLIED_VRAM=0"
if not defined TOTAL_BLOCKS set "TOTAL_BLOCKS=48"

echo.
echo ------------------------------------------------------------
:SHOW_CURRENT_STRATEGY
echo [Auto Strategy Calculation Complete]
echo  * Run Mode   : !MODE!
echo  * VRAM Target: !APPLIED_VRAM! GB  ^|  GPU Layers: !NGL! / !TOTAL_BLOCKS!
echo  * Context    : !CTX! Tokens  ^|  CPU Policy: !CPU_DESC!
echo  * Extra Flags: !EXTRA_FLAGS!
echo ------------------------------------------------------------
set "CACHE_MIB=0"
if "!s_choice!"=="1" if defined EXTRA_FLAGS if not "!EXTRA_FLAGS:--moe-cache-mib =!"=="!EXTRA_FLAGS!" (
    set "cache_tail=!EXTRA_FLAGS:*--moe-cache-mib =!"
    for /f "tokens=1" %%M in ("!cache_tail!") do set "CACHE_MIB=%%M"
)
if defined QIDONG_HOT_EXPERTS if !CACHE_MIB! LEQ 0 (
    echo Hot cache unavailable for this plan. Returning to automatic placement.
    goto RESET_HOT_EXPERTS
)
set "CAN_SWITCH_HOT=!QIDONG_HOT_EXPERTS!"
if "!s_choice!"=="1" if defined EXTRA_FLAGS if not "!EXTRA_FLAGS:-ncmoe =!"=="!EXTRA_FLAGS!" set "CAN_SWITCH_HOT=1"
set "CAN_COMPARE="
set "CAN_EDIT_CACHE=!QIDONG_EXPERT_MIB!"
if !CACHE_MIB! GTR 0 set "CAN_EDIT_CACHE=1"
if !CACHE_MIB! GEQ 512 set "CAN_COMPARE=1"
if not defined CAN_COMPARE set "QIDONG_COMPARE_CACHE="
if "!QIDONG_GPU_HANDOFF!"=="1" (
    echo [G] GPU handoff ON. Unload after a reply for drawing or after 15 idle minutes.
) else (
    echo [G] GPU handoff OFF. Requires the optional engine and ComfyUI integration.
)
if "!QIDONG_GPU_HANDOFF!"=="1" if !CACHE_MIB! GTR 0 echo Hot expert history enabled for this model. Saved locally on unload.
if defined CAN_SWITCH_HOT (
    if defined QIDONG_HOT_EXPERTS (
        echo [H] Dynamic expert cache selected. Press H to restore automatic placement.
    ) else (
        echo [H] Fixed experts. Enable G, then press H for dynamic caching and local history.
    )
)
echo [R] Recheck available memory and recalculate. [P] Change slot count.
if defined CAN_EDIT_CACHE echo [4] Edit expert cache ^(now !CACHE_MIB! MiB^). Enter keeps this plan.
if defined QIDONG_EXPERT_MIB echo     Requested cap !QIDONG_EXPERT_MIB! MiB. Free VRAM may limit it.
if defined CAN_COMPARE echo [B] Compare !CACHE_MIB! MiB with a smaller cache on launch. Press B again to cancel.
if defined QIDONG_COMPARE_CACHE echo     Benchmark enabled. The launcher will report speeds and the chosen size.
echo [1] Confirm strategy and continue ^(Enter for default^)
echo [0] Back to re-select strategy
echo ============================================================
set "strat_confirm="
set /p strat_confirm=Confirm ^(default 1^): 
if defined strat_confirm set "strat_confirm=!strat_confirm: =!"
if /i "!strat_confirm!"=="G" (
    if "!QIDONG_GPU_HANDOFF!"=="1" (
        set "QIDONG_GPU_HANDOFF=0"
    ) else (
        "%PYTHON%" "%~dp0gpu_handoff.py" --check
        if not errorlevel 1 set "QIDONG_GPU_HANDOFF=1"
    )
    if defined QIDONG_HOT_EXPERTS if not "!QIDONG_GPU_HANDOFF!"=="1" goto RESET_HOT_EXPERTS
    goto SHOW_CURRENT_STRATEGY
)
if /i "!strat_confirm!"=="H" if defined CAN_SWITCH_HOT (
    if not "!QIDONG_GPU_HANDOFF!"=="1" (
        echo Enable G first.
        goto SHOW_CURRENT_STRATEGY
    )
    if defined QIDONG_HOT_EXPERTS goto RESET_HOT_EXPERTS
    set "QIDONG_HOT_EXPERTS=1"
    goto CHANGE_HOT_EXPERTS
)
if /i "!strat_confirm!"=="B" if defined CAN_COMPARE (
    if defined QIDONG_COMPARE_CACHE (set "QIDONG_COMPARE_CACHE=") else set "QIDONG_COMPARE_CACHE=1"
    goto SHOW_CURRENT_STRATEGY
)
if /i "!strat_confirm!"=="R" (
    set "QIDONG_REFRESH_PROFILE=1"
    goto CALC_CURRENT_STRATEGY
)
if /i "!strat_confirm!"=="P" goto SELECT_PARALLEL
if "!strat_confirm!"=="4" if defined CAN_EDIT_CACHE goto EDIT_EXPERT_CACHE
if "!strat_confirm!"=="0" (
    set "QIDONG_RESTART="
    set "s_choice="
    set "TARGET_VRAM="
    goto SELECT_STRATEGY
)
if defined strat_confirm if not "!strat_confirm!"=="1" goto SHOW_CURRENT_STRATEGY
if defined QIDONG_RESTART (
    set "QIDONG_RESTART="
    goto START
)
goto SELECT_TEMPLATE

:RESET_HOT_EXPERTS
set "QIDONG_HOT_EXPERTS="
:CHANGE_HOT_EXPERTS
set "QIDONG_EXPERT_MIB="
set "QIDONG_COMPARE_CACHE="
goto CALC_CURRENT_STRATEGY

:EDIT_EXPERT_CACHE
echo Enter a positive multiple of 256 MiB. A restores automatic sizing. Enter keeps this plan.
set "cache_input="
set /p "cache_input=Expert cache limit in MiB: "
if not defined cache_input goto SHOW_CURRENT_STRATEGY
if /i "!cache_input!"=="A" (
    if not defined QIDONG_EXPERT_MIB goto SHOW_CURRENT_STRATEGY
    set "QIDONG_EXPERT_MIB="
    goto CALC_CURRENT_STRATEGY
)
set "cache_non_digits=!cache_input!"
for /l %%D in (0,1,9) do if defined cache_non_digits set "cache_non_digits=!cache_non_digits:%%D=!"
if defined cache_non_digits goto BAD_CACHE_INPUT
if not "!cache_input:~8,1!"=="" goto BAD_CACHE_INPUT
if "!cache_input:~0,1!"=="0" goto BAD_CACHE_INPUT
set /a "cache_remainder=cache_input %% 256"
if not "!cache_remainder!"=="0" goto BAD_CACHE_INPUT
set "QIDONG_EXPERT_MIB=!cache_input!"
goto CALC_CURRENT_STRATEGY

:BAD_CACHE_INPUT
echo Enter a positive multiple of 256, e.g. 4096 or 5376.
goto EDIT_EXPERT_CACHE

:SELECT_TEMPLATE
cls
echo ============================================================
echo Selected Model: !MODEL_NAME! ^(!MODEL_SIZE!^)
echo Run Mode:       !MODE!
echo ============================================================
echo.
echo Available Role Presets ^(* marks currently active role^):
echo.
"%PYTHON%" "%~dp0role_manager.py" --list-short 2>nul
echo.
echo ------------------------------------------------------------
echo [N] Native Default Mode ^(no role injection; ideal for code/translation^)
echo [E] Temporary Custom Role ^(empty line to finish; optional permanent save^)
echo [M] Role Preset Manager ^(Add / Edit / View / Delete / Notepad^)
echo [0] Back to Strategy Selection
echo ============================================================
set "t_choice="
set /p t_choice=Select role number or action ^(Enter keeps current active role^): 
if defined t_choice set "t_choice=!t_choice: =!"
if "!t_choice!"=="0" goto SELECT_STRATEGY
if /I "!t_choice!"=="N" (
    "%PYTHON%" "%~dp0role_manager.py" --apply-none >nul 2>nul
    goto ROLE_APPLIED
)
if /I "!t_choice!"=="E" (
    "%PYTHON%" "%~dp0role_manager.py" --custom
    if errorlevel 1 goto SELECT_TEMPLATE
    goto ROLE_APPLIED
)
if /I "!t_choice!"=="M" (
    "%PYTHON%" "%~dp0role_manager.py" --manage
    goto SELECT_TEMPLATE
)
if "!t_choice!"=="" (
    "%PYTHON%" "%~dp0role_manager.py" --apply-current >nul 2>nul
    goto ROLE_APPLIED
)
"%PYTHON%" "%~dp0role_manager.py" --apply "!t_choice!" >nul
if errorlevel 1 (
    echo [Tip] Invalid input! Enter a valid role number or N / E / M / 0.
    timeout /t 2 >nul 2>nul
    goto SELECT_TEMPLATE
)

:ROLE_APPLIED
set "ROLE_NAME="
for /f "usebackq delims=" %%R in (`""%PYTHON%" "%~dp0role_manager.py" --current-name" 2^>nul`) do set "ROLE_NAME=%%R"
if not defined ROLE_NAME set "ROLE_NAME=Native Default (No Role)"
goto SELECT_LIMIT

rem =====================================================
rem 5. Max Generation Length, Parallel Slots & Access Mode
rem =====================================================
:SELECT_LIMIT
cls
echo ============================================================
echo Configuration Summary:
echo Model:    !MODEL_NAME! ^(!MODEL_SIZE!^)
echo Strategy: !MODE!
echo Role:     !ROLE_NAME!
echo ============================================================
echo.
echo Select maximum tokens per single response:
echo  [1] Short Response   ^(Limit 1500 Tokens^)
echo  [2] Medium Response  ^(Limit 3000 Tokens^)
echo  [3] Long Response    ^(Limit 7500 Tokens^)
echo  [4] Ultra-Long Draft ^(Limit 12000 Tokens^)
echo  [5] Unlimited        ^(Stop at EOS, recommended for thinking models, -1^)
echo ------------------------------------------------------------
echo  [0] Back to Role Selection
echo ============================================================
set "limit_choice="
set "N_PREDICT=-1"
set /p limit_choice=Select option ^(default 5 Unlimited, or type custom integer^): 
if defined limit_choice set "limit_choice=!limit_choice: =!"
if "!limit_choice!"=="0" goto SELECT_TEMPLATE
if "!limit_choice!"=="" set "limit_choice=5"
if "!limit_choice!"=="1" set "N_PREDICT=1500"
if "!limit_choice!"=="2" set "N_PREDICT=3000"
if "!limit_choice!"=="3" set "N_PREDICT=7500"
if "!limit_choice!"=="4" set "N_PREDICT=12000"
if "!limit_choice!"=="5" set "N_PREDICT=-1"
if not "!limit_choice!"=="1" if not "!limit_choice!"=="2" if not "!limit_choice!"=="3" if not "!limit_choice!"=="4" if not "!limit_choice!"=="5" (
    set /a test_num=limit_choice 2>nul
    if "!test_num!"=="!limit_choice!" set "N_PREDICT=!limit_choice!"
)

goto PARALLEL_READY

:PARALLEL_READY
if defined REMOTE_PENDING (
    set "REMOTE_PENDING="
    goto USE_TUNNEL
)

:SELECT_ACCESS
echo.
echo [1] Local / LAN ^(default^)    [2] Launch with Cloudflare Quick Tunnel
echo [R] Remote Access Settings    [0] Back to Parallel Slots
set "access_choice="
set /p access_choice=Select access mode: 
if defined access_choice set "access_choice=!access_choice: =!"
if "!access_choice!"=="0" goto SELECT_LIMIT
if /i "!access_choice!"=="R" (
    "%PYTHON%" "%~dp0remote_access.py" menu --select-for-launch
    if "!errorlevel!"=="6" goto USE_TUNNEL
    goto SELECT_ACCESS
)
if "!access_choice!"=="2" goto USE_TUNNEL
if defined access_choice if not "!access_choice!"=="1" goto SELECT_ACCESS
set "USE_REMOTE=0"
goto START

:USE_TUNNEL
set "USE_REMOTE=1"
goto START

rem =====================================================
rem 6. Launch Web Hub & Engine (Port Guard + Zero Global Kill)
rem =====================================================
:START
cls
call :CHECK_AI_PORTS
if errorlevel 1 (
    "%PYTHON%" "%~dp0memory_optimizer.py" --restore
    goto SELECT_MODEL
)

if "!NEED_REOPT!"=="1" if not "!opt_choice!"=="4" (
    "%PYTHON%" "%~dp0memory_optimizer.py" --optimize !opt_choice! --ask-game-exception
    if "!errorlevel!"=="10" goto SELECT_OPTIMIZE
    if errorlevel 1 goto OPTIMIZE_FAILED
    set "NEED_REOPT=0"
)

set "LLAMA_BIN="
if exist "%LLAMA_DIR%\llama-server.exe" set "LLAMA_BIN=%LLAMA_DIR%\llama-server.exe"
if not defined LLAMA_BIN (
    where llama-server.exe >nul 2>nul && set "LLAMA_BIN=llama-server.exe"
)
if not defined LLAMA_BIN (
    echo [Info] llama-server.exe not found. Running automatic hardware-matched downloader...
    "%PYTHON%" "%~dp0llama_fetcher.py" ensure --dir "%LLAMA_DIR%"
    if errorlevel 1 (
        "%PYTHON%" "%~dp0memory_optimizer.py" --restore
        pause
        goto SELECT_MODEL
    )
    if exist "%LLAMA_DIR%\llama-server.exe" set "LLAMA_BIN=%LLAMA_DIR%\llama-server.exe"
)
if not defined LLAMA_BIN (
    echo [Error] llama-server.exe was still not found! Choose [F] in the main menu.
    "%PYTHON%" "%~dp0memory_optimizer.py" --restore
    pause
    goto SELECT_MODEL
)

if "!QIDONG_GPU_HANDOFF!"=="1" (
    "%PYTHON%" "%~dp0gpu_handoff.py" --check --original "!LLAMA_BIN!"
    if errorlevel 1 (
        set "QIDONG_GPU_HANDOFF=0"
        echo [G] Cannot use this engine. Press 1 for standard mode, or go back to change settings.
        if defined QIDONG_HOT_EXPERTS goto RESET_HOT_EXPERTS
        goto SHOW_CURRENT_STRATEGY
    )
)
set "LLAMA_CUSTOM_TEMPLATE=0"
for /f "usebackq delims=" %%T in (`""%PYTHON%" "%~dp0model_manager.py" --check-template-compat "!MODEL!"" 2^>nul`) do (
    if "%%T"=="USE_CUSTOM" set "LLAMA_CUSTOM_TEMPLATE=1"
)

set "CORE_READY=0"
set "PORT_ARG=8081"
"%PYTHON%" "%~dp0memory_optimizer.py" --start-core 8
if errorlevel 1 (
    call :CHECK_AI_PORTS
    if errorlevel 1 goto AFTER_START
    echo [Info] Web hub unavailable. Using port 8080 directly. See server_core.log.
    set "PORT_ARG=8080"
) else set "CORE_READY=1"

"%PYTHON%" "%~dp0model_manager.py" --print-resource-banner "!MODEL!" "!NGL!" "!CTX!" "!EXTRA_FLAGS!" "!MODE!" "!ROLE_NAME!" "!N_PREDICT!" "!TOTAL_BLOCKS!" 2>nul

echo [C] Open local ComfyUI from this console.
if "!QIDONG_GPU_HANDOFF!"=="1" echo [U] Unload the idle model. The next chat request wakes it up.
echo [Loading model weights and starting inference engine ^(!CPU_DESC!^), please wait...]
echo.

set LAUNCH_MODEL="%~dp0ai_cpu_policy.py"
if "!USE_REMOTE!"=="1" (
    if "!CORE_READY!"=="1" (
        set LAUNCH_MODEL="%~dp0remote_access.py" launch-model
    ) else (
        echo [Info] Web hub not ready; launching local model without Cloudflare Tunnel.
    )
)

if "!LLAMA_CUSTOM_TEMPLATE!"=="1" goto LAUNCH_CUSTOM
echo [Info] Non-Qwen architecture detected; switched automatically to built-in GGUF chat template.
if defined MMPROJ (
    "%PYTHON%" !LAUNCH_MODEL! "!LLAMA_BIN!" -m "!MODEL!" --mmproj "!MMPROJ!" --path "%~dp0web" --jinja --fit off -ngl !NGL! -c !CTX! -n !N_PREDICT! -fa on --cont-batching -np !PARALLEL_SLOTS! !CPU_FLAGS! --host 127.0.0.1 --port !PORT_ARG! --log-file "%~dp0llama_server.log" !EXTRA_FLAGS!
) else (
    "%PYTHON%" !LAUNCH_MODEL! "!LLAMA_BIN!" -m "!MODEL!" --path "%~dp0web" --jinja --fit off -ngl !NGL! -c !CTX! -n !N_PREDICT! -fa on --cont-batching -np !PARALLEL_SLOTS! !CPU_FLAGS! --host 127.0.0.1 --port !PORT_ARG! --log-file "%~dp0llama_server.log" !EXTRA_FLAGS!
)
goto AFTER_START

:LAUNCH_CUSTOM
if defined MMPROJ (
    "%PYTHON%" !LAUNCH_MODEL! "!LLAMA_BIN!" -m "!MODEL!" --mmproj "!MMPROJ!" --chat-template-file "%~dp0_active_template.jinja" --path "%~dp0web" --jinja --fit off -ngl !NGL! -c !CTX! -n !N_PREDICT! -fa on --cont-batching -np !PARALLEL_SLOTS! !CPU_FLAGS! --host 127.0.0.1 --port !PORT_ARG! --log-file "%~dp0llama_server.log" !EXTRA_FLAGS!
) else (
    "%PYTHON%" !LAUNCH_MODEL! "!LLAMA_BIN!" -m "!MODEL!" --chat-template-file "%~dp0_active_template.jinja" --path "%~dp0web" --jinja --fit off -ngl !NGL! -c !CTX! -n !N_PREDICT! -fa on --cont-batching -np !PARALLEL_SLOTS! !CPU_FLAGS! --host 127.0.0.1 --port !PORT_ARG! --log-file "%~dp0llama_server.log" !EXTRA_FLAGS!
)

:AFTER_START
echo.
"%PYTHON%" "%~dp0memory_optimizer.py" --restore
set "NEED_REOPT=1"
chcp 65001 >nul
echo ============================================================
echo [Info] Model session ended. Background apps and wallpaper restored.
echo ============================================================
echo  [1] Restart current configuration ^(auto re-runs cleanup ^& guardian^)
echo  [2] Return to Role Selection
echo  [3] Return to Strategy ^& VRAM Configuration
echo  [4] Return to Memory Cleanup Menu
echo  [0] Return to Model Selection
echo ============================================================
set "restart_choice="
set /p restart_choice=Select option ^(default 0^): 
if defined restart_choice set "restart_choice=!restart_choice: =!"
if "!restart_choice!"=="1" (
    set "QIDONG_RESTART=1"
    goto CALC_CURRENT_STRATEGY
)
if "!restart_choice!"=="2" goto SELECT_TEMPLATE
if "!restart_choice!"=="3" goto SELECT_STRATEGY
if "!restart_choice!"=="4" goto SELECT_OPTIMIZE
goto SELECT_MODEL

:CHECK_AI_PORTS
for %%P in (8080 8081) do (
    netstat -ano 2>nul | findstr /R /C:":%%P .*LISTENING" >nul
    if not errorlevel 1 (
        echo [Info] Port %%P is busy. Close the existing service before starting another model.
        echo You can still use C for ComfyUI.
        pause
        exit /b 1
    )
)
exit /b 0
