import posixpath
import re
import zipfile
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit
from xml.etree import ElementTree as ET


MAX_ENTRY = 24 * 1024 * 1024


def read_entry(book, name):
    info = book.getinfo(name)
    if info.file_size > MAX_ENTRY:
        raise ValueError(f"An EPUB section exceeds the {MAX_ENTRY // 1024**2} MB limit.")
    return book.read(info)


def local_name(tag):
    return tag.rsplit('}', 1)[-1]


def resolve_link(base, href):
    parts = urlsplit(href)
    if parts.scheme or parts.netloc:
        return None, ''
    path = posixpath.normpath(posixpath.join(posixpath.dirname(base), unquote(parts.path))) if parts.path else base
    return path, unquote(parts.fragment)


class ChapterText(HTMLParser):
    blocks = {'p', 'div', 'section', 'article', 'li', 'blockquote', 'br', 'hr', 'pre', 'tr', 'dt', 'dd',
              'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
    hidden = {'head', 'script', 'style', 'svg', 'math', 'nav', 'noscript', 'rt', 'rp'}
    headings = {'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}

    def __init__(self, labels):
        super().__init__(convert_charrefs=True)
        self.labels = labels
        self.sections = []
        self.reset_section(labels.get('', ''))
        self.skip = []

    def reset_section(self, title):
        self.title = title
        self.heading = None
        self.pieces = []

    def finish_section(self):
        paragraphs = [' '.join(line.split()) for line in ''.join(self.pieces).split('\n')]
        text = '\n\n'.join(filter(None, paragraphs))
        if any(character.isalnum() for character in text):
            self.sections.append((self.title, text))

    def handle_starttag(self, tag, attrs):
        if self.skip or tag in self.hidden:
            if tag in self.hidden:
                self.skip.append(tag)
            return
        attributes = dict(attrs)
        anchor = attributes.get('id') or attributes.get('name')
        if anchor and anchor in self.labels:
            self.finish_section()
            self.reset_section(self.labels[anchor])
        if tag in self.blocks:
            self.pieces.append('\n')
        if tag in self.headings and not self.title:
            self.heading = []

    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag in self.headings and self.heading is not None:
            self.title = ' '.join(''.join(self.heading).split())
            self.heading = None
        if tag in self.blocks:
            self.pieces.append('\n')

    def handle_data(self, data):
        if self.skip:
            return
        data = re.sub(r'\s+', ' ', data).replace('\xad', '').replace('\u200b', '')
        self.pieces.append(data)
        if self.heading is not None:
            self.heading.append(data)


def toc_entries(root, entry_type, depth_type, depth=0):
    tag = local_name(root.tag)
    depth += tag in depth_type
    if tag == entry_type == 'a':
        yield root.get('href'), ''.join(root.itertext()), depth
    elif tag == entry_type == 'navPoint':
        content = next((child for child in root if local_name(child.tag) == 'content'), None)
        label = next((child for child in root if local_name(child.tag) == 'navLabel'), None)
        if content is not None and label is not None:
            yield content.get('src'), ''.join(label.itertext()), depth
    for child in root:
        yield from toc_entries(child, entry_type, depth_type, depth)


def read_toc(book, manifest, ncx_id):
    sources = []
    for item_id, (path, item) in manifest.items():
        is_nav = 'nav' in item.get('properties', '').split()
        is_ncx = item_id == ncx_id or item.get('media-type') == 'application/x-dtbncx+xml'
        if not (is_nav or is_ncx):
            continue
        try:
            root = ET.fromstring(read_entry(book, path))
        except (KeyError, ET.ParseError):
            continue
        if is_nav:
            toc = next((node for node in root.iter() if local_name(node.tag) == 'nav' and
                        'toc' in node.get('{http://www.idpf.org/2007/ops}type', '').split()), None)
            entries = [] if toc is None else toc_entries(toc, 'a', {'ol', 'ul'})
        else:
            entries = toc_entries(root, 'navPoint', {'navPoint'})
        locations = {}
        for href, label, depth in entries:
            if href and label.strip():
                target, anchor = resolve_link(path, href)
                locations.setdefault(target, []).append((depth, anchor, ' '.join(label.split())))
        sources.append((is_nav, locations))
    labels = {}
    for _, locations in sorted(sources, key=lambda source: not source[0]):
        for target, entries in locations.items():
            if target not in labels:
                level = min(depth for depth, _, _ in entries)
                labels[target] = {anchor: title for depth, anchor, title in entries if depth == level}
    return labels


def load_epub(stream, filename):
    try:
        with zipfile.ZipFile(stream) as book:
            container = ET.fromstring(read_entry(book, 'META-INF/container.xml'))
            package_path = next(node.get('full-path') for node in container.iter() if local_name(node.tag) == 'rootfile')
            package = ET.fromstring(read_entry(book, package_path))
            metadata = package.find('./{*}metadata')
            title = metadata.findtext('./{*}title', '') if metadata is not None else ''
            author = metadata.findtext('./{*}creator', '') if metadata is not None else ''
            language = metadata.findtext('./{*}language', '') if metadata is not None else ''
            manifest = {item.get('id'): (resolve_link(package_path, item.get('href', ''))[0], item)
                        for item in package.findall('./{*}manifest/{*}item')}
            spine = package.find('./{*}spine')
            if spine is None:
                raise ValueError('The EPUB has no reading order.')
            labels = read_toc(book, manifest, spine.get('toc'))
            chapters = []
            total_characters = 0
            for itemref in spine:
                path, item = manifest.get(itemref.get('idref'), (None, {}))
                if (not path or itemref.get('linear') == 'no' or 'nav' in item.get('properties', '').split()
                        or item.get('media-type') not in {'application/xhtml+xml', 'text/html'}):
                    continue
                raw = read_entry(book, path)
                encoding = re.search(rb'encoding=[\'"]([a-zA-Z0-9_-]+)', raw[:200])
                codec = 'utf-16' if raw.startswith((b'\xff\xfe', b'\xfe\xff')) else encoding[1].decode() if encoding else 'utf-8-sig'
                reader = ChapterText(labels.get(path, {}))
                reader.feed(raw.decode(codec, errors='replace'))
                reader.close()
                reader.finish_section()
                for heading, text in reader.sections:
                    total_characters += len(text)
                    if total_characters > 8_000_000:
                        raise ValueError('The EPUB exceeds the 8 million character limit.')
                    chapters.append({'id': len(chapters) + 1, 'title': heading or f'Section {len(chapters) + 1}', 'text': text})
    except (zipfile.BadZipFile, KeyError, ET.ParseError, StopIteration, LookupError, RuntimeError) as exc:
        raise ValueError('Could not read the EPUB. Use a valid, unencrypted EPUB file.') from exc
    if not chapters:
        raise ValueError('The EPUB contains no readable text in its reading order.')
    return {'title': ' '.join(title.split()) or Path(filename).stem, 'author': ' '.join(author.split()),
            'language': language.strip(), 'chapters': chapters}


def split_text(text, limit):
    sentence_end = re.compile(r'(?:[.!?…]+[”’"\')\]]*\s+|[。！？]+[」』】”’]*|\n\n)')
    while len(text) > limit:
        ends = [match.end() for match in sentence_end.finditer(text[:limit]) if match.end() >= limit // 3]
        end = ends[-1] if ends else max(text.rfind(' ', 0, limit + 1), text.rfind('\n', 0, limit + 1))
        if end <= 0:
            end = limit
        yield text[:end].strip(), 320 if '\n\n' in text[max(0, end - 2):end + 2] else 140
        text = text[end:].lstrip()
    if text:
        yield text, 0
