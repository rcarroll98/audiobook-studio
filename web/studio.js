const byId = id => document.getElementById(id);
const options = { models: {}, languages: {}, ffmpeg: true };
let book = null;
let selected = new Set();
let rows = new Map();
let loading = false;
let poll = null;
let previewFor = '';
let castDraft = [];

async function request(url, form) {
  const response = await fetch(url, form ? { method: 'POST', body: form } : undefined);
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || `Request failed (${response.status}).`);
  return data;
}

function showError(message = '') {
  byId('error').textContent = message;
  byId('error').hidden = !message;
}

function setMode() {
  const mode = byId('mode').value;
  byId('speaker-field').hidden = mode !== 'custom';
  byId('clone-fields').hidden = mode !== 'clone';
  byId('reference').required = mode === 'clone';
  byId('style-field').hidden = mode !== 'design';
  byId('voice-style').required = mode === 'design';
  byId('model').placeholder = options.models[mode] || '';
  byId('cast-editor').hidden = mode !== 'custom' || book?.status.state !== 'ready';
  for (const row of byId('cast-list').children) row.disabled = byId('cast-editor').hidden;
}

function characterPortrait(profile) {
  const thumb = document.createElement('span');
  thumb.className = 'cast-portrait';
  thumb.setAttribute('aria-hidden', 'true');
  if (profile.photo) {
    const image = new Image();
    image.alt = '';
    image.src = profile.photo;
    thumb.append(image);
  } else if (profile.portrait) {
    thumb.classList.add('portrait-' + profile.portrait);
  } else {
    thumb.textContent = profile.name.trim().slice(0, 1).toUpperCase();
  }
  return thumb;
}

async function characterPhoto(file) {
  if (file.size > 12 * 1024 * 1024) throw new Error('Choose a picture under 12 MB.');
  const bitmap = await createImageBitmap(file);
  try {
    const canvas = document.createElement('canvas');
    canvas.width = canvas.height = 160;
    const side = Math.min(bitmap.width, bitmap.height);
    canvas.getContext('2d').drawImage(bitmap, (bitmap.width - side) / 2, (bitmap.height - side) / 2, side, side, 0, 0, 160, 160);
    return canvas.toDataURL('image/jpeg', 0.85);
  } finally {
    bitmap.close();
  }
}

function saveCastDraft() {
  try {
    localStorage.setItem('studio-cast:' + book.id, JSON.stringify(castDraft));
  } catch {
    // The active draft can still be generated if the browser storage is full.
  }
}

function addCharacter(profile) {
  if (castDraft.length >= 12) return;
  castDraft.push({ ...profile });
  saveCastDraft();
  renderCast();
  byId('cast-list').lastElementChild?.querySelector('input').focus();
}

