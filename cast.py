import base64
import re
from binascii import Error


PRESETS = (
    {'name': 'Alex', 'speaker': 'Ryan', 'portrait': 'alex'},
    {'name': 'Maya', 'speaker': 'Serena', 'portrait': 'maya'},
    {'name': 'Sam', 'speaker': 'Aiden', 'portrait': 'sam'},
    {'name': 'Nina', 'speaker': 'Vivian', 'portrait': 'nina'},
)
PORTRAITS = {preset['portrait'] for preset in PRESETS}
QUOTE = re.compile(r'“[^”]+”|"[^"\n]+"')
SPEECH_VERB = r'(?:said|asked|answered|replied|shouted|whispered|murmured|added)'


def parse_cast(value, speakers):
    if not isinstance(value, list) or len(value) > 12:
        raise ValueError('Add up to 12 characters.')
    cast = []
    seen = set()
    for item in value:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str):
            raise ValueError('Enter a name and voice for each character.')
        name = item['name'].strip()
        speaker = item.get('speaker')
        portrait = item.get('portrait', '')
        photo = item.get('photo', '')
        if not name or len(name) > 60 or ':' in name or '\n' in name or name.casefold() in seen or speaker not in speakers:
            raise ValueError('Use a unique character name and a supported Qwen voice.')
        if not isinstance(portrait, str) or (portrait and portrait not in PORTRAITS):
            raise ValueError('Choose an available character portrait.')
        if not isinstance(photo, str) or len(photo) > 160000:
            raise ValueError('This character picture is too large.')
        if photo:
            header = 'data:image/jpeg;base64,'
            try:
                valid = photo.startswith(header) and base64.b64decode(photo[len(header):], validate=True).startswith(b'\xff\xd8\xff')
            except Error:
                valid = False
            if not valid:
                raise ValueError('Choose a supported character picture.')
        seen.add(name.casefold())
        cast.append({'id': f'cast-{len(cast) + 1}', 'name': name, 'speaker': speaker, 'portrait': portrait, 'photo': photo})
    return cast


def dialogue_segments(text, cast):
    if not cast:
        yield text, None
        return
    characters = {item['name'].casefold(): item for item in cast}
    names = '|'.join(re.escape(item['name']) for item in sorted(cast, key=lambda item: -len(item['name'])))
    label = re.compile(rf'^({names}):[ \t]*', re.IGNORECASE)
    before = re.compile(rf'(?<!\w)({names})\s+{SPEECH_VERB}\s*[:,]\s*$', re.IGNORECASE)
    after = re.compile(rf'^\s*[,—– -]*\s*({names})\s+{SPEECH_VERB}\b', re.IGNORECASE)
    spans = []

    def append(fragment, character=None):
        if fragment:
            spans.append((fragment, character))

    for paragraph in text.splitlines(keepends=True):
        tagged = label.match(paragraph)
        if tagged:
            character = characters.get(tagged[1].casefold())
            append(paragraph[tagged.end():] if character else paragraph, character)
            continue
        cursor = 0
        previous_end = 0
        quotes = list(QUOTE.finditer(paragraph))
        for index, quote in enumerate(quotes):
            next_start = quotes[index + 1].start() if index + 1 < len(quotes) else len(paragraph)
            prior = before.search(paragraph[previous_end:quote.start()])
            following = after.search(paragraph[quote.end():next_start])
            previous_end = quote.end()
            if not prior and not following:
                continue
            if prior and following and prior[1].casefold() != following[1].casefold():
                continue
            append(paragraph[cursor:quote.start()])
            append(quote[0], characters.get((prior or following)[1].casefold()))
            cursor = quote.end()
        append(paragraph[cursor:])

    parts = []
    current = None
    for fragment, character in spans:
        if not fragment.strip():
            parts.append(fragment)
        elif character == current:
            parts.append(fragment)
        else:
            if ''.join(parts).strip():
                yield ''.join(parts), current
            parts = [fragment]
            current = character
    if ''.join(parts).strip():
        yield ''.join(parts), current
