import argparse
import ctypes
import json
import msvcrt
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from contextlib import contextmanager
from pathlib import Path

from app import JOBS, ROOT, read, save, windows_file_busy
from epub_book import load_epub, split_text
from narration import MODELS, QwenNarrator, assemble_chapter, ffmpeg, render_book, resolve_model, write_chapter, write_clip


RUNTIMES = Path.home() / 'miniconda3' / 'envs'
SCHEDULER = Path.home() / 'gpu-job-scheduler' / 'gpu-job-scheduler'
WORKERS = {'nvidia': ('audiobook-3060', 'RTX 3060', 'qwen3tts'),
           'amd': ('audiobook-9060xt', 'RX 9060 XT', 'tts-rocm-test')}


def ledger(directory):
    return sqlite3.connect(directory / 'clips.sqlite', timeout=30)


@contextmanager
def lock(directory, name):
    with (directory / f'{name}.lock').open('a+b') as handle:
        if handle.tell() == 0:
            handle.write(b'0')
            handle.flush()
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def prepare(source, start_at, smoke):
    if smoke:
        book = {'title': 'Dual-GPU smoke test', 'author': '', 'language': 'en', 'chapters': [
            {'id': 1, 'title': 'First chapter', 'text': 'The garden was quiet in the morning.'},
            {'id': 2, 'title': 'Second chapter', 'text': 'The river carried us home before dark.'}]}
    else:
        with Path(source).open('rb') as stream:
            book = load_epub(stream, Path(source).name)
    first = next((item['id'] for item in book['chapters'] if re.match(r'^1[.\s]', item['title'])), 1)
    settings = {'mode': 'custom', 'model': MODELS['custom'], 'speaker': 'Ryan', 'language': 'English', 'style': '',
                'chunk_size': 240, 'bounded_generation': True,
                'chapters': [item['id'] for item in book['chapters'] if item['id'] >= first]}
    directory = JOBS / uuid.uuid4().hex
    directory.mkdir(parents=True)
    save(directory / 'book.json', book)
    save(directory / 'settings.json', settings)
    save(directory / 'configuration.json', {
        'node': shutil.which('node'), 'ffmpeg': shutil.which('ffmpeg'), 'start_at': start_at,
        'source': str(Path(source).resolve()) if source else '', 'smoke': smoke,
    })
    with ledger(directory) as database:
        database.execute('PRAGMA journal_mode=WAL')
        database.execute('''CREATE TABLE clips (id INTEGER PRIMARY KEY, chapter INTEGER, filename TEXT UNIQUE,
                            text TEXT, pause INTEGER, lane TEXT, claim TEXT, done_by TEXT)''')
        rows = []
        for chapter in book['chapters']:
            if chapter['id'] not in settings['chapters']:
                continue
            for number, (text, pause) in enumerate(split_text(chapter['text'], settings['chunk_size']), 1):
                lane = ('nvidia' if chapter['id'] == 1 else 'amd') if smoke else None
                rows.append((chapter['id'], f"chapter-{chapter['id']:03d}-{number:05d}.wav", text, pause, lane))
        database.executemany('INSERT INTO clips(chapter,filename,text,pause,lane) VALUES(?,?,?,?,?)', rows)
    save(directory / 'status.json', {'state': 'external-scheduled', 'message': 'Waiting for the GPU scheduler',
                                     'completed': 0, 'total': len(rows), 'finished': [], 'selected': settings['chapters'],
                                     'start_at': start_at})
    print(json.dumps({'id': directory.name, 'clips': len(rows), 'chapters': settings['chapters'], 'first': first}))
    return directory


def counts(directory):
    with ledger(directory) as database:
        return dict(database.execute('SELECT done_by, count(*) FROM clips GROUP BY done_by').fetchall())


def claim(database, vendor, amount):
    database.execute('BEGIN IMMEDIATE')
    try:
        rows = database.execute('''SELECT id,filename,text FROM clips WHERE done_by IS NULL AND claim IS NULL
            AND (lane IS NULL OR lane=?) ORDER BY id LIMIT ?''', (vendor, amount)).fetchall()
        database.executemany('UPDATE clips SET claim=? WHERE id=?', [(vendor, row[0]) for row in rows])
        database.commit()
        return rows
    except Exception:
        database.rollback()
        raise


