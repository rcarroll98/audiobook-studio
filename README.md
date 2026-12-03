# Audiobook Studio

Convert an EPUB or PDF to an audiobook on your own computer with Qwen3-TTS. Choose the chapters and voices, then export a chaptered M4B or an MP3 read-along bundle. The Studio runs at `127.0.0.1` and stores jobs locally. PDF import uses selectable text and splits it into page tracks. Run OCR on scanned PDFs before importing them.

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

Replace `<job-id>` with the job directory name. Once the English alignment model is installed, the desktop Studio also aligns new English renders automatically. The command updates the existing chapter transcripts and read-along ZIP.

## Scheduling and Android

Set **Start time** for a later conversion. Keep Studio running and the computer awake. **Resume narration** reuses completed clips following an interruption. **New cast version** creates a separate job from a completed book.

The Windows dual-GPU adapter in `overnight.py` integrates with a separately installed GPU Job Scheduler and local NVIDIA and AMD Python environments. It was configured for the RTX 3060 and RX 9060 XT. See the paths and worker settings at the top of the script when adapting it to a different installation.

Download the [Android APK from GitHub Releases](https://github.com/rcarroll98/audiobook-studio/releases). It runs on ARM64 devices with Android 9 or later. Open the APK on your device and follow Android's prompts to install it.

The Android companion plays downloaded chapters offline, highlights matched words and displays the active character's name and portrait when the book contains those details. It remembers the playback position. Copy a read-along ZIP to Android and choose **Import read-along ZIP**.

For computer pairing, use a Tailcat link or a six-digit code on the same Wi-Fi and approve the request in Studio. Desktop pairing requires the Windows Tailcat bridge, the optional `pycryptodomex` package and the `--pair` flag. Once paired, choose **Send EPUB or PDF to PC** on Android and open the draft under **Sent from Android** in the desktop Studio. The PC handles narration, cast settings, scheduling and exports.

Use **Browse PC library** on Android to download the finished book. **Sync read-along from PC** refreshes timing and cast data while retaining the downloaded audio and playback position. Update both the Android app and desktop Studio for sending files and syncing. For an audiobook downloaded with an older Android build, download it again to enable metadata syncing. Older ZIPs without word data still use passage highlighting.

The Android source and build script are in [android/](android/). It needs a JDK, Android SDK Platform 35 and build tools, a Windows NDK, and the compiled Tailcat bridges from a compatible RetroHub checkout. Supply those paths with `--sdk`, `--ndk` and `--retro`. See `python android/build_apk.py --help` for development and release signing options. The GitHub APK uses a separate release signing key. Android requires matching signing keys for in-place upgrades, so an older development-signed build needs to be replaced before installing the GitHub APK. Export or keep copies of your read-along ZIPs before removing an earlier build.

## License and project files

The Studio source uses the [MIT License](LICENSE). The [Tailcat notice](tailcat/LICENSE.txt) documents the separate third-party license. Qwen and Whisper models and FFmpeg come from their upstream projects under their own licenses. This source distribution contains the app code and starter portraits. Books, generated audio, model weights, SDKs, signing keys and compiled Tailcat bridges are local inputs or build outputs.
