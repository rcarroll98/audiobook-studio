import argparse
import bisect
import json
import os
import re
import subprocess
import sys
import time
from difflib import SequenceMatcher
from pathlib import Path

from app import ROOT, save, windows_file_busy
from narration import refresh_read_along_archive


WORDS = re.compile(r"[^\W_]+(?:[’'][^\W_]+)*")
BLOCK_MS = 90000
SAMPLE_RATE = 16000


def normalized(text):
    return text.casefold().replace("'", '').replace('’', '')


def match_words(cue, recognized):
    transcript = cue['text']
    expected = list(WORDS.finditer(transcript))
    heard = []
    for text, start, end in recognized:
        for match in WORDS.finditer(text):
            heard.append((normalized(match[0]), start, end))
    blocks = SequenceMatcher(None, [normalized(match[0]) for match in expected],
                             [word[0] for word in heard], autojunk=False).get_matching_blocks()
    words = []
    for left, right, count in blocks:
        for offset in range(count):
            match = expected[left + offset]
            _, start, end = heard[right + offset]
            start = max(cue['start_ms'], start, words[-1][3] if words else 0)
            end = min(cue['end_ms'], end)
            if end > start:
                # JavaScript slices strings in UTF-16 code units.
                begin, finish = (len(transcript[:index].encode('utf-16-le')) // 2 for index in match.span())
                words.append([begin, finish, start, end])
    return words


def align_track(audio, model, ffmpeg):
    import numpy as np

    path = audio.with_suffix('.json')
    cues = json.loads(path.read_text(encoding='utf-8'))
    index = 0
    while index < len(cues):
        if 'words' in cues[index]:
            index += 1
            continue
        start = max(0, cues[index]['start_ms'] - 200)
        stop = index + 1
        while stop < len(cues) and cues[stop]['end_ms'] - start <= BLOCK_MS and 'words' not in cues[stop]:
            stop += 1
        end = cues[stop - 1]['end_ms'] + 200
        data = subprocess.run([ffmpeg, '-nostdin', '-loglevel', 'error', '-ss', str(start / 1000), '-i', str(audio),
                               '-t', str((end - start) / 1000), '-ac', '1', '-ar', str(SAMPLE_RATE), '-f', 's16le', '-'],
                              capture_output=True, check=True).stdout
        samples = np.frombuffer(data, dtype='<i2').astype(np.float32) / 32768
        segments, _ = model.transcribe(samples, language='en', beam_size=1, word_timestamps=True,
                                       condition_on_previous_text=False, vad_filter=False)
        spoken = [(word.word, start + round(word.start * 1000), start + round(word.end * 1000))
                  for segment in segments for word in segment.words or []]
        spoken.sort(key=lambda word: (word[1] + word[2]) / 2)
        middle = [(word[1] + word[2]) / 2 for word in spoken]
        for cue in cues[index:stop]:
            left = bisect.bisect_left(middle, cue['start_ms'])
            right = bisect.bisect_left(middle, cue['end_ms'])
            cue['words'] = match_words(cue, spoken[left:right])
        save(path, cues)
        index = stop
        print(f'{audio.stem}: {index}/{len(cues)} passages processed', flush=True)


def align_directory(directory, track=None):
    config = directory / 'configuration.json'
    ffmpeg = json.loads(config.read_text(encoding='utf-8'))['ffmpeg'] if config.exists() else 'ffmpeg'
    sys.path.insert(0, str(ROOT / '.studio-align-deps'))
    from faster_whisper import WhisperModel

    model = WhisperModel(str(ROOT / '.studio-align-model'), device='cpu', compute_type='int8',
                         cpu_threads=min(os.cpu_count() or 4, 8), local_files_only=True)
    tracks = sorted(path for path in directory.glob('*.mp3') if path.with_suffix('.json').exists()
                    and (not track or path.name == track))
    tracks.sort(key=lambda path: not path.name.startswith('opening-preview'))
    if not tracks:
        raise ValueError('No finished audio with matching transcripts was found.')
    for audio in tracks:
        for attempt in range(3):
            try:
                align_track(audio, model, ffmpeg)
                break
            except OSError as error:
                if attempt == 2 or not windows_file_busy(error):
                    raise
                time.sleep(1)
    for attempt in range(3):
        try:
            refresh_read_along_archive(directory)
            break
        except OSError as error:
            if attempt == 2 or not windows_file_busy(error):
                raise
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description='Add recognized word timings to existing English audiobook audio.')
    parser.add_argument('directory', type=Path)
    parser.add_argument('--track', help='Process only this MP3 filename.')
    args = parser.parse_args()
    align_directory(args.directory, args.track)


if __name__ == '__main__':
    main()