function renderCast() {
  const maxed = castDraft.length >= 12;
  byId('cast-add').disabled = maxed;
  byId('cast-presets').replaceChildren(...(options.presets || []).map(profile => {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'cast-preset';
    button.disabled = maxed || castDraft.some(character => character.name.trim().toLowerCase() === profile.name.toLowerCase());
    const label = document.createElement('span');
    label.textContent = profile.name;
    const voice = document.createElement('small');
    voice.textContent = profile.speaker;
    label.append(voice);
    button.append(characterPortrait(profile), label);
    button.addEventListener('click', () => addCharacter(profile));
    return button;
  }));
  byId('cast-list').replaceChildren(...castDraft.map((profile, index) => {
    const row = document.createElement('fieldset');
    row.className = 'cast-profile';
    const legend = document.createElement('legend');
    legend.textContent = profile.name || 'New character';
    let portrait = characterPortrait(profile);
    const nameLabel = document.createElement('label');
    nameLabel.textContent = 'Character name';
    const name = document.createElement('input');
    name.type = 'text';
    name.required = true;
    name.maxLength = 60;
    name.value = profile.name;
    name.addEventListener('input', () => {
      profile.name = name.value;
      legend.textContent = name.value.trim() || 'New character';
      const next = characterPortrait(profile);
      portrait.replaceWith(next);
      portrait = next;
      const names = new Set(castDraft.map(character => character.name.trim().toLowerCase()));
      Array.from(byId('cast-presets').children).forEach((button, i) => {
        button.disabled = maxed || names.has(options.presets[i].name.toLowerCase());
      });
      saveCastDraft();
    });
    nameLabel.append(name);
    const voiceLabel = document.createElement('label');
    voiceLabel.textContent = 'Qwen voice';
    const voice = document.createElement('select');
    voice.replaceChildren(...(options.speakers || []).map(speaker => new Option(speaker)));
    voice.value = profile.speaker;
    voice.addEventListener('change', () => {
      profile.speaker = voice.value;
      saveCastDraft();
    });
    voiceLabel.append(voice);
    const photoLabel = document.createElement('label');
    photoLabel.textContent = 'Picture';
    const photo = document.createElement('input');
    photo.type = 'file';
    photo.accept = 'image/*';
    photo.addEventListener('change', async () => {
      if (!photo.files[0]) return;
      try {
        const image = await characterPhoto(photo.files[0]);
        if (!castDraft.includes(profile) || book?.status.state !== 'ready') return;
        profile.photo = image;
        saveCastDraft();
        renderCast();
      } catch {
        showError('Choose a readable picture under 12 MB.');
      }
    });
    photoLabel.append(photo);
    const buttons = document.createElement('div');
    buttons.className = 'button-row';
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.className = 'text-button';
    remove.textContent = 'Remove character';
    remove.addEventListener('click', () => {
      castDraft.splice(index, 1);
      saveCastDraft();
      renderCast();
      byId('cast-add').focus();
    });
    buttons.append(remove);
    if (profile.photo) {
      const reset = document.createElement('button');
      reset.type = 'button';
      reset.className = 'text-button';
      reset.textContent = 'Reset picture';
      reset.addEventListener('click', () => {
        delete profile.photo;
        saveCastDraft();
        renderCast();
      });
      buttons.append(reset);
    }
    row.append(legend, nameLabel, voiceLabel, portrait, photoLabel, buttons);
    return row;
  }));
}

function updateSelection() {
  const total = book?.chapters.length || 0;
  const active = book?.status.state === 'ready';
  const count = selected.size;
  byId('chapter-count').textContent = `${count} of ${total} selected`;
  byId('toggle-all').textContent = count === total ? 'Deselect all' : 'Select all';
  byId('toggle-all').hidden = !active;
  byId('settings-fields').disabled = !active && Boolean(book);
  byId('generate').disabled = !active || !count || loading || !options.ffmpeg;
  byId('generate').textContent = byId('start-at').value ? 'Schedule audiobook' : 'Generate audiobook';
  const note = !options.ffmpeg ? 'FFmpeg is required. Add it to PATH and restart the app.'
    : !book ? 'Import a book to begin.'
      : !active ? 'Use New cast version for another narration.'
        : count ? `${count} ${count === 1 ? 'chapter' : 'chapters'} selected for narration.`
          : 'Select at least one chapter.';
  byId('form-note').textContent = note;
  setMode();
}

function chapterRow(chapter) {
  const row = document.createElement('article');
  row.className = 'chapter';
  const line = document.createElement('div');
  line.className = 'chapter-line';
  const label = document.createElement('label');
  label.className = 'chapter-label';
  const check = document.createElement('input');
  check.type = 'checkbox';
  check.checked = selected.has(chapter.id);
  check.addEventListener('change', () => {
    if (check.checked) selected.add(chapter.id);
    else selected.delete(chapter.id);
    updateSelection();
  });
  const title = document.createElement('span');
  title.textContent = chapter.title;
  label.append(check, title);
  const count = document.createElement('small');
  count.textContent = `${chapter.words.toLocaleString()} words`;
  line.append(label, count);
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = 'Preview text';
  const preview = document.createElement('p');
  preview.textContent = chapter.preview;
  details.append(summary, preview);
  row.append(line, details);
  rows.set(chapter.id, { row, check, audio: null });
  return row;
}

