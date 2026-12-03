import sys
from pathlib import Path


def load_pdf(stream, filename):
    dependencies = Path(__file__).resolve().parent / '.studio-deps'
    if dependencies.is_dir() and str(dependencies) not in sys.path:
        sys.path.insert(0, str(dependencies))
    try:
        from pypdf import PdfReader
        from pypdf.errors import PdfReadError
    except ImportError as exc:
        raise ValueError('Install pypdf in the Studio Python environment to import PDFs.') from exc

    try:
        reader = PdfReader(stream)
        if reader.is_encrypted:
            raise ValueError('Choose a PDF without password protection.')
        if len(reader.pages) > 3000:
            raise ValueError('The PDF exceeds the 3,000-page limit.')
        metadata = reader.metadata
        chapters = []
        total = 0
        for index, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or '').replace('\x00', '').strip()
            if not text:
                continue
            total += len(text)
            if total > 8_000_000:
                raise ValueError('The PDF exceeds the 8 million character limit.')
            chapters.append({'id': len(chapters) + 1, 'title': f'Page {index}', 'text': text})
    except (PdfReadError, RecursionError, IndexError, KeyError) as exc:
        raise ValueError('Could not read the PDF. Choose a valid PDF with selectable text.') from exc
    if not chapters:
        raise ValueError('The PDF has no selectable text. Run OCR on scanned pages before importing.')
    return {'title': ' '.join((metadata.title or '').split()) if metadata and metadata.title and metadata.title.strip()
            else Path(filename).stem,
            'author': ' '.join((metadata.author or '').split()) if metadata else '',
            'language': '', 'chapters': chapters}
