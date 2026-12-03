import argparse
import json
import os
import re
import shutil
import threading
import time
import uuid
import webbrowser
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from epub_book import load_epub
from cast import PRESETS, parse_cast
from narration import LANGUAGES, MODELS, SPEAKERS, read_along_manifest, render_book
from pairing import Pairing
from pdf_book import load_pdf


ROOT = Path(__file__).resolve().parent
JOBS = Path(os.environ.get('AUDIOBOOK_JOBS', ROOT / 'jobs')).resolve()
WORKER = threading.Lock()
STATE = threading.RLock()
BOOK_LIMIT = 64 * 1024**2
BOOK_MIME = {'application/epub+zip': ('book.epub', load_epub), 'application/pdf': ('book.pdf', load_pdf)}
INBOX_UPLOAD = threading.Lock()
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8'),
          '/studio.js': ('studio.js', 'text/javascript; charset=utf-8'),
          '/cast-portraits.png': ('cast-portraits.png', 'image/png')}


def save(path, data):
    target = path.with_name(f'{path.name}.{uuid.uuid4().hex}.tmp')
    try:
        target.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        for delay in (0.025, 0.05, 0.1, 0.2, 0.4, 0.8, 1.6, None):
            try:
                target.replace(path)
                return
            except OSError as exc:
                if delay is None or not windows_file_busy(exc):
                    raise
                time.sleep(delay)
    finally:
        target.unlink(missing_ok=True)


def windows_file_busy(error):
    return getattr(error, 'winerror', None) in {5, 32, 33}


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def load_book(content, filename):
    suffix = Path(filename).suffix.lower()
    for default, loader in BOOK_MIME.values():
        if suffix == Path(default).suffix:
            return loader(BytesIO(content), filename)
    raise ValueError('Choose an EPUB or a PDF file.')


def job_status(directory):
    status = directory / 'status.json'
    return read(status) if status.exists() else {'state': 'ready', 'completed': 0, 'total': 0, 'finished': []}


def public_book(directory, book):
    with STATE:
        status = job_status(directory)
    settings = directory / 'settings.json'
    cast = read(settings).get('cast', []) if settings.is_file() else book.get('cast_defaults', [])
    return {**{key: book[key] for key in ('title', 'author', 'language')}, 'id': directory.name,
            'chapters': [{'id': chapter['id'], 'title': chapter['title'], 'words': len(chapter['text'].split()),
                          'preview': chapter['text'][:600]} for chapter in book['chapters']], 'status': status,
            'audio_preview': (directory / 'opening-preview.mp3').is_file(), 'cast': cast,
            'previous': book.get('previous')}


def worker(directory, book, settings):
    progress = {**job_status(directory), 'state': 'running', 'message': 'Starting'}

    def update(**changes):
        with STATE:
            progress.update(changes)
            save(directory / 'status.json', progress)

    def report(message, completed, total, finished):
        update(message=message, completed=completed, total=total, finished=list(finished))

    try:
        render_book(book, directory, settings, report)
        message = 'Audiobook ready'
        language = settings['language']
        wants_alignment = language == 'English' or (language == 'Auto' and book['language'].lower().split('-')[0] == 'en')
        if wants_alignment and (ROOT / '.studio-align-model' / 'model.bin').is_file():
            update(message='Matching spoken words', total=progress['total'])
            try:
                from align_words import align_directory
                align_directory(directory)
            except Exception as exc:
                print(f'Word alignment skipped: {exc}', flush=True)
                message = 'Audiobook ready with passage highlighting'
        update(state='complete', message=message)
    except Exception as exc:
        update(state='failed', message=str(exc)[:1200] or type(exc).__name__)
    finally:
        WORKER.release()


def launch_worker(directory, book, settings, status):
    save(directory / 'status.json', {**status, 'state': 'running', 'message': 'Starting',
                                     'selected': settings['chapters']})
    threading.Thread(target=worker, args=(directory, book, settings), daemon=True).start()


def run_scheduled(stop):
    while not stop.wait(2):
        with STATE:
            if WORKER.locked():
                continue
            due = []
            for path in JOBS.glob('*/status.json'):
                status = read(path)
                if status['state'] == 'scheduled' and status['start_at'] <= time.time():
                    due.append((status['start_at'], path.parent, status))
            if not due or not WORKER.acquire(blocking=False):
                continue
            _, directory, status = min(due)
            try:
                launch_worker(directory, read(directory / 'book.json'), read(directory / 'settings.json'), status)
            except (ValueError, OSError) as exc:
                save(directory / 'status.json', {**status, 'state': 'failed', 'message': str(exc)})
                WORKER.release()