class GraphNarrator:
    def __init__(self, settings, vendor):
        import torch
        from faster_qwen3_tts import FasterQwen3TTS

        self.settings = settings
        self.model = FasterQwen3TTS.from_pretrained(resolve_model(settings['model']), device='cuda',
                                                     dtype=torch.bfloat16, local_files_only=True)
        if vendor == 'amd':
            tokenizer = self.model.model.model.speech_tokenizer
            tokenizer.model.to(device='cpu', dtype=torch.float32)
            tokenizer.device = torch.device('cpu')
            torch.set_num_threads(6)

    def write_batch(self, items):
        for text, target in items:
            audio, rate = self.model.generate_custom_voice(text=text, speaker=self.settings['speaker'],
                                                            language=self.settings['language'], do_sample=False,
                                                            max_new_tokens=220 + 4 * len(text))
            if len(audio) != 1 or len(audio[0]) < 2:
                raise RuntimeError('Qwen returned an empty narration clip.')
            write_clip(audio[0], rate, target)


def render_clips(directory, vendor):
    import torch

    if not torch.cuda.is_available() or bool(torch.version.hip) != (vendor == 'amd'):
        raise RuntimeError(f'The requested {vendor} GPU is unavailable in this Python runtime.')
    hardware = torch.cuda.get_device_name(0)
    print(f'{vendor} worker using {hardware}', flush=True)
    config = read(directory / 'configuration.json')
    smoke = config['smoke']
    graph = vendor in config.get('graph_workers', [])
    with lock(directory, vendor), ledger(directory) as database:
        database.execute('UPDATE clips SET claim=NULL WHERE claim=? AND done_by IS NULL', (vendor,))
        database.commit()
        narrator = None
        batch = 1 if graph or vendor == 'amd' else 3
        produced = 0
        while True:
            rows = claim(database, vendor, batch)
            if not rows:
                if not smoke and database.execute('SELECT 1 FROM clips WHERE done_by IS NULL LIMIT 1').fetchone():
                    time.sleep(2)
                    continue
                break
            items = [(text, directory / filename) for _, filename, text in rows if not (directory / filename).is_file()]
            if items:
                def stall():
                    print(f'{vendor} timed out producing a narration batch', file=sys.stderr, flush=True)
                    os._exit(124)

                watchdog = threading.Timer(900, stall)
                watchdog.daemon = True
                watchdog.start()
                try:
                    if narrator is None:
                        settings = {**read(directory / 'settings.json'), 'bounded_generation': True, 'rocm': vendor == 'amd'}
                        narrator = GraphNarrator(settings, vendor) if graph else QwenNarrator(settings, directory)
                    try:
                        narrator.write_batch(items)
                    except RuntimeError:
                        if len(items) == 1:
                            raise
                        batch = 1
                        torch.cuda.empty_cache()
                        for text, target in items:
                            if not target.exists():
                                narrator.write(text, target)
                finally:
                    watchdog.cancel()
            database.executemany('UPDATE clips SET done_by=?,claim=NULL WHERE id=?', [(vendor, row[0]) for row in rows])
            database.commit()
            produced += len(rows)
            if produced <= 3 or produced % 30 == 0:
                print(f'{vendor} completed {produced} clips during this run', flush=True)


def make_preview(directory):
    if (directory / 'opening-preview.mp3').exists():
        return True
    with ledger(directory) as database:
        rows = database.execute('SELECT filename,text,pause,done_by FROM clips ORDER BY id LIMIT 3').fetchall()
    available = []
    for row in rows:
        if not row[3]:
            break
        available.append(row)
    if not available:
        return False
    publish_preview(directory, [(directory / name, pause, text) for name, text, pause, _ in available])
    return True


def publish_preview(directory, sections):
    wav = directory / 'opening-preview.wav'
    clip = directory / 'opening-preview.tmp.mp3'
    cues = write_chapter(sections, wav)
    ffmpeg('-i', wav, '-c:a', 'libmp3lame', '-b:a', '96k', clip)
    save(directory / 'opening-preview.json', cues)
    clip.replace(directory / 'opening-preview.mp3')
    wav.unlink(missing_ok=True)


def update(directory, **changes):
    current = read(directory / 'status.json')
    progress = counts(directory)
    save(directory / 'status.json', {**current, 'completed': current['total'] - progress.get(None, 0),
                                     'gpu_progress': {key: progress.get(key, 0) for key in WORKERS}, **changes})


