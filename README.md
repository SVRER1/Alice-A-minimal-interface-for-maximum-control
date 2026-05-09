# Alice

Alice is a local-first Windows desktop sidecar for app control, browser actions, lightweight screen awareness, and queued task execution.

This repository contains the current standalone Alice build that grew out of a hackathon prototype into a real local operator:

- manual voice capture
- typed command popup
- browser and window control
- volume and media actions
- reminders, todos, notes, and local files
- OCR-assisted UI grounding
- queue-backed task execution

Alice is designed for **Windows**, **LM Studio**, and **local execution**. It is not a cloud-first chat app and it is not an always-listening assistant.

## Current Status

This repo reflects an actively iterated build.

What is strongest right now:

- browser search and navigation
- app open / restore / maximize / minimize
- quantified volume control
- local typed and voice-triggered command execution
- background productivity actions
- queue-backed sequential task execution

What is still being stabilized:

- longer mixed command chains
- Spotify-specific playback reliability
- research workflow automation
- fully generic OCR-driven UI control

The research lane is currently **temporarily disabled by default** while mixed-command execution is being hardened.

## Features

- **Manual voice workflow**
  - click once to listen
  - click again to stop and execute
- **Typed command popup**
  - multiline input
  - `Ctrl+Enter` send
- **Browser actions**
  - search, history, downloads, refresh, back, forward, tab targeting
- **Desktop actions**
  - open apps, restore windows, minimize, maximize, screenshots, clipboard-style actions
- **Media and system**
  - volume deltas, mute/unmute, basic media routing
- **Productivity**
  - reminders, todos, text files, notes
- **OCR-assisted control**
  - on-demand screen text capture and hitbox-style targeting
- **Task orchestration**
  - queued tasks
  - retry-aware step execution
  - failed-step persistence and resume support

## Repository Layout

```text
Projectagent/
├─ kaiserin_agent/
│  ├─ actions.py
│  ├─ agent.py
│  ├─ config.py
│  ├─ context_provider.py
│  ├─ discovery.py
│  ├─ inference.py
│  ├─ productivity.py
│  ├─ research_workflow.py
│  ├─ task_orchestrator.py
│  ├─ voice.py
│  ├─ widget.py
│  └─ requirements.txt
├─ scripts/
│  └─ alice_reliability_check.py
├─ docs/
│  ├─ DEMO_COMMANDS.md
│  └─ CAPABILITIES.md
├─ kaiserin.bat
└─ requirements.txt
```

## Quick Start

### 1. Environment

Use Python 3.11 on Windows.

```powershell
pip install -r requirements.txt
```

### 2. Local dependencies

Alice expects:

- **LM Studio** local server
- **Tesseract OCR** for OCR-enabled flows
- Windows desktop environment

### 3. Launch

```powershell
.\kaiserin.bat
```

## Configuration

Most runtime settings come from environment variables in `kaiserin_agent/config.py`.

Important ones:

- `MODEL_BACKEND_PREFERENCE`
- `LMSTUDIO_BASE_URL`
- `LMSTUDIO_API_KEY`
- `LM_STUDIO_MODEL`
- `STT_BACKEND_PREFERENCE`
- `TESSERACT_CMD`
- `RESEARCH_WORKFLOWS_ENABLED`

See `.env.example` for a practical starting point.

## Demo Notes

For short visible demos, prefer:

- browser search and navigation
- app open / restore / minimize
- screenshots
- volume changes
- typed commands

See [docs/DEMO_COMMANDS.md](./docs/DEMO_COMMANDS.md).

## Notes on Local Data

The following are generated at runtime and should not be committed:

- `kaiserin_agent/data/`
- `kaiserin_agent/logs/`
- `venv/`
- screenshots, OCR debug captures, and runtime ledgers

Alice notes can write into Hanabi’s note lane when configured locally, but that external Hanabi workspace is not part of this repository.

## License

This repo currently uses the MIT License. Change it if you want something stricter before publishing.