class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup()
        self.connection.settimeout(45)

    def send_data(self, content, media='application/json; charset=utf-8', status=200):
        self.send_response(status)
        self.send_header('Content-Type', media)
        self.send_header('Content-Length', str(len(content)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(content)

    def json(self, data, status=200):
        self.send_data(json.dumps(data, ensure_ascii=False).encode('utf-8'), status=status)

    def is_local_request(self):
        hosts = {f'{host}:{self.server.server_port}' for host in ('127.0.0.1', 'localhost')}
        host = self.headers.get('Host')
        return host in hosts and self.headers.get('Origin') == f'http://{host}'

    def form(self, limit):
        if not self.is_local_request():
            raise ValueError('Open the app directly in your local browser.')
        content_type = self.headers.get('Content-Type', '')
        if not content_type.lower().startswith('multipart/form-data;'):
            raise ValueError('Expected a file upload form.')
        length = int(self.headers.get('Content-Length', '0'))
        if not 0 < length <= limit:
            raise ValueError(f'The upload must be under {limit // 1024**2} MB.')
        header = f'Content-Type: {content_type}\r\n\r\n'.encode('ascii')
        request = BytesParser(policy=policy.default).parsebytes(header + self.rfile.read(length))
        return {part.get_param('name', header='content-disposition'): part for part in request.iter_parts()}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in STATIC:
            filename, media = STATIC[path]
            file = ROOT / 'web' / filename
            if file.is_file():
                self.send_data(file.read_bytes(), media)
            else:
                self.json({'error': 'File not found.'}, 404)
            return
        if path == '/api/options':
            self.json({'models': MODELS, 'speakers': SPEAKERS, 'languages': LANGUAGES,
                       'ffmpeg': bool(shutil.which('ffmpeg')), 'pairing': hasattr(self.server, 'pair'), 'presets': PRESETS})
            return
        if path == '/api/inbox':
            if self.headers.get('Host') not in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}:
                self.json({'error': 'Open the desktop studio on localhost.'}, 403)
                return
            drafts = []
            for item in JOBS.glob('*/book.json'):
                if not re.fullmatch(r'[0-9a-f]{32}', item.parent.name) or job_status(item.parent)['state'] != 'ready':
                    continue
                book = read(item)
                if book.get('mobile_upload'):
                    drafts.append((item.stat().st_mtime, {'id': item.parent.name, 'title': book['title']}))
            self.json({'books': [book for _, book in sorted(drafts, key=lambda item: item[0], reverse=True)]})
            return
        if path == '/api/pairing' and hasattr(self.server, 'pair'):
            if self.headers.get('Host') not in {f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'}:
                self.json({'error': 'Open the desktop studio on localhost.'}, 403)
                return
            self.json(self.server.pair.pairing.local_status())
            return
        match = re.fullmatch(r'/api/books/([0-9a-f]{32})(?:/(audiobook\.m4b|chapters\.zip|(?:opening-preview|chapter-\d{3,})\.(?:json|mp3)))?', path)
        if not match:
            self.json({'error': 'Page not found.'}, 404)
            return
        directory = JOBS / match[1]
        if not (directory / 'book.json').is_file():
            self.json({'error': 'Import your EPUB to start again.'}, 404)
            return
        book = read(directory / 'book.json')
        filename = match[2]
        if not filename:
            self.json(public_book(directory, book))
            return
        file_path = directory / filename
        if filename.startswith('opening-preview.') and file_path.is_file():
            if filename.endswith('.json'):
                self.json(read(file_path))
            else:
                self.send_audio(file_path, 'audio/mpeg', 'Opening%20preview.mp3' if 'download=1' in self.path else None)
            return
        with STATE:
            status = job_status(directory)
        chapter = filename.startswith('chapter-')
        ready = (chapter and int(Path(filename).stem.split('-')[1]) in status['finished']) or status['state'] == 'complete'
        if not file_path.is_file() or not ready:
            self.json({'error': 'This audio is still being prepared.'}, 404)
            return
        if filename.endswith('.json'):
            self.json(read(file_path))
            return
        media = 'audio/mpeg' if chapter else 'audio/mp4' if filename.endswith('.m4b') else 'application/zip'
        if chapter:
            heading = next(item['title'] for item in book['chapters'] if item['id'] == int(Path(filename).stem.split('-')[1]))
            download = quote(heading[:120] + '.mp3', safe='') if 'download' in parse_qs(urlsplit(self.path).query) else None
        else:
            extension = '.m4b' if filename.endswith('.m4b') else '.zip'
            download = quote(book['title'][:120] + extension, safe='')
        self.send_audio(file_path, media, download)

    def send_audio(self, file_path, media, download):
        size = file_path.stat().st_size
        start, end = 0, size - 1
        requested = self.headers.get('Range')
        if requested:
            match = re.fullmatch(r'bytes=(\d*)-(\d*)', requested.strip())
            if match and match[1]:
                start = int(match[1])
                end = min(end, int(match[2])) if match[2] else end
            elif match and match[2]:
                start = max(0, size - int(match[2]))
            if not match or (not match[1] and not match[2]) or start > end:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{size}')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
        self.send_response(206 if requested else 200)
        self.send_header('Content-Type', media)
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if requested:
            self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
        if download:
            self.send_header('Content-Disposition', f"attachment; filename*=UTF-8''{download}")
        self.end_headers()
        try:
            with file_path.open('rb') as audio:
                audio.seek(start)
                remaining = end - start + 1
                while remaining > 0:
                    data = audio.read(min(remaining, 128 * 1024))
                    if not data:
                        break
                    self.wfile.write(data)
                    remaining -= len(data)
        except (ConnectionError, TimeoutError):
            pass

    def do_POST(self):
        path = urlsplit(self.path).path
        try:
            if path == '/api/pairing' and hasattr(self.server, 'pair'):
                form = self.form(8192)
                action = form.get('action')
                peer = form.get('peer')
                if action is None or action.get_content().strip() not in {'invite', 'nearby', 'accept', 'decline', 'revoke'}:
                    raise ValueError('Choose a pairing action.')
                self.json(self.server.pair.pairing.local_action(action.get_content().strip(), self.server.pair.server_port,
                                                                 peer.get_content().strip() if peer else ''))
                return
            if path == '/api/books':
                self.import_book()
                return
            if path == '/api/books/cast-sample':
                self.form(8192)
                self.create_book({
                    'title': 'The station after midnight', 'author': 'Audiobook Studio sample', 'language': 'en',
                    'cast_defaults': parse_cast(list(PRESETS), SPEAKERS),
                    'chapters': [{'id': 1, 'title': 'The last train', 'text': (
                        'The four friends waited beneath the station clock.\n\n'
                        'Alex: Are we the only ones here?\n\n'
                        'Maya: I can hear a train coming.\n\n'
                        'Sam: Look. The lights are coming on.\n\n'
                        'Nina: Then let’s find our seats.')}],
                })
                return
            match = re.fullmatch(r'/api/books/([0-9a-f]{32})/(start|resume|cancel-schedule|new-version)', path)
            if not match:
                self.json({'error': 'Page not found.'}, 404)
                return
            directory = JOBS / match[1]
            if not (directory / 'book.json').is_file():
                self.json({'error': 'Import your EPUB to start again.'}, 404)
                return
            if match[2] == 'new-version':
                self.form(8192)
                source = read(directory / 'book.json')
                previous = public_book(directory, source)
                self.create_book({**source, 'cast_defaults': previous['cast'], 'previous': match[1]},
                                 previous['status'].get('selected'))
            elif match[2] == 'cancel-schedule':
                self.form(8192)
                with STATE:
                    if job_status(directory)['state'] != 'scheduled':
                        raise ValueError('This job has already started.')
                    save(directory / 'status.json', {'state': 'ready', 'completed': 0, 'total': 0, 'finished': []})
                self.json(public_book(directory, read(directory / 'book.json')))
            else:
                self.start_job(directory, match[2] == 'resume')
        except (ValueError, UnicodeError) as exc:
            self.json({'error': str(exc)}, 400)

    def import_book(self):
        upload = self.form(BOOK_LIMIT + 65536).get('epub')
        if upload is None or not upload.get_filename():
            raise ValueError('Choose an EPUB or a PDF file.')
        content = upload.get_payload(decode=True)
        if len(content) > BOOK_LIMIT:
            raise ValueError('Choose a book no larger than 64 MB.')
        self.create_book(load_book(content, upload.get_filename()))

    def create_book(self, book, selected=None, summary=False):
        directory = JOBS / uuid.uuid4().hex
        directory.mkdir()
        save(directory / 'book.json', book)
        if selected:
            save(directory / 'status.json', {'state': 'ready', 'completed': 0, 'total': 0, 'finished': [], 'selected': selected})
        self.json({'id': directory.name, 'title': book['title']} if summary else public_book(directory, book), 201)

    def start_job(self, directory, resume):
        form = self.form(48 * 1024**2)
        book = read(directory / 'book.json')
        with STATE:
            status = job_status(directory)
            required = 'failed' if resume else 'ready'
            if status['state'] != required:
                raise ValueError('This book already has a conversion. Import it again to choose new settings.')
            settings = read(directory / 'settings.json') if resume else parse_settings(form, book, directory)
            start_at = settings.get('start_at') if not resume else None
            if start_at:
                save(directory / 'settings.json', settings)
                save(directory / 'status.json', {**status, 'state': 'scheduled', 'message': 'Waiting for the start time',
                                                 'start_at': start_at, 'selected': settings['chapters']})
            elif WORKER.acquire(blocking=False):
                try:
                    save(directory / 'settings.json', settings)
                    launch_worker(directory, book, settings, status)
                except Exception:
                    WORKER.release()
                    raise
            else:
                self.json({'error': 'A narration is already running. Wait for it to finish or choose a future start time.'}, 409)
                return
        self.json(public_book(directory, book), 202)


def take_audio(form, name):
    part = form.get(name)
    if part is None or not part.get_filename():
        return None
    content = part.get_payload(decode=True)
    extension = Path(part.get_filename()).suffix.lower()
    if extension not in {'.wav', '.mp3'} or not content:
        raise ValueError('Choose a WAV or MP3 for the reference or intro audio.')
    return extension, content


def parse_settings(form, book, directory):
    part = form.get('settings')
    if part is None:
        raise ValueError('Narration settings are missing.')
    settings = json.loads(part.get_payload(decode=True))
    if not isinstance(settings, dict):
        raise ValueError('Narration settings must be an object.')
    mode = settings.get('mode')
    if mode not in MODELS:
        raise ValueError('Choose a Qwen narration mode.')
    requested = settings.get('chapters')
    ids = {chapter['id'] for chapter in book['chapters']}
    if not isinstance(requested, list) or not requested or any(type(item) is not int or item not in ids for item in requested):
        raise ValueError('Select at least one chapter.')
    speaker = settings.get('speaker')
    language = settings.get('language')
    if speaker not in SPEAKERS or language not in {'Auto', *LANGUAGES.values()}:
        raise ValueError('Choose a supported speaker and language.')
    size = settings.get('chunk_size')
    if type(size) is not int or not 120 <= size <= 600:
        raise ValueError('The chunk size must be between 120 and 600 characters.')
    model = str(settings.get('model', '')).strip() or MODELS[mode]
    style = str(settings.get('style', '')).strip()
    transcript = str(settings.get('transcript', '')).strip()
    cast = parse_cast(settings.get('cast', []), SPEAKERS)
    if cast and mode != 'custom':
        raise ValueError('Choose the built-in Qwen speaker mode for a character cast.')
    start_at = settings.get('start_at')
    if start_at is not None and (type(start_at) is not int or start_at <= time.time() or start_at > time.time() + 366 * 86400):
        raise ValueError('Choose a start time within the next year.')
    reference = take_audio(form, 'reference') if mode == 'clone' else None
    intro = take_audio(form, 'intro')
    if mode == 'clone' and not reference:
        raise ValueError('Add a reference clip for voice cloning.')
    if mode == 'design' and not style:
        raise ValueError('Describe the voice you want to design.')
    for name, audio in (('reference', reference), ('intro', intro)):
        for previous in directory.glob(f'{name}.upload.*'):
            previous.unlink()
        if audio:
            extension, content = audio
            (directory / f'{name}.upload{extension}').write_bytes(content)
    return {'mode': mode, 'model': model, 'speaker': speaker, 'style': style, 'transcript': transcript,
            'language': language, 'chunk_size': size, 'chapters': sorted(set(requested)), 'start_at': start_at, 'cast': cast}


class PairingHandler(Handler):
    def log_message(self, format, *args):
        pass

    def do_POST(self):
        if self.path == '/inbox':
            self.upload_book()
            return
        if self.path not in {'/pair', '/pair/result'}:
            self.json({'error': 'Unknown pairing endpoint.'}, 404)
            return
        try:
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= 4096 or self.headers.get('Content-Type') != 'application/json':
                raise ValueError('Invalid pairing request.')
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError('Invalid pairing request.')
            if self.path == '/pair':
                if self.server.pairing.request_pairing(data):
                    self.json({'state': 'pending'}, 202)
                    return
            else:
                challenge = data.get('challenge')
                if isinstance(challenge, str):
                    token = self.server.pairing.pairing_result(challenge)
                    if token is not None:
                        self.json({'state': 'accepted', 'token': token} if token else {'state': 'pending'})
                        return
            self.json({'error': 'The pairing link expired, was declined, or is already in use.'}, 403)
        except (ValueError, UnicodeError) as exc:
            self.json({'error': str(exc)}, 400)

    def upload_book(self):
        if not self.server.pairing.authorized(self.headers.get('Authorization', '')):
            self.json({'error': 'Pair this device again in Audiobook Studio.'}, 401)
            return
        if not INBOX_UPLOAD.acquire(blocking=False):
            self.json({'error': 'The PC is receiving another book. Try again shortly.'}, 409)
            return
        try:
            media = self.headers.get('Content-Type', '').strip().lower()
            if media not in BOOK_MIME or self.headers.get('Transfer-Encoding'):
                raise ValueError('Choose an EPUB or a PDF file.')
            length = int(self.headers.get('Content-Length', '0'))
            if not 0 < length <= BOOK_LIMIT:
                raise ValueError('Choose a book no larger than 64 MB.')
            default, _ = BOOK_MIME[media]
            name = unquote(self.headers.get('X-Book-Name', ''))[:256]
            name = name.replace('\\', '/').rsplit('/', 1)[-1]
            if Path(name).suffix.lower() != Path(default).suffix or not name.isprintable():
                name = default
            data = self.rfile.read(length)
            if len(data) != length:
                raise ValueError('The upload was interrupted. Send the book again.')
            book = load_book(data, name)
            book['mobile_upload'] = True
            self.create_book(book, summary=True)
        except (ValueError, UnicodeError) as exc:
            self.json({'error': str(exc)}, 400)
        finally:
            INBOX_UPLOAD.release()

    def do_GET(self):
        if not self.server.pairing.authorized(self.headers.get('Authorization', '')):
            self.json({'error': 'Pair this device again in Audiobook Studio.'}, 401)
            return
        path = urlsplit(self.path).path
        if path.strip('/') == 'library':
            library = []
            for directory in JOBS.iterdir():
                archive = directory / 'chapters.zip'
                if (not re.fullmatch(r'[0-9a-f]{32}', directory.name) or not archive.is_file()
                        or job_status(directory)['state'] != 'complete'):
                    continue
                book = read(directory / 'book.json')
                library.append({'id': directory.name, 'title': book['title'], 'author': book['author'],
                                'bytes': archive.stat().st_size})
            self.json({'books': sorted(library, key=lambda book: book['title'].casefold())})
            return
        match = re.fullmatch(r'/?library/([0-9a-f]{32})/(chapters\.zip|manifest\.json)', path)
        if match:
            directory = JOBS / match[1]
            archive = directory / 'chapters.zip'
            if archive.is_file() and job_status(directory)['state'] == 'complete':
                if match[2] == 'manifest.json':
                    self.json(read_along_manifest(directory))
                else:
                    self.send_audio(archive, 'application/zip', None)
                return
        self.json({'error': 'Book not found.'}, 404)


def main():
    parser = argparse.ArgumentParser(description='Run the local EPUB audiobook studio.')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--pair', action='store_true', help='Enable Android pairing and book transfer.')
    parser.add_argument('--open', action='store_true', help='Open the studio in your default browser.')
    args = parser.parse_args()
    JOBS.mkdir(parents=True, exist_ok=True)
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    for path in JOBS.glob('*/status.json'):
        status = read(path)
        if status['state'] == 'running':
            save(path, {**status, 'state': 'failed', 'message': 'The app closed during narration. Resume to continue.'})
    print(f'Audiobook Studio http://127.0.0.1:{args.port}', flush=True)
    stop_schedule = threading.Event()
    threading.Thread(target=run_scheduled, args=(stop_schedule,), daemon=True).start()
    if args.open:
        threading.Thread(target=webbrowser.open, args=(f'http://127.0.0.1:{args.port}',), daemon=True).start()
    with server:
        if args.pair:
            server.pair = ThreadingHTTPServer(('127.0.0.1', 0), PairingHandler)
            server.pair.pairing = Pairing(JOBS, ROOT / 'tailcat' / 'retrohub_tailcat.dll')
            threading.Thread(target=server.pair.serve_forever, daemon=True).start()
            if server.pair.pairing.peers:
                server.pair.pairing.state = 'connecting'
                threading.Thread(target=server.pair.pairing.start, args=(server.pair.server_port, False), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop_schedule.set()
            if args.pair:
                server.pair.shutdown()
                server.pair.server_close()
                server.pair.pairing.nearby.close()
                server.pair.pairing.close()


if __name__ == '__main__':
    main()