def publish_finished_chapters(directory, book, selected):
    with ledger(directory) as database:
        done = {row[0] for row in database.execute('SELECT chapter FROM clips GROUP BY chapter HAVING count(*)=count(done_by)')}
        for track, chapter in enumerate((item for item in book['chapters'] if item['id'] in selected), 1):
            chapter_id = chapter['id']
            base = directory / f'chapter-{chapter_id:03d}'
            mp3 = base.with_suffix('.mp3')
            if chapter_id in done and not mp3.exists():
                rows = database.execute('SELECT filename,pause,text FROM clips WHERE chapter=? ORDER BY id', (chapter_id,))
                assemble_chapter(book, chapter, [(directory / filename, pause, text) for filename, pause, text in rows],
                                 base.with_suffix('.wav'), mp3, track, len(selected))
    return sorted(done)


def preview(directory):
    with lock(directory, 'coordinator'):
        update(directory, state='external-running', message='Rendering the opening of Chapter 1 on the RTX 3060')
        try:
            if make_preview(directory):
                return
            with ledger(directory) as database:
                text, = database.execute('SELECT text FROM clips ORDER BY id LIMIT 1').fetchone()
            boundaries = [match.end() for match in re.finditer(r'\n\n|[.!?](?:\s|$)', text[:120])]
            excerpt = text[:boundaries[-1]].strip() if boundaries else next(split_text(text, 120))[0]
            source = directory / 'preview-clip.wav'
            QwenNarrator({**read(directory / 'settings.json'), 'bounded_generation': True}, directory).write(excerpt, source)
            publish_preview(directory, [(source, 0, excerpt)])
            source.unlink(missing_ok=True)
        finally:
            update(directory, state='external-scheduled', message='Waiting for the overnight GPU scheduler')


def scheduler_environment(directory, config):
    source = SCHEDULER / 'scheduler'
    target = directory / 'scheduler-local'
    target.mkdir(exist_ok=True)
    for name in ('server.js', 'db.js', 'lease.js', 'model-catalog.json'):
        shutil.copy2(source / name, target / name)
    server = target / 'server.js'
    original = server.read_text(encoding='utf-8')
    marker = 'app.listen(port, () => {'
    if original.count(marker) != 1:
        raise RuntimeError('The installed scheduler listen configuration has changed.')
    server.write_text(original.replace(marker, 'app.listen(port, "127.0.0.1", () => {'), encoding='utf-8')
    with socket.socket() as listener:
        listener.bind(('127.0.0.1', 0))
        port = listener.getsockname()[1]
    token = secrets.token_hex(32)
    ffmpeg_path = Path(config['ffmpeg'])
    env = {**os.environ, 'PATH': str(ffmpeg_path.parent) + os.pathsep + os.environ['PATH'],
           'NODE_PATH': str(SCHEDULER / 'node_modules'), 'SCHEDULER_PORT': str(port),
           'SCHEDULER_URL': f'http://127.0.0.1:{port}', 'SCHEDULER_API_TOKEN': token,
           'SCHEDULER_DB': str(directory / f'scheduler-{int(time.time())}.sqlite'), 'OLLAMA_HOST': 'http://127.0.0.1:1'}
    return server, env, token


def start_process(directory, name, args, env):
    with (directory / f'{name}.log').open('ab') as log:
        return subprocess.Popen([str(item) for item in args], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=subprocess.CREATE_NO_WINDOW)


def request(base, token, path, data=None):
    request = urllib.request.Request(base + path, data=None if data is None else json.dumps(data).encode('utf-8'),
                                     headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=5) as connection:
        return json.load(connection)


def wait_for_health(base, token, process):
    for _ in range(45):
        if process.poll() is not None:
            break
        try:
            if request(base, token, '/health')['ok']:
                return
        except OSError:
            time.sleep(1)
    raise RuntimeError('The private GPU scheduler did not start. See scheduler.log.')


def waiting_for_jobs(directory, base, token, ids, processes, book, selected, smoke):
    released = set()
    while True:
        if any(process.poll() is not None for process in processes):
            raise RuntimeError('A scheduler process stopped. See the job logs.')
        current = {vendor: request(base, token, '/jobs/' + job) for vendor, job in ids.items()}
        failed = {vendor for vendor, job in current.items() if job['status'] in {'failed', 'cancelled'}}
        if failed and (smoke or failed == set(ids)):
            raise RuntimeError('A GPU job failed. See the GPU scheduler logs for the job error.')
        for vendor in failed - released:
            with ledger(directory) as database:
                database.execute('UPDATE clips SET claim=NULL WHERE claim=? AND done_by IS NULL', (vendor,))
        released.update(failed)
        if not smoke:
            make_preview(directory)
        finished = publish_finished_chapters(directory, book, selected)
        message = 'GPU scheduler: ' + ' · '.join(f"{WORKERS[vendor][1]} {job['status']}" for vendor, job in current.items())
        try:
            update(directory, state='external-running', finished=finished, message=message)
        except OSError as exc:
            if not windows_file_busy(exc):
                raise
            print(f'Progress update delayed by a Windows file lock: {exc}', file=sys.stderr, flush=True)
        if all(job['status'] in {'completed', 'failed', 'cancelled'} for job in current.values()):
            return
        time.sleep(4)