function showBook(nextBook) {
  book = nextBook;
  castDraft = (book.cast || []).map(profile => ({ ...profile }));
  try {
    const draft = JSON.parse(localStorage.getItem('studio-cast:' + book.id));
    if (Array.isArray(draft) && book.status.state === 'ready') castDraft = draft;
  } catch {
    // Use the book's cast if the browser draft is unavailable.
  }
  renderCast();
  byId('cast-editor').open = Boolean(castDraft.length);
  const previous = byId('previous-version');
  previous.hidden = !book.previous;
  if (book.previous) previous.href = '/?book=' + book.previous;
  if (previewFor !== book.id) {
    byId('opening-preview').replaceChildren(Object.assign(document.createElement('h3'), { textContent: 'Chapter 1 opening preview' }));
  }
  selected = new Set(book.status.selected || book.chapters.map(chapter => chapter.id));
  rows = new Map();
  byId('book-title').textContent = book.title;
  const count = book.chapters.length;
  byId('book-detail').textContent = [book.author, `${count} ${count === 1 ? 'chapter' : 'chapters'}`].filter(Boolean).join(' · ');
  byId('chapters').replaceChildren(...book.chapters.map(chapterRow));
  byId('drop').hidden = true;
  byId('book').hidden = false;
  const language = options.languages[book.language.toLowerCase().split(/[-_]/)[0]];
  byId('language').value = language || 'Auto';
  localStorage.setItem('audiobook-studio-book', book.id);
  showStatus();
  schedulePoll();
}

function showStatus() {
  const { state, message, completed, total, finished, start_at, gpu_progress } = book.status;
  const url = `/api/books/${book.id}`;
  const card = byId('progress-card');
  card.hidden = state === 'ready';
  card.dataset.state = state;
  const amount = state === 'complete' ? 100 : total ? Math.min(99, Math.floor(completed / total * 100)) : 0;
  byId('progress').value = amount;
  byId('percent').textContent = `${amount}%`;
  const statusText = ['scheduled', 'external-scheduled'].includes(state) ? `Scheduled for ${new Date(start_at * 1000).toLocaleString()}`
    : [message, total ? `${completed} of ${total} clips` : ''].filter(Boolean).join(' · ');
  if (byId('status-message').textContent !== statusText) byId('status-message').textContent = statusText;
  byId('replace').hidden = ['running', 'external-running'].includes(state);
  byId('cast-version').hidden = !options.presets || !['complete', 'failed', 'external-failed'].includes(state);
  byId('cast-sample').disabled = loading || ['running', 'external-running'].includes(state);
  const gpuProgress = byId('gpu-progress');
  gpuProgress.hidden = !gpu_progress;
  if (gpu_progress) gpuProgress.textContent = `RTX 3060 ${gpu_progress.nvidia} clips · RX 9060 XT ${gpu_progress.amd} clips`;
  const opening = byId('opening-preview');
  opening.hidden = !book.audio_preview;
  if (book.audio_preview && previewFor !== book.id) {
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.preload = 'none';
    audio.src = `${url}/opening-preview.mp3`;
    audio.setAttribute('aria-label', 'Listen to the opening preview');
    opening.append(audio);
    addReader(opening, audio, `${url}/opening-preview`);
    previewFor = book.id;
  }
  byId('resume').hidden = state !== 'failed';
  byId('cancel-schedule').hidden = state !== 'scheduled';
  byId('downloads').hidden = state !== 'complete';
  byId('m4b').href = `${url}/audiobook.m4b`;
  byId('mp3').href = `${url}/chapters.zip`;
  const finishedChapters = new Set(finished);
  for (const [id, entry] of rows) {
    entry.check.disabled = state !== 'ready';
    if (!finishedChapters.has(id) || entry.audio) continue;
    const audio = document.createElement('audio');
    audio.controls = true;
    audio.preload = 'none';
    const chapterUrl = `${url}/chapter-${String(id).padStart(3, '0')}`;
    audio.src = `${chapterUrl}.mp3`;
    audio.setAttribute('aria-label', `Listen to chapter ${id}`);
    entry.row.append(audio);
    addReader(entry.row, audio, chapterUrl);
    entry.audio = audio;
  }
  updateSelection();
}

