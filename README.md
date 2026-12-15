# Meeting Assistant

An internal tool that turns a meeting recording into **minutes** and a **performance report**:

- **Transcript** in Persian or English, fully on-premise (faster-whisper), with optional speaker separation (pyannote)
- **Minutes** written by your own LLM (any OpenAI-compatible API): summary, decisions, action items (owner and deadline), open questions, topics, agenda coverage
- **Performance**: a 0–100 meeting score with an explanation for each part (outcomes, accountability, focus, participation, clarity), talk-time per person, off-agenda time, meeting cost, and concrete tips for the next meeting
- **Web UI**: upload a file (audio or video, including phone calls) or record in the browser; click a timestamp to jump to that point in the audio; rename speakers; fix owners and deadlines inline; export to Markdown or print to PDF

No audio leaves your machine or server. Only the transcript text is sent to the LLM endpoint you configure.

## Quick start (laptop)

Requirements: Python 3.10+ and ffmpeg (`brew install ffmpeg` on macOS, `sudo apt install ffmpeg` on Ubuntu, `winget install ffmpeg` on Windows).

```bash
cp .env.example .env      # then edit LLM_BASE_URL, LLM_API_KEY, LLM_MODEL
./run.sh                  # creates .venv, installs, starts on http://localhost:8080
```

On Windows (PowerShell): `Copy-Item .env.example .env`, edit `.env`, then `powershell -ExecutionPolicy Bypass -File .\run.ps1`.

The first transcription downloads the Whisper model from Hugging Face (large-v3 is about 3 GB), so the laptop needs internet access once. After that it works offline. The model is cached in `~/.cache/huggingface`.

### Which Whisper model?

| Model | Persian quality | CPU speed (rough) | Use |
|---|---|---|---|
| `small` | fair | ~0.3× real-time | plumbing tests only |
| `medium` | good | ~1× real-time | laptop testing |
| `large-v3` | best | 2–4× real-time on CPU, ~0.1× on a GPU | server with GPU |

"1× real-time" means a 60-minute recording takes about 60 minutes. Measure it yourself on your own recording:

```bash
.venv/bin/python scripts/compare_models.py my-class.m4a --models small medium large-v3 --minutes 10
```

Add `--reference corrected.txt` (a hand-corrected transcript of the same 10 minutes) to get a word error rate.

### GPU on Windows (NVIDIA)

If the laptop has an NVIDIA card, the app uses it automatically. That's about 10× faster than CPU and makes `large-v3` practical. Whisper needs the CUDA math libraries, which you can install into the project:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-gpu-windows.txt
```

Without them, the log shows `cublas64_12.dll is not found` and the app falls back to CPU (much slower). To force CPU, set `WHISPER_DEVICE=cpu`.

## Recurring meetings and action items

Give meetings the same **series** name (e.g. "Weekly product sync") and the app connects them:

- Every action item is tracked on the **Action items** page (filter by status, series and owner; change status by hand).
- When the next meeting in the series is processed, the LLM checks each open action item from earlier meetings
  against what was said, and marks it **done**, **in progress**, **dropped** or **not discussed**.
- The minutes show a *Follow-up from previous meetings* table, and the score gets a **Follow-through** component.
  Items not discussed for 3+ meetings are flagged.
- Regenerating minutes never double-counts. Deleting a meeting reopens what it had closed.

## Mattermost

Set `MATTERMOST_WEBHOOK_URL` (see `.env.example`) and finished meetings are posted automatically: summary, decisions,
action items, follow-ups, score and a link back to the app. Each series can post to its own channel; set it when uploading.
There is also a **Post to Mattermost** button on every meeting.

## Transcription engines

| `TRANSCRIBE_ENGINE` | What happens | Persian quality | Privacy |
|---|---|---|---|
| `whisper` | faster-whisper on your machine, then the LLM corrects misheard words and guesses speakers | fair | only text goes to the LLM |
| `llm_audio` | a multimodal LLM (`AUDIO_MODEL`, e.g. `google/gemini-3.8-flash`) listens to the audio in about 3-minute chunks cut at pauses, and returns text, speakers and approximate timestamps | much better | audio goes to the LLM gateway |

`scripts/test_audio_llm.py` tests whether a gateway model accepts audio.

## Configuration (`.env`)

See `.env.example` for every option. The important ones:

| Variable | Meaning |
|---|---|
| `LLM_BASE_URL` | e.g. `http://llm.internal:8000/v1` (vLLM), `http://localhost:11434/v1` (Ollama) |
| `LLM_API_KEY`, `LLM_MODEL` | your key and model name |
| `LLM_MAX_CHARS_PER_CHUNK` | long meetings are split; lower this for models with small context |
| `LLM_CA_BUNDLE` / `LLM_VERIFY_SSL` | for internal HTTPS with your own certificate authority |
| `WHISPER_MODEL` | `medium` on a laptop, `large-v3` on a GPU server |
| `WHISPER_INITIAL_PROMPT` | names and jargon you use (product names, people) to improve spelling |
| `DIARIZATION_ENABLED` | `true` to separate speakers (see below) |
| `APP_PASSWORD` | protects the whole app with a login once it's on a shared server |

## Speaker separation (optional, recommended)

The talk-time and participation metrics need this.

```bash
.venv/bin/pip install -r requirements-diarization.txt
```

1. Create a Hugging Face account, then accept the terms of `pyannote/speaker-diarization-3.1` and `pyannote/segmentation-3.0`.
2. Create a read token.
3. Set `DIARIZATION_ENABLED=true` and `HF_TOKEN=...` in `.env`.

The model is downloaded once and runs locally after that. Tip: entering the number of speakers on the upload form improves accuracy.

## Moving to the server (behind the VPN)

```bash
docker compose up -d --build
```

- Data (database and recordings) lives in `./data`, and the model cache in `./models`.
- **GPU:** uncomment the `deploy:` block in `docker-compose.yml`, and base the image on `nvidia/cuda:12.x-cudnn-runtime` (cuBLAS and cuDNN are required by faster-whisper on GPU).
- **No internet on the server:** copy the `models/` folder from a machine that downloaded the models, or set `WHISPER_MODEL` to a local folder path.
- **Recording in the browser needs HTTPS.** Browsers only allow the microphone on `https://` or `localhost`. Put the app behind your existing reverse proxy (nginx or Caddy) with an internal certificate. Uploading files works over plain HTTP.
- Set `APP_PASSWORD`.

## How it works

```
upload / record ──► ffmpeg (16 kHz mono) ──► faster-whisper ──► [pyannote speakers]
                                                     │
                     LLM (your API) ◄── transcript ──┘
                          │
                minutes JSON ──► analytics.py (deterministic score + tips) ──► UI / export
```

- `app/pipeline/` holds each processing step.
- `app/worker.py` is one background thread processing one meeting at a time. Meetings that were in progress resume after a restart.
- `app/main.py` holds the API.
- `app/static/` holds the UI: plain HTML/JS with no build step.
- Storage is SQLite (`data/meetings.db`).

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

The tests stub Whisper and mock the LLM server, so they run in about a second without models.

## Roadmap

- [ ] Follow-up across meetings: carry open action items into the next meeting and track whether they were done
- [ ] Dashboard: score, cost and duration trends per team or recurring meeting
- [ ] Persian UI (RTL)
- [ ] Integrations: post minutes to Mattermost, Microsoft Teams and Google Meet recordings
- [ ] Login with your organization's accounts (LDAP or SSO) and per-team access