def render(directory):
    with lock(directory, 'coordinator'):
        if read(directory / 'status.json')['state'] == 'complete':
            return
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)
        processes = []
        try:
            config = read(directory / 'configuration.json')
            book = read(directory / 'book.json')
            settings = read(directory / 'settings.json')
            server, env, token = scheduler_environment(directory, config)
            os.environ['PATH'] = env['PATH']
            base = env['SCHEDULER_URL']
            processes.append(start_process(directory, 'scheduler', [config['node'], server], env))
            wait_for_health(base, token, processes[0])
            jobs = []
            for vendor, (worker_id, name, runtime) in WORKERS.items():
                python = str(RUNTIMES / runtime / 'python.exe')
                worker_env = {**env, 'WORKER_ID': worker_id, 'GPU_VENDOR': vendor, 'GPU_NAME': name,
                              'SHELL_ALLOWLIST': python, 'AUDIOBOOK_DEVICE': 'cuda:0',
                              'AUDIOBOOK_JOBS': str(directory.parent),
                              'HF_HUB_OFFLINE': '1', 'TRANSFORMERS_OFFLINE': '1'}
                python_paths = [ROOT / '.studio-fast-deps'] if vendor in config.get('graph_workers', []) else []
                if vendor == 'amd':
                    python_paths.extend((ROOT / '.studio-amd-deps', RUNTIMES / 'qwen3tts' / 'Lib' / 'site-packages'))
                if python_paths:
                    worker_env['PYTHONPATH'] = os.pathsep.join(map(str, python_paths))
                else:
                    worker_env.pop('PYTHONPATH', None)
                processes.append(start_process(directory, vendor, [config['node'], SCHEDULER / 'worker' / 'worker.js'], worker_env))
                jobs.append({'type': 'shell', 'timeout_seconds': 172800, 'maximum_retries': 2,
                             'requirements': {'gpu_vendor': vendor, 'preferred_worker': worker_id},
                             'input': {'command': python, 'args': ['-u', str(Path(__file__).resolve()), 'worker', directory.name, vendor],
                                       'cwd': str(ROOT)}})
            created = request(base, token, '/jobs/batch', {'jobs': jobs})['jobs']
            ids = dict(zip(WORKERS, [item['job_id'] for item in created]))
            save(directory / 'scheduler-jobs.json', ids)
            waiting_for_jobs(directory, base, token, ids, processes, book, settings['chapters'], config['smoke'])
            quantities = counts(directory)
            if quantities.get(None, 0) or (config['smoke'] and not all(quantities.get(vendor, 0) for vendor in WORKERS)):
                raise RuntimeError('The GPU workers did not produce all of the narration on both cards.')
            if not config['smoke']:
                make_preview(directory)

            def report(message, completed, total, finished):
                update(directory, state='external-running', message=message, finished=finished)

            def missing_clip(*_):
                raise RuntimeError('A generated clip is missing from the render folder.')

            render_book(book, directory, settings, report, missing_clip)
            update(directory, state='complete', message='Audiobook ready')
            print(f'Completed {directory.name} with {quantities}', flush=True)
        except Exception as exc:
            update(directory, state='external-failed', message=str(exc))
            raise
        finally:
            for process in reversed(processes):
                if process.poll() is None:
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'], capture_output=True)
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('prepare', 'preview', 'run', 'worker'))
    parser.add_argument('book', nargs='?')
    parser.add_argument('vendor', nargs='?', choices=WORKERS)
    parser.add_argument('--start-at', type=int, default=0)
    parser.add_argument('--smoke', action='store_true')
    args = parser.parse_args()
    if args.action == 'prepare':
        prepare(args.book, args.start_at, args.smoke)
        return
    if not args.book or not re.fullmatch(r'[0-9a-f]{32}', args.book):
        parser.error('Use an existing job ID.')
    directory = JOBS / args.book
    if args.action == 'run':
        render(directory)
    elif args.action == 'preview':
        preview(directory)
    elif args.vendor:
        render_clips(directory, args.vendor)
    else:
        parser.error('A worker must specify its GPU vendor.')


if __name__ == '__main__':
    main()
