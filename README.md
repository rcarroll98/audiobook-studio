# Audiobook Studio

Convert an EPUB to an audiobook on your own computer with Qwen3-TTS. Import an unencrypted EPUB, choose the chapters and voices, then export a chaptered M4B or an MP3 read-along bundle. The Studio runs at `127.0.0.1` and stores jobs locally.

## Quick start on Windows

Install Python 3.10 or newer and [FFmpeg](https://ffmpeg.org/download.html). Make sure `ffmpeg -version` works in PowerShell.

From the repository folder:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\hf.exe download Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice
.\.venv\Scripts\python.exe app.py --open
```

For GPU acceleration, use the [PyTorch installation guide](https://pytorch.org/get-started/locally/) to install the PyTorch build for your hardware into the same environment. Studio uses it automatically when PyTorch reports a CUDA device. To force CPU, set `$env:AUDIOBOOK_DEVICE = 'cpu'` before launching. Use `--port 8770` if port 8765 is taken.

Open [Audiobook Studio](http://127.0.0.1:8765), choose an EPUB and click **Generate audiobook**. A completed chapter has its own player, **Read along** button and MP3 download. For a short test without an EPUB, choose **Try a cast sample**.

## Voices and read-along

- **Built-in speaker** uses Qwen3-TTS CustomVoice and supports the four editable character presets. Choose **Characters** to set names, voices and pictures. The app assigns common dialogue tags such as `Maya: …` and `Maya said, “…”` to matching names. The narrator reads passages without clear attribution.
- **Clone a reference voice** uses the [0.6B Base model](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-0.6B-Base). Use a voice you have permission to clone.
- **Describe a voice** uses the [1.7B VoiceDesign model](https://huggingface.co/Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign). Download the model for the desired mode with `hf download` or choose a local model path under **Model and audio options**.
- Add a WAV or MP3 intro under **Model and audio options**. You can use a clip exported from Stable Audio.

The reader follows the audio by passage and displays assigned characters. For English word highlighting, install faster-whisper, download its model and align finished audio:

```powershell
.\.venv\Scripts\python.exe -m pip install faster-whisper
.\.venv\Scripts\hf.exe download Systran/faster-whisper-small.en --local-dir .studio-align-model
.\.venv\Scripts\python.exe align_words.py jobs/<job-id>
```

Replace `<job-id>` with the job directory name. The reader picks up word timings from the updated chapter transcripts.

## Scheduling and Android

Set **Start time** for a later conversion. Keep Studio running and the computer awake. **Resume narration** reuses completed clips following an interruption. **New cast version** creates a separate job from a completed book.

The Windows dual-GPU adapter in `overnight.py` integrates with a separately installed GPU Job Scheduler and local NVIDIA and AMD Python environments. It was configured for the RTX 3060 and RX 9060 XT. See the paths and worker settings at the top of the script when adapting it to a different installation.

The Android companion reads chapter audio and transcripts from a read-along ZIP. Copy the ZIP to a device and choose **Import read-along ZIP**. For computer pairing, use a Tailcat link or a six-digit code on the same Wi-Fi and approve the request in Studio. Desktop pairing requires the Windows Tailcat bridge, the optional `pycryptodomex` package and the `--pair` flag.

The Android source and build script are in [android/](android/). The current Windows build script targets ARM64 and Android 9 or later. It needs a JDK, Android SDK Platform 35 and build tools, a Windows NDK, and the compiled Tailcat bridges from a compatible RetroHub checkout. Supply those paths with `--sdk`, `--ndk` and `--retro`; see `python android/build_apk.py --help`. The script builds a development-signed APK with a locally generated key.

## License and project files

The Studio source uses the [MIT License](LICENSE). The [Tailcat notice](tailcat/LICENSE.txt) documents the separate third-party license. Qwen and Whisper models and FFmpeg come from their upstream projects under their own licenses. This source distribution contains the app code and starter portraits. Books, generated audio, model weights, SDKs, signing keys and compiled Tailcat bridges are local inputs or build outputs.