function addReader(row, audio, chapterUrl) {
  const controls = document.createElement('div');
  controls.className = 'reader-controls';
  const switcher = document.createElement('button');
  switcher.className = 'secondary';
  switcher.type = 'button';
  switcher.textContent = 'Read along';
  const download = document.createElement('a');
  download.className = 'text-button';
  download.href = `${chapterUrl}.mp3?download=1`;
  download.textContent = 'Download MP3';
  switcher.setAttribute('aria-haspopup', 'dialog');
  switcher.addEventListener('click', () => {
    const base = `/api/books/${book.id}`;
    const tracks = book.chapters.filter(chapter => book.status.finished.includes(chapter.id)).map(chapter => ({
      title: chapter.title, url: `${base}/chapter-${String(chapter.id).padStart(3, '0')}`,
    }));
    if (book.audio_preview) tracks.unshift({ title: 'Opening preview', url: `${base}/opening-preview`, preview: true });
    openReadingRoom(tracks, chapterUrl, audio);
  });
  controls.append(switcher, download);
  row.append(controls);
}

const reading = {
  dialog: byId('reading-room'), audio: byId('reading-audio'), text: byId('reading-text'),
  tracks: [], pages: [], cues: [], passages: new Map(), index: 0, page: 0,
  requestNumber: 0, active: null, word: null, sleep: 0, refresh: 0, frame: 0,
};

function openReadingRoom(tracks, url, original) {
  document.querySelectorAll('audio').forEach(audio => audio.pause());
  reading.tracks = tracks;
  reading.durations = null;
  reading.original = original;
  reading.originalUrl = url;
  reading.cast = new Map((book.cast || []).map(profile => [profile.id, profile]));
  byId('reading-book').textContent = book.title;
  byId('reading-chapter').replaceChildren(...tracks.map((track, index) => new Option(track.title, index)));
  reading.dialog.showModal();
  loadReadingTrack(Math.max(0, tracks.findIndex(track => track.url === url)), original.currentTime);
  Promise.all(tracks.map(track => track.preview ? 0 : request(`${track.url}.json`).then(cues => cues.at(-1)?.end_ms || 0)))
    .then(durations => {
      if (reading.tracks !== tracks) return;
      reading.durations = durations;
      updateReadingRemaining();
    }).catch(() => {});
}

async function loadReadingTrack(index, initial = 0) {
  const track = reading.tracks[index];
  const requestNumber = ++reading.requestNumber;
  clearTimeout(reading.refresh);
  reading.index = index;
  reading.audio.pause();
  reading.audio.src = `${track.url}.mp3`;
  reading.audio.currentTime = initial;
  reading.cues = [];
  reading.pages = [];
  reading.passages.clear();
  reading.text.textContent = 'Loading text…';
  byId('reading-title').textContent = track.title;
  byId('reading-chapter').value = String(index);
  byId('reading-jump').disabled = localStorage.getItem(`studio-bookmark:${track.url}`) === null;
  byId('reading-sync').textContent = '';
  showReadingCharacter(null);
  updateReaderPages();
  updateReadingRemaining();
  try {
    const cues = await request(`${track.url}.json`);
    if (requestNumber !== reading.requestNumber || !reading.dialog.open) return;
    applyReadingCues(cues, 0);
    refreshReadingCues(track, requestNumber);
  } catch (error) {
    if (requestNumber === reading.requestNumber) reading.text.textContent = error.message;
  }
}

function applyReadingCues(cues, page) {
    reading.cues = cues;
    reading.pages = [];
    const wordCues = cues.filter(cue => cue.words?.length).length;
    byId('reading-sync').textContent = wordCues ? 'Word highlighting · matched words' : 'Passage highlighting';
    let pageSize = 0;
    for (const [index, cue] of cues.entries()) {
      if (!reading.pages.length || pageSize > 950) {
        reading.pages.push([]);
        pageSize = 0;
      }
      cue.page = reading.pages.length - 1;
      reading.pages[cue.page].push(index);
      pageSize += cue.text.length;
    }
    if (!reading.pages.length) {
      reading.text.textContent = 'There is no transcript for this track.';
      return;
    }
    renderReadingPage(Math.min(page, reading.pages.length - 1));
    highlightReading();
}

