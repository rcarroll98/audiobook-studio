import sys
import threading
import traceback
import webbrowser
from pathlib import Path


ROOT = Path(__file__).resolve().parent
mode, book_id = sys.argv[1:3]
directory = ROOT / 'jobs' / book_id
with (directory / f'{mode}-task.log').open('a', encoding='utf-8', buffering=1) as log:
    sys.stdout = sys.stderr = log
    if mode == 'live':
        from app import main

        sys.argv = ['app.py', '--pair']
        timer = threading.Timer(.8, webbrowser.open, args=(f'http://127.0.0.1:8765/?book={book_id}',))
        timer.daemon = True
        timer.start()
        main()
    elif mode == 'render':
        from overnight import render

        try:
            render(directory)
        except Exception:
            traceback.print_exc(file=log)
            raise SystemExit(1)
    elif mode == 'align':
        from align_words import main

        sys.argv = ['align_words.py', str(directory)]
        try:
            main()
        except Exception:
            traceback.print_exc(file=log)
            raise SystemExit(1)
