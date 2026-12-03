import gc
import json
import os
import shutil
import subprocess
import uuid
import wave
import zipfile
from functools import lru_cache
from pathlib import Path

from epub_book import split_text
from cast import dialogue_segments


MODELS = {
    'custom': 'Qwen/Qwen3-TTS-12Hz-0.6B-CustomVoice',
    'clone': 'Qwen/Qwen3-TTS-12Hz-0.6B-Base',
    'design': 'Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign',
}
SPEAKERS = ('Ryan', 'Aiden', 'Vivian', 'Serena', 'Uncle_Fu', 'Dylan', 'Eric', 'Ono_Anna', 'Sohee')
LANGUAGES = dict(zip(('en', 'zh', 'ja', 'ko', 'fr', 'de', 'es', 'it', 'pt', 'ru'),
                     ('English', 'Chinese', 'Japanese', 'Korean', 'French', 'German', 'Spanish', 'Italian', 'Portuguese', 'Russian')))
RATE = 24000
CHANNELS = 2


def ffmpeg(*args):
    executable = shutil.which('ffmpeg')
    if not executable:
        raise RuntimeError('Install FFmpeg and make sure it is available on PATH.')
    result = subprocess.run([executable, '-nostdin', '-hide_banner', '-loglevel', 'error', '-y', *map(str, args)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode:
        raise RuntimeError('FFmpeg could not process the audio. ' + result.stderr.strip()[-700:])


def normalize(source, target):
    ffmpeg('-protocol_whitelist', 'file', '-f', source.suffix.lstrip('.'), '-i', source, '-map', '0:a:0', '-ar', RATE, '-ac', CHANNELS,
           '-c:a', 'pcm_s16le', '-rf64', 'never', target)


def resolve_model(location):
    from huggingface_hub import snapshot_download

    path = Path(location).expanduser()
    if not path.is_dir():
        try:
            path = Path(snapshot_download(location, local_files_only=True))
        except (OSError, ValueError) as exc:
            raise RuntimeError('The model is missing from the local cache. Enter the path to your Qwen model folder.') from exc
    return str(path)


def write_clip(samples, rate, target):
    import soundfile

    raw = target.with_suffix('.raw.wav')
    temp = target.with_suffix('.tmp.wav')
    soundfile.write(raw, samples, rate)
    normalize(raw, temp)
    temp.replace(target)
    raw.unlink()


@lru_cache(maxsize=1)
def load_model(location):
    try:
        import torch
        from qwen_tts import Qwen3TTSModel
    except ImportError as exc:
        raise RuntimeError('Run the app using the Python environment where Qwen3-TTS is installed.') from exc

    device = os.environ.get('AUDIOBOOK_DEVICE') or ('cuda:0' if torch.cuda.is_available() else 'cpu')
    dtype = torch.float32
    if device.startswith('cuda'):
        torch.cuda.empty_cache()
        dtype = torch.bfloat16 if not torch.version.hip and torch.cuda.is_bf16_supported() else torch.float16
    gc.collect()
    attention = 'eager' if torch.version.hip else 'sdpa'
    return Qwen3TTSModel.from_pretrained(resolve_model(location), device_map=device, dtype=dtype,
                                        attn_implementation=attention, local_files_only=True)


class QwenNarrator:
    def __init__(self, settings, directory):
        self.settings = settings
        location = settings['model']
        if location != load_model_location[0]:
            load_model.cache_clear()
            load_model_location[0] = location
        self.model = load_model(location)
        self.prompt = None
        if settings['mode'] == 'clone':
            import soundfile

            reference = directory / 'reference.wav'
            reference_audio, sample_rate = soundfile.read(reference, dtype='float32')
            mono = reference_audio.mean(axis=1) if reference_audio.ndim > 1 else reference_audio
            self.prompt = self.model.create_voice_clone_prompt(
                ref_audio=(mono, sample_rate), ref_text=settings['transcript'] or None,
                x_vector_only_mode=not settings['transcript'])

    def write(self, text, target, speaker=None):
        self.write_batch([(text, target)], speaker=speaker)

    def write_batch(self, items, speaker=None):
        mode = self.settings['mode']
        texts = [text for text, _ in items]
        inputs = {'text': texts[0] if len(texts) == 1 else texts, 'language': self.settings['language'], 'do_sample': False}
        if self.settings.get('bounded_generation'):
            inputs['max_new_tokens'] = 220 + 4 * max(map(len, texts))
        if self.settings.get('rocm'):
            inputs['subtalker_dosample'] = False
        if mode == 'clone':
            audio, rate = self.model.generate_voice_clone(**inputs, voice_clone_prompt=self.prompt)
        elif mode == 'design':
            audio, rate = self.model.generate_voice_design(**inputs, instruct=self.settings['style'])
        else:
            audio, rate = self.model.generate_custom_voice(**inputs, speaker=speaker or self.settings['speaker'],
                                                           instruct=self.settings['style'] or None)
        if len(audio) != len(items) or any(not len(samples) for samples in audio):
            raise RuntimeError('Qwen returned incomplete narration clips.')
        for (_, target), samples in zip(items, audio):
            write_clip(samples, rate, target)


load_model_location = [None]


def write_chapter(sources, target):
    temporary = target.with_suffix('.tmp.wav')
    cues = []
    position = 0
    with wave.open(str(temporary), 'wb') as output:
        output.setparams((CHANNELS, 2, RATE, 0, 'NONE', 'not compressed'))
        for path, pause, text, *speaker in sources:
            with wave.open(str(path), 'rb') as audio:
                duration = audio.getnframes()
                while frames := audio.readframes(32768):
                    output.writeframesraw(frames)
            if text:
                cues.append({'start_ms': round(position * 1000 / RATE),
                             'end_ms': round((position + duration) * 1000 / RATE), 'text': text})
                if speaker:
                    cues[-1]['character'] = speaker[0]
            position += duration
            if pause:
                silence = RATE * pause // 1000
                output.writeframesraw(b'\0' * (silence * CHANNELS * 2))
                position += silence
    temporary.replace(target)
    return cues


def ffmeta(text):
    text = ' '.join(text.split())
    return ''.join(('\\' if char in '\\=;#' else '') + char for char in text)


def read_along_manifest(directory):
    with zipfile.ZipFile(directory / 'chapters.zip') as archive:
        manifest = json.loads(archive.read('manifest.json'))
    for chapter in manifest['chapters']:
        cues = (directory / chapter['audio']).with_suffix('.json')
        if cues.is_file():
            chapter['cues'] = json.loads(cues.read_text(encoding='utf-8'))
    return manifest


def refresh_read_along_archive(directory):
    archive = directory / 'chapters.zip'
    if not archive.is_file():
        return
    manifest = read_along_manifest(directory)
    temporary = directory / f'chapters-{uuid.uuid4().hex}.tmp.zip'
    try:
        with zipfile.ZipFile(temporary, 'w') as bundle:
            for chapter in manifest['chapters']:
                bundle.write(directory / chapter['audio'], chapter['audio'])
            bundle.writestr('manifest.json', json.dumps(manifest, ensure_ascii=False), compress_type=zipfile.ZIP_DEFLATED)
        temporary.replace(archive)
    finally:
        temporary.unlink(missing_ok=True)


def export_book(book, chapters, directory, cast=()):
    position = 0
    metadata = [';FFMETADATA1', 'title=' + ffmeta(book['title']), 'artist=' + ffmeta(book['author'])]
    feed = []
    read_along = {'version': 1, 'title': book['title'], 'author': book['author'], 'chapters': []}
    if cast:
        read_along['cast'] = cast
    with zipfile.ZipFile(directory / 'chapters.tmp.zip', 'w') as archive:
        for chapter, wav, mp3 in chapters:
            feed.append(f"file '{wav.name}'")
            with wave.open(str(wav), 'rb') as audio:
                duration = audio.getnframes()
            metadata.extend(('[CHAPTER]', f'TIMEBASE=1/{RATE}', f'START={position}',
                             f'END={position + duration}', 'title=' + ffmeta(chapter['title'])))
            position += duration
            archive.write(mp3, mp3.name)
            read_along['chapters'].append({'title': chapter['title'], 'audio': mp3.name,
                                          'cues': json.loads(mp3.with_suffix('.json').read_text(encoding='utf-8'))})
        archive.writestr('manifest.json', json.dumps(read_along, ensure_ascii=False), compress_type=zipfile.ZIP_DEFLATED)
    (directory / 'audio-list.txt').write_text('\n'.join(feed) + '\n', encoding='utf-8')
    (directory / 'chapters.ffmeta').write_text('\n'.join(metadata) + '\n', encoding='utf-8')
    ffmpeg('-f', 'concat', '-safe', '1', '-i', directory / 'audio-list.txt', '-f', 'ffmetadata', '-i',
           directory / 'chapters.ffmeta', '-map', '0:a:0', '-map_metadata', '1', '-map_chapters', '1',
           '-c:a', 'aac', '-b:a', '96k', '-movflags', '+faststart', directory / 'audiobook.tmp.m4b')
    (directory / 'audiobook.tmp.m4b').replace(directory / 'audiobook.m4b')
    (directory / 'chapters.tmp.zip').replace(directory / 'chapters.zip')


def assemble_chapter(book, chapter, sections, wav, mp3, track, total_tracks):
    cues = write_chapter(sections, wav)
    temp = mp3.with_suffix('.tmp.mp3')
    ffmpeg('-i', wav, '-c:a', 'libmp3lame', '-b:a', '96k', '-metadata', f"title={chapter['title']}",
           '-metadata', f"album={book['title']}", '-metadata', f"artist={book['author']}",
           '-metadata', f'track={track}/{total_tracks}', temp)
    cue_path = mp3.with_suffix('.json')
    cue_temp = cue_path.with_suffix('.tmp.json')
    cue_temp.write_text(json.dumps(cues, ensure_ascii=False), encoding='utf-8')
    cue_temp.replace(cue_path)
    temp.replace(mp3)
    for clip, *_ in sections:
        if clip.name.startswith(mp3.stem + '-'):
            clip.unlink(missing_ok=True)


def render_book(book, directory, settings, report, narrator_class=QwenNarrator):
    cast = settings.get('cast', [])

    def clips(text):
        for fragment, character in dialogue_segments(text, cast):
            for spoken, pause in split_text(fragment.strip(), settings['chunk_size']):
                yield spoken, max(pause, 120) if cast else pause, character

    work = [(chapter, list(clips(chapter['text']))) for chapter in book['chapters']
            if chapter['id'] in settings['chapters']]
    total = sum(len(chunks) for _, chunks in work)
    completed = 0
    finished = []
    output = []
    narrator = None
    report('Preparing audio', completed, total, finished)
    for stem in ('reference', 'intro'):
        source = next(directory.glob(f'{stem}.upload.*'), None)
        if source and not (directory / f'{stem}.wav').exists():
            temp = directory / f'{stem}.tmp.wav'
            normalize(source, temp)
            temp.replace(directory / f'{stem}.wav')
    for index, (chapter, chunks) in enumerate(work):
        base = f"chapter-{chapter['id']:03d}"
        wav = directory / f'{base}.wav'
        mp3 = directory / f'{base}.mp3'
        if not mp3.exists():
            sections = []
            if index == 0 and (directory / 'intro.wav').exists():
                sections.append((directory / 'intro.wav', 500, None))
            for number, (text, pause, character) in enumerate(chunks, 1):
                clip = directory / f'{base}-{number:05d}.wav'
                if not clip.exists():
                    if narrator is None:
                        report('Loading local Qwen model', completed, total, finished)
                        narrator = narrator_class(settings, directory)
                    report(f"Narrating {chapter['title']}", completed, total, finished)
                    if character:
                        narrator.write(text, clip, speaker=character['speaker'])
                    else:
                        narrator.write(text, clip)
                section = (clip, pause, text)
                sections.append((*section, character['id']) if character else section)
                completed += 1
            assemble_chapter(book, chapter, sections, wav, mp3, index + 1, len(work))
        else:
            completed += len(chunks)
        output.append((chapter, wav, mp3))
        finished.append(chapter['id'])
        report(f"Finished {chapter['title']}", completed, total, finished)
    report('Packaging audiobook', completed, total, finished)
    export_book(book, output, directory, cast)