function refreshReadingCues(track, requestNumber) {
  const processed = reading.cues.filter(cue => Array.isArray(cue.words)).length;
  if (processed === reading.cues.length) return;
  reading.refresh = setTimeout(async () => {
    if (!reading.dialog.open || requestNumber !== reading.requestNumber) return;
    try {
      const cues = await request(`${track.url}.json`);
      if (!reading.dialog.open || requestNumber !== reading.requestNumber) return;
      if (cues.filter(cue => Array.isArray(cue.words)).length !== processed) applyReadingCues(cues, reading.page);
    } catch {
      // Keep the existing transcript available while timing data is being written.
    }
    if (reading.dialog.open && requestNumber === reading.requestNumber) refreshReadingCues(track, requestNumber);
  }, 15000);
}

function updateReadingRemaining() {
  const label = byId('reading-remaining');
  label.hidden = !reading.durations || reading.tracks[reading.index]?.preview;
  if (label.hidden) return;
  const later = reading.durations.slice(reading.index + 1).reduce((total, duration) => total + duration / 1000, 0);
  const current = Number.isFinite(reading.audio.duration) ? reading.audio.duration : reading.durations[reading.index] / 1000;
  const minutes = Math.max(0, Math.ceil((later + current - reading.audio.currentTime) / 60));
  const hours = Math.floor(minutes / 60);
  label.textContent = `${hours ? `${hours} h ` : ''}${minutes % 60} min of audio left`;
}

function updateReaderPages() {
  const { page, pages } = reading;
  byId('reading-page').textContent = pages.length ? `Page ${page + 1} of ${pages.length}` : '';
  byId('reading-previous').disabled = !pages.length || page === 0;
  byId('reading-next').disabled = !pages.length || page >= pages.length - 1;
}

function renderReadingPage(page) {
  if (!reading.pages[page]) return;
  reading.page = page;
  reading.active = reading.word = null;
  reading.passages.clear();
  const spread = document.createElement('div');
  spread.className = 'reading-spread';
  for (const index of reading.pages[page]) {
    const cue = reading.cues[index];
    const passage = document.createElement('p');
    passage.tabIndex = 0;
    const words = [];
    let position = 0;
    for (const [start, end, from, to] of cue.words || []) {
      const word = document.createElement('span');
      word.textContent = cue.text.slice(start, end);
      passage.append(cue.text.slice(position, start), word);
      words.push({ word, from, to });
      word.dataset.time = from;
      position = end;
    }
    passage.append(cue.text.slice(position));
    passage.addEventListener('click', event => {
      if (getSelection()?.toString()) return;
      seekReading(Number(event.target.dataset.time ?? cue.start_ms));
    });
    passage.addEventListener('keydown', event => {
      if (event.key === 'Enter') seekReading(cue.start_ms);
    });
    spread.append(passage);
    reading.passages.set(index, { passage, words });
  }
  reading.text.replaceChildren(spread);
  reading.text.scrollTop = 0;
  updateReaderPages();
}

function seekReading(milliseconds) {
  reading.audio.currentTime = Math.max(0, milliseconds / 1000);
  reading.audio.play().catch(error => { byId('reading-sync').textContent = error.message; });
  highlightReading();
}

function showReadingCharacter(profile) {
  if (reading.character === profile) return;
  reading.character = profile;
  const badge = byId('reading-character');
  badge.hidden = !profile;
  if (profile) badge.replaceChildren(characterPortrait(profile), document.createTextNode(profile.name));
}

