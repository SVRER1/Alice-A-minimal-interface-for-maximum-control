@echo off
REM Alice Agent Launcher
REM Run the voice-triggered AI assistant

echo ================================================
echo Alice Agent - Friction-Reducing AI Assistant
echo ================================================

REM Set project directory
set PROJECT_DIR=%~dp0
cd /d "%PROJECT_DIR%"

REM Skip venv - use global Python with installed packages
set PYTHON_EXE=C:\Users\madma\AppData\Local\Programs\Python\Python311\python.exe
echo Using Python at:
echo   %PYTHON_EXE%
if not exist "%PYTHON_EXE%" (
    echo ERROR: Python was not found at:
    echo   %PYTHON_EXE%
    echo Update PYTHON_EXE in this launcher.
    echo.
    pause
    exit /b 1
)

REM Set environment variables
set OLLAMA_HOST=http://localhost:11434
set OLLAMA_MODEL=gemma4:e2b
set LM_STUDIO_HOST=http://127.0.0.1:1234
set LM_STUDIO_MODEL=gemma4:e2b
set LM_STUDIO_MODEL_KEY=google/gemma-4-e2b
set MODEL_BACKEND_PREFERENCE=lmstudio
set HOTWORD_START=alice
set HOTWORD_ALIASES=alice
set TRIGGER_PREFERENCE=auto
set LMS_BIN=C:\Users\madma\.lmstudio\bin\lms.exe

REM Check LM Studio CLI
echo.
if not exist "%LMS_BIN%" (
    echo ERROR: LM Studio CLI was not found at:
    echo   %LMS_BIN%
    echo Install LM Studio and enable the CLI first.
    echo.
    pause
    exit /b 1
)

REM Start LM Studio local server if needed
echo Checking LM Studio connection...
"%PYTHON_EXE%" -c "import requests; r = requests.get('http://127.0.0.1:1234/v1/models', timeout=2); print('LM Studio is running' if r.status_code == 200 else 'LM Studio may not be running')" 2>nul
if errorlevel 1 (
    echo Starting LM Studio server...
    start "" /min "%LMS_BIN%" server start
    set SERVER_READY=
    for /l %%i in (1,1,20) do (
        "%PYTHON_EXE%" -c "import requests; r = requests.get('http://127.0.0.1:1234/v1/models', timeout=2); print('ok' if r.status_code == 200 else 'wait')" >nul 2>nul
        if not errorlevel 1 (
            set SERVER_READY=1
            goto :server_ready
        )
        timeout /t 1 /nobreak >nul
    )
)
if not errorlevel 1 (
    set SERVER_READY=1
)

:server_ready
if not defined SERVER_READY (
    echo Warning: LM Studio server did not respond on %LM_STUDIO_HOST%.
    echo Alice may still fail to start until the server is available.
    echo.
) else (
    echo LM Studio server is ready.
    echo Loading %LM_STUDIO_MODEL_KEY% as %LM_STUDIO_MODEL% ...
    "%LMS_BIN%" load %LM_STUDIO_MODEL_KEY% --identifier "%LM_STUDIO_MODEL%" --gpu max --ttl 3600 > "%TEMP%\\alice_lms_load.log" 2>&1
    if errorlevel 1 (
        findstr /C:"already exists" "%TEMP%\\alice_lms_load.log" >nul
        if not errorlevel 1 (
            echo Model already loaded.
            echo.
        ) else (
            type "%TEMP%\\alice_lms_load.log"
            echo Warning: LM Studio could not load %LM_STUDIO_MODEL_KEY%.
            echo Make sure that model exists locally in LM Studio.
            echo.
        )
    ) else (
        type "%TEMP%\\alice_lms_load.log"
        echo Model loaded.
        echo.
    )
)

REM Run the agent
echo.
echo Starting Alice Agent...
echo.
echo Instructions:
echo   - Click the Alice chip once to start listening
echo   - Click it again to transcribe and process in the background
echo   - Double-click the Alice chip to open the sidecar panel
echo   - The sidecar stays translucent and always available while you work
echo.

"%PYTHON_EXE%" -m kaiserin_agent.widget

echo.
echo Alice Agent stopped.
pause