function highlightReading() {
  if (!reading.dialog.open || !reading.cues.length) return;
  const now = reading.audio.currentTime * 1000;
  let lo = 0;
  let hi = reading.cues.length;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (reading.cues[mid].start_ms <= now) lo = mid + 1;
    else hi = mid;
  }
  const index = lo - 1;
  const cue = reading.cues[index];
  const speaking = cue && now < cue.end_ms;
  showReadingCharacter(speaking ? reading.cast.get(cue.character) || null : null);
  const follow = byId('reading-follow').checked;
  if (cue && follow && reading.page !== cue.page) renderReadingPage(cue.page);
  const entry = speaking ? reading.passages.get(index) : null;
  const active = entry?.passage;
  const word = entry?.words.find(item => now >= item.from && now < item.to)?.word;
  if (active !== reading.active) {
    reading.active?.classList.remove('spoken-passage');
    active?.classList.add('spoken-passage');
    if (follow && active) active.scrollIntoView({ block: 'nearest' });
    reading.active = active;
  }
  if (word !== reading.word) {
    reading.word?.classList.remove('spoken-word');
    word?.classList.add('spoken-word');
    reading.word = word;
  }
}

byId('reading-close').addEventListener('click', () => reading.dialog.close());
reading.dialog.addEventListener('close', () => {
  if (reading.tracks[reading.index]?.url === reading.originalUrl) reading.original.currentTime = reading.audio.currentTime;
  reading.audio.pause();
  reading.audio.removeAttribute('src');
  reading.audio.load();
  clearTimeout(reading.sleep);
  clearTimeout(reading.refresh);
  byId('reading-sleep').value = '0';
});
reading.audio.addEventListener('timeupdate', () => {
  highlightReading();
  updateReadingRemaining();
});
reading.audio.addEventListener('loadedmetadata', updateReadingRemaining);
reading.audio.addEventListener('seeked', highlightReading);
reading.audio.addEventListener('play', () => {
  cancelAnimationFrame(reading.frame);
  function tick() {
    if (reading.audio.paused || !reading.dialog.open) return;
    highlightReading();
    reading.frame = requestAnimationFrame(tick);
  }
  reading.frame = requestAnimationFrame(tick);
});
byId('reading-follow').addEventListener('change', highlightReading);
byId('reading-chapter').addEventListener('change', event => loadReadingTrack(Number(event.target.value)));
for (const [direction, button] of [[-1, 'reading-previous'], [1, 'reading-next']]) {
  byId(button).addEventListener('click', () => {
    byId('reading-follow').checked = false;
    renderReadingPage(reading.page + direction);
    highlightReading();
  });
}
for (const [seconds, button] of [[-15, 'reading-back'], [30, 'reading-forward']]) {
  byId(button).addEventListener('click', () => {
    if (Number.isFinite(reading.audio.duration)) {
      reading.audio.currentTime = Math.max(0, Math.min(reading.audio.duration, reading.audio.currentTime + seconds));
    }
  });
}
byId('reading-speed').addEventListener('change', event => {
  reading.audio.defaultPlaybackRate = reading.audio.playbackRate = Number(event.target.value);
});
byId('reading-sleep').addEventListener('change', event => {
  clearTimeout(reading.sleep);
  const delay = Number(event.target.value) * 60000;
  if (delay) reading.sleep = setTimeout(() => {
    reading.audio.pause();
    byId('reading-sleep').value = '0';
  }, delay);
});
byId('reading-save').addEventListener('click', () => {
  localStorage.setItem(`studio-bookmark:${reading.tracks[reading.index].url}`, reading.audio.currentTime);
  byId('reading-jump').disabled = false;
});
byId('reading-jump').addEventListener('click', () => {
  const mark = localStorage.getItem(`studio-bookmark:${reading.tracks[reading.index].url}`);
  if (mark !== null) reading.audio.currentTime = Number(mark);
});

function schedulePoll() {
  clearTimeout(poll);
  const state = book?.status.state;
  if (!['running', 'scheduled', 'external-running', 'external-scheduled', 'external-failed'].includes(state)) return;
  const id = book.id;
  poll = setTimeout(async () => {
    try {
      const result = await request(`/api/books/${id}`);
      if (book.id !== id) return;
      book.status = result.status;
      book.cast = result.cast;
      book.audio_preview = result.audio_preview;
      showStatus();
      showError();
    } catch (error) {
      showError(error.message);
    }
    schedulePoll();
  }, state === 'external-failed' ? 5000 : 1800);
}

async function importBook(file) {
  if (!file || loading || book?.status.state === 'running') return;
  loading = true;
  showError();
  byId('upload-label').textContent = 'Reading book…';
  const form = new FormData();
  form.append('epub', file);
  try {
    const imported = await request('/api/books', form);
    byId('start-at').value = '';
    showBook(imported);
  } catch (error) {
    showError(error.message);
  } finally {
    byId('upload-label').textContent = 'Choose an EPUB or PDF';
    byId('epub').value = '';
    loading = false;
    updateSelection();
  }
}

async function convert(resume) {
  if (!book || loading) return;
  showError();
  loading = true;
  byId('resume').disabled = true;
  updateSelection();
  const form = new FormData();
  if (!resume) {
    const mode = byId('mode').value;
    const settings = {
      mode, speaker: byId('speaker').value, language: byId('language').value, model: byId('model').value,
      style: mode === 'design' ? byId('voice-style').value : '', transcript: byId('transcript').value,
      chunk_size: byId('chunk-size').valueAsNumber, chapters: [...selected],
    };
    if (mode === 'custom') settings.cast = castDraft;
    const time = byId('start-at').value;
    if (time) settings.start_at = Math.floor(new Date(time).getTime() / 1000);
    form.append('settings', JSON.stringify(settings));
    const reference = byId('reference').files[0];
    const intro = byId('intro-audio').files[0];
    if (mode === 'clone' && reference) form.append('reference', reference);
    if (intro) form.append('intro', intro);
  }
  try {
    const result = await request(`/api/books/${book.id}/${resume ? 'resume' : 'start'}`, form);
    book.status = result.status;
    book.cast = result.cast;
    showStatus();
    schedulePoll();
  } catch (error) {
    showError(error.message);
  } finally {
    loading = false;
    byId('resume').disabled = false;
    updateSelection();
  }
}

async function openCastBook(url) {
  if (loading) return;
  loading = true;
  byId('cast-sample').disabled = byId('cast-version').disabled = true;
  showError();
  try {
    const form = new FormData();
    form.append('create', '1');
    const next = await request(url, form);
    byId('mode').value = 'custom';
    byId('start-at').value = '';
    showBook(next);
    history.replaceState(null, '', '/?book=' + next.id);
    byId('cast-editor').open = true;
    byId('cast-editor').querySelector('summary').focus();
  } catch (error) {
    showError(error.message);
  } finally {
    loading = false;
    byId('cast-version').disabled = false;
    if (book) showStatus();
    else byId('cast-sample').disabled = false;
  }
}

byId('cast-sample').addEventListener('click', () => openCastBook('/api/books/cast-sample'));
byId('cast-version').addEventListener('click', () => openCastBook('/api/books/' + book.id + '/new-version'));
byId('cast-add').addEventListener('click', () => addCharacter({ name: '', speaker: byId('speaker').value }));
byId('epub').addEventListener('change', event => importBook(event.target.files[0]));
byId('replace').addEventListener('click', () => byId('epub').click());
byId('drop').addEventListener('dragover', event => {
  event.preventDefault();
  byId('drop').classList.add('drag');
});
byId('drop').addEventListener('dragleave', () => byId('drop').classList.remove('drag'));
byId('drop').addEventListener('drop', event => {
  event.preventDefault();
  byId('drop').classList.remove('drag');
  importBook(event.dataTransfer.files[0]);
});
byId('toggle-all').addEventListener('click', () => {
  selected = selected.size === book.chapters.length ? new Set() : new Set(rows.keys());
  for (const [id, entry] of rows) entry.check.checked = selected.has(id);
  updateSelection();
});
byId('mode').addEventListener('change', setMode);
byId('settings').addEventListener('submit', event => {
  event.preventDefault();
  convert(false);
});
byId('resume').addEventListener('click', () => convert(true));
byId('start-at').addEventListener('input', updateSelection);
byId('cancel-schedule').addEventListener('click', async () => {
  if (book?.status.state !== 'scheduled') return;
  try {
    const updated = await request(`/api/books/${book.id}/cancel-schedule`, new FormData());
    book.status = updated.status;
    byId('start-at').value = '';
    showStatus();
    schedulePoll();
  } catch (error) {
    showError(error.message);
  }
});

function renderPairing(status) {
  byId('new-invite').disabled = status.state === 'connecting' || Boolean(status.pending);
  byId('new-code').disabled = byId('new-invite').disabled;
  byId('new-invite').textContent = status.invite ? 'Create a new link' : 'Create pairing link';
  const info = byId('pair-status');
  const nearby = status.nearby;
  const message = status.pending ? `${status.pending} is asking to pair.`
    : nearby.code ? `Code expires in ${nearby.ttl} seconds. In the Android app, choose Find nearby PC.`
      : status.invite ? `Link expires in ${status.ttl} seconds.`
        : status.state === 'connecting' ? 'Connecting to Tailcat…' : nearby.message || status.message;
  info.textContent = message || '';
  info.hidden = !message;
  byId('nearby-code').hidden = !nearby.code || Boolean(status.pending);
  byId('nearby-code').textContent = nearby.code;
  byId('pair-link-label').hidden = !status.invite || Boolean(status.pending);
  if (byId('pair-link').value !== status.invite) byId('pair-link').value = status.invite;
  byId('pending-pair').hidden = !status.pending;
  const devices = byId('paired-devices');
  const signature = JSON.stringify(status.peers);
  if (devices.dataset.peers === signature) return;
  devices.dataset.peers = signature;
  devices.replaceChildren(...status.peers.map(peer => {
    const line = document.createElement('div');
    line.className = 'paired-device';
    const name = document.createElement('span');
    name.textContent = peer.name;
    const revoke = document.createElement('button');
    revoke.className = 'text-button';
    revoke.type = 'button';
    revoke.textContent = 'Revoke';
    revoke.addEventListener('click', () => pairAction('revoke', peer.id));
    line.append(name, revoke);
    return line;
  }));
}

async function pairAction(action, peer = '') {
  const form = new FormData();
  form.append('action', action);
  if (peer) form.append('peer', peer);
  try {
    renderPairing(await request('/api/pairing', form));
  } catch (error) {
    showError(error.message);
  }
}

async function pollPairing() {
  try {
    renderPairing(await request('/api/pairing'));
  } catch (error) {
    const info = byId('pair-status');
    info.textContent = error.message;
    info.hidden = false;
  } finally {
    setTimeout(pollPairing, 1500);
  }
}

let inboxSnapshot = '';
async function pollInbox() {
  try {
    const { books } = await request('/api/inbox');
    const snapshot = JSON.stringify(books);
    if (snapshot === inboxSnapshot) return;
    inboxSnapshot = snapshot;
    byId('device-inbox').hidden = !books.length;
    byId('inbox-books').replaceChildren(...books.map(item => {
      const row = document.createElement('li');
      const link = document.createElement('a');
      link.className = 'text-button';
      link.href = '/?book=' + encodeURIComponent(item.id);
      link.textContent = item.title;
      row.append(link);
      return row;
    }));
  } catch {
    // Retry when the desktop service becomes available.
  } finally {
    setTimeout(pollInbox, 5000);
  }
}

async function initialize() {
  try {
    Object.assign(options, await request('/api/options'));
    byId('cast-sample').hidden = !options.presets?.length;
    byId('speaker').replaceChildren(...options.speakers.map(name => new Option(name)));
    byId('language').replaceChildren(...['Auto', ...Object.values(options.languages)].map(name => new Option(name)));
    setMode();
    if (options.pairing) {
      byId('pairing').hidden = false;
      byId('new-invite').addEventListener('click', () => pairAction('invite'));
      byId('new-code').addEventListener('click', () => pairAction('nearby'));
      byId('accept-pair').addEventListener('click', () => pairAction('accept'));
      byId('decline-pair').addEventListener('click', () => pairAction('decline'));
      byId('pair-link').addEventListener('click', event => event.target.select());
      pollPairing();
    }
    pollInbox();
    const id = new URLSearchParams(location.search).get('book') || localStorage.getItem('audiobook-studio-book');
    if (id && !book) showBook(await request(`/api/books/${id}`));
  } catch (error) {
    showError(error.message);
  }
  updateSelection();
}

initialize();
