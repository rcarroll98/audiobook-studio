package studio.audiobook.reader;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.text.InputType;
import android.text.Spannable;
import android.text.SpannableStringBuilder;
import android.text.TextPaint;
import android.text.method.LinkMovementMethod;
import android.text.style.BackgroundColorSpan;
import android.text.style.ClickableSpan;
import android.util.Base64;
import android.view.View;
import android.widget.ArrayAdapter;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Spinner;
import android.widget.TextView;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.Arrays;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public final class ReaderActivity extends Activity {
    private static final int INK = 0xff172722;
    private static final int GREEN = 0xff0d503b;
    private static final int PAPER = 0xfff3f7f3;
    private static final int PICK_ZIP = 40;
    private static final int PICK_DOCUMENT = 41;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private SharedPreferences preferences;
    private LinearLayout page;
    private TextView status;
    private File currentBook;
    private JSONArray chapters;
    private int chapterIndex;
    private MediaPlayer player;
    private boolean ready;
    private boolean busy;
    private boolean seeking;
    private Spinner chapterPicker;
    private Button play;
    private SeekBar seekBar;
    private TextView time;
    private CheckBox follow;
    private TextView narration;
    private ScrollView textScroll;
    private Spannable transcript;
    private int[] starts, ends, firstCharacters, lastCharacters;
    private int highlighted = -1;
    private final BackgroundColorSpan highlight = new BackgroundColorSpan(0xffccead7);
    private final BackgroundColorSpan highlightEnd = new BackgroundColorSpan(0xffccead7);
    private final BackgroundColorSpan wordHighlight = new BackgroundColorSpan(0xfff6d37a);
    private final List<List<TimedWord>> words = new ArrayList<>();
    private final List<String> speakers = new ArrayList<>();
    private final Map<String, JSONObject> cast = new HashMap<>();
    private final Map<String, Bitmap> portraits = new HashMap<>();
    private LinearLayout speakerBadge;
    private ImageView portraitView;
    private TextView speakerName;
    private String activeSpeaker = "";
    private TimedWord activeWord;

    private static final class TimedWord {
        final int first, last, start, end;
        TimedWord(int first, int last, int start, int end) {
            this.first = first;
            this.last = last;
            this.start = start;
            this.end = end;
        }
    }

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        preferences = getSharedPreferences("reader", MODE_PRIVATE);
        getWindow().setStatusBarColor(GREEN);
        getWindow().setNavigationBarColor(GREEN);
        showLibrary();
    }

    private LinearLayout column() {
        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        return panel;
    }

    private void screen(String title) {
        page = column();
        page.setPadding(dp(18), dp(16), dp(18), dp(12));
        page.setBackgroundColor(PAPER);
        setContentView(page);
        page.addView(text(title, 26, true));
        status = text("", 15, false);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        status.setVisibility(View.GONE);
        page.addView(status);
    }

    private TextView text(String value, int size, boolean bold) {
        TextView view = new TextView(this);
        view.setTextColor(INK);
        view.setTextSize(size);
        view.setText(value);
        view.setPadding(0, dp(4), 0, dp(4));
        if (bold) view.setTypeface(android.graphics.Typeface.DEFAULT_BOLD);
        return view;
    }

    private Button button(String title, View.OnClickListener click) {
        Button button = new Button(this);
        button.setAllCaps(false);
        button.setText(title);
        button.setTextColor(GREEN);
        button.setOnClickListener(click);
        return button;
    }

    private int dp(int value) { return Math.round(value * getResources().getDisplayMetrics().density); }

    private void message(String value) {
        status.setText(value);
        status.setVisibility(value.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void showLibrary() {
        rememberPosition();
        releasePlayer();
        currentBook = null;
        screen("Audiobook Studio");
        page.addView(button("Import read-along ZIP", view -> {
            if (busy) return;
            Intent document = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*");
            startActivityForResult(document, PICK_ZIP);
        }));
        page.addView(button("Pair with your PC", view -> pairingDialog()));
        if (!preferences.getString("token", "").isEmpty()) {
            page.addView(button("Browse PC library", view -> browseRemote()));
            page.addView(button("Send EPUB or PDF to PC", view -> {
                if (busy) return;
                Intent document = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                        .setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES, new String[]{"application/epub+zip", "application/pdf"});
                startActivityForResult(document, PICK_DOCUMENT);
            }));
        }
        page.addView(text("On this device", 19, true));
        ScrollView scroll = new ScrollView(this);
        LinearLayout listing = column();
        scroll.addView(listing);
        page.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        File[] files = BookFiles.library(this).listFiles(file -> file.isDirectory() && !file.getName().startsWith("."));
        if (files == null || files.length == 0) {
            listing.addView(text("Import a ZIP from Audiobook Studio or download a book from your paired PC.", 16, false));
            return;
        }
        Arrays.sort(files, (a, b) -> Long.compare(b.lastModified(), a.lastModified()));
        for (File book : files) {
            try {
                String title = new String(Files.readAllBytes(new File(book, "title.txt").toPath()), StandardCharsets.UTF_8);
                listing.addView(button(title, view -> open(book)));
            } catch (IOException ignored) {
                // Only complete imports are listed.
            }
        }
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (request == PICK_ZIP && result == RESULT_OK && data != null && data.getData() != null) {
            background("Importing book…", () -> BookFiles.importDocument(this, data.getData()), this::open);
        }
        if (request == PICK_DOCUMENT && result == RESULT_OK && data != null && data.getData() != null) {
            String address = preferences.getString("address", "");
            String token = preferences.getString("token", "");
            background("Sending book to your PC…", () -> BookFiles.sendDocument(this, data.getData(), address, token),
                    title -> message("Sent “" + title + "”. Open it under Sent from Android in the PC Studio."));
        }
    }

    private void pairingDialog() {
        if (busy) return;
        new AlertDialog.Builder(this).setTitle("Pair with your PC")
                .setItems(new String[]{"Find nearby PC with six-digit code", "Paste a Tailcat pairing link"}, (dialog, index) -> {
                    if (index == 0) findNearby();
                    else enterTailcatLink();
                }).setNegativeButton("Cancel", null).show();
    }

    private void findNearby() {
        background("Finding nearby PCs…", NearbyPairing::find, devices -> {
            if (devices.isEmpty()) {
                message("No PC found. Use the same Wi-Fi and show a six-digit code on the PC.");
                return;
            }
            String[] names = new String[devices.size()];
            for (int index = 0; index < names.length; index++) names[index] = devices.get(index).name;
            new AlertDialog.Builder(this).setTitle("Choose the PC displaying a code").setItems(names,
                    (dialog, index) -> enterNearbyCode(devices.get(index))).setNegativeButton("Cancel", null).show();
        });
    }

    private void enterNearbyCode(NearbyPairing.Device device) {
        EditText code = new EditText(this);
        code.setSingleLine(true);
        code.setInputType(InputType.TYPE_CLASS_NUMBER | InputType.TYPE_NUMBER_VARIATION_PASSWORD);
        code.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(6)});
        code.setHint("Six-digit code");
        new AlertDialog.Builder(this).setTitle("Pair with " + device.name).setView(code).setNegativeButton("Cancel", null)
                .setPositiveButton("Request pairing", (dialog, which) -> {
                    String value = code.getText().toString();
                    background("Check the PC and approve this Android device…", () -> NearbyPairing.pair(device, value, deviceName()),
                            result -> finishPairing(result.optString("address"), result.optString("token")));
                }).show();
    }

    private void enterTailcatLink() {
        EditText link = new EditText(this);
        link.setSingleLine(true);
        link.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        link.setHint("Paste the pairing link");
        new AlertDialog.Builder(this).setTitle("Pair over Tailcat")
                .setMessage("Create a pairing link in Audiobook Studio on your PC, paste it here, then approve this device on the PC.")
                .setView(link).setNegativeButton("Cancel", null)
                .setPositiveButton("Request pairing", (dialog, which) -> startPairing(link.getText().toString().trim())).show();
    }

    private static String deviceName() {
        String name = android.os.Build.MODEL;
        return name == null || name.trim().isEmpty() ? "Android reader" : name.substring(0, Math.min(name.length(), 80));
    }

    private void startPairing(String link) {
        final String prefix = "audiobookstudio://pair/v1#";
        if (!link.startsWith(prefix)) { message("Paste a pairing link from Audiobook Studio."); return; }
        String[] parts = link.substring(prefix.length()).split("\\.", -1);
        if (parts.length != 2 || !parts[0].matches("tc[A-Za-z0-9_-]{38,2046}") || !parts[1].matches("[A-Za-z0-9_-]{32}")) {
            message("This pairing link is invalid.");
            return;
        }
        String address = parts[0];
        background("Connecting over Tailcat. Approve this device on your PC…", () -> {
            String challenge = Tailcat.challenge();
            JSONObject hello = new JSONObject().put("name", deviceName()).put("code", parts[1]).put("challenge", challenge);
            Tailcat.getJson(address, "/pair", null, hello);
            JSONObject query = new JSONObject().put("challenge", challenge);
            long expires = SystemClock.elapsedRealtime() + 120_000;
            while (SystemClock.elapsedRealtime() < expires) {
                JSONObject result = Tailcat.getJson(address, "/pair/result", null, query);
                if ("accepted".equals(result.getString("state"))) return result.getString("token");
                Thread.sleep(1800);
            }
            throw new IOException("The pairing request expired. Create a new link on the PC.");
        }, token -> finishPairing(address, token));
    }

    private void finishPairing(String address, String token) {
        preferences.edit().putString("address", address).putString("token", token).apply();
        showLibrary();
        message("Paired. Browse the PC library to download a book.");
    }

    private void browseRemote() {
        String address = preferences.getString("address", "");
        String token = preferences.getString("token", "");
        background("Connecting to the PC library…", () -> BookFiles.listRemote(address, token), books -> {
            if (books.length() == 0) { message("The PC has no finished audiobooks yet."); return; }
            String[] titles = new String[books.length()];
            for (int index = 0; index < titles.length; index++) titles[index] = books.optJSONObject(index).optString("title");
            new AlertDialog.Builder(this).setTitle("Download or sync from PC").setItems(titles, (dialog, index) -> {
                String id = books.optJSONObject(index).optString("id");
                background("Syncing book from your PC…", () -> BookFiles.download(this, address, token, id), this::open);
            }).setNegativeButton("Cancel", null).show();
        });
    }

    private interface Task<T> { T run() throws Exception; }
    private interface Success<T> { void accept(T result); }

    private <T> void background(String label, Task<T> task, Success<T> success) {
        if (busy) return;
        busy = true;
        message(label);
        worker.execute(() -> {
            try {
                T result = task.run();
                runOnUiThread(() -> {
                    if (isDestroyed()) return;
                    busy = false;
                    message("");
                    success.accept(result);
                });
            } catch (Exception | LinkageError error) {
                runOnUiThread(() -> {
                    if (isDestroyed()) return;
                    busy = false;
                    message(error instanceof LinkageError ? "This Android device cannot load the Tailcat runtime."
                            : (error.getMessage() == null ? "The operation failed." : error.getMessage()));
                });
            }
        });
    }

    private void open(File book) {
        background("Opening book…", () -> BookFiles.manifest(book), data -> showReader(book, data));
    }

    private void showReader(File book, JSONObject data) {
        rememberPosition();
        releasePlayer();
        currentBook = book;
        chapters = data.optJSONArray("chapters");
        screen(data.optString("title", "Audiobook"));
        page.addView(button("Back to library", view -> showLibrary()));
        String token = preferences.getString("token", "");
        if (book.getName().startsWith("pc-") && !token.isEmpty()) {
            page.addView(button("Sync read-along from PC", view -> {
                String address = preferences.getString("address", "");
                background("Syncing word timings and characters…", () -> {
                    if (!BookFiles.sync(book, address, token)) throw new IOException("Update the PC Studio to sync read-along details.");
                    return BookFiles.manifest(book);
                }, refreshed -> showReader(book, refreshed));
            }));
        }
        chapterPicker = new Spinner(this, Spinner.MODE_DROPDOWN);
        String[] titles = new String[chapters.length()];
        for (int index = 0; index < titles.length; index++) titles[index] = chapters.optJSONObject(index).optString("title");
        chapterPicker.setAdapter(new ArrayAdapter<>(this, android.R.layout.simple_spinner_dropdown_item, titles));
        chapterPicker.setContentDescription("Chapter");
        page.addView(chapterPicker);
        follow = new CheckBox(this);
        follow.setText("Follow the active passage");
        follow.setButtonTintList(ColorStateList.valueOf(GREEN));
        follow.setChecked(true);
        page.addView(follow);
        loadCast(data.optJSONArray("cast"));
        speakerBadge = new LinearLayout(this);
        speakerBadge.setGravity(android.view.Gravity.CENTER_VERTICAL);
        portraitView = new ImageView(this);
        portraitView.setScaleType(ImageView.ScaleType.CENTER_CROP);
        portraitView.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams portraitSize = new LinearLayout.LayoutParams(dp(38), dp(38));
        portraitSize.setMarginEnd(dp(10));
        speakerBadge.addView(portraitView, portraitSize);
        speakerName = text("", 16, true);
        speakerBadge.addView(speakerName);
        speakerBadge.setVisibility(View.GONE);
        page.addView(speakerBadge);
        textScroll = new ScrollView(this);
        narration = text("", 18, false);
        narration.setLineSpacing(dp(3), 1.15f);
        narration.setMovementMethod(LinkMovementMethod.getInstance());
        textScroll.addView(narration);
        page.addView(textScroll, new LinearLayout.LayoutParams(-1, 0, 1));
        seekBar = new SeekBar(this);
        seekBar.setContentDescription("Playback position");
        seekBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            public void onStartTrackingTouch(SeekBar view) { seeking = true; }
            public void onStopTrackingTouch(SeekBar view) { seeking = false; }
            public void onProgressChanged(SeekBar view, int progress, boolean fromUser) {
                if (fromUser && ready && player != null) player.seekTo(progress, MediaPlayer.SEEK_CLOSEST);
            }
        });
        page.addView(seekBar);
        time = text("", 14, false);
        page.addView(time);
        LinearLayout transport = new LinearLayout(this);
        transport.addView(button("Previous", view -> selectChapter(chapterIndex - 1)), new LinearLayout.LayoutParams(0, -2, 1));
        play = button("Play", view -> togglePlayback());
        transport.addView(play, new LinearLayout.LayoutParams(0, -2, 1));
        transport.addView(button("Next", view -> selectChapter(chapterIndex + 1)), new LinearLayout.LayoutParams(0, -2, 1));
        page.addView(transport);
        chapterIndex = Math.max(0, Math.min(titles.length - 1, preferences.getInt(book.getName() + ".chapter", 0)));
        chapterPicker.setSelection(chapterIndex);
        chapterPicker.setOnItemSelectedListener(new android.widget.AdapterView.OnItemSelectedListener() {
            public void onNothingSelected(android.widget.AdapterView<?> parent) { }
            public void onItemSelected(android.widget.AdapterView<?> parent, View view, int position, long id) {
                if (position == chapterIndex) return;
                rememberPosition();
                loadChapter(position, 0, false);
            }
        });
        loadChapter(chapterIndex, preferences.getInt(book.getName() + ".time", 0), false);
    }

    private void selectChapter(int index) {
        if (index >= 0 && index < chapters.length()) chapterPicker.setSelection(index);
    }

    private void loadChapter(int index, int position, boolean autoPlay) {
        releasePlayer();
        chapterIndex = index;
        JSONObject chapter = chapters.optJSONObject(index);
        JSONArray cues = chapter.optJSONArray("cues");
        showText(cues);
        seekBar.setProgress(0);
        play.setText("Play");
        play.setEnabled(false);
        try (FileInputStream input = new FileInputStream(new File(currentBook, chapter.optString("audio")))) {
            player = new MediaPlayer();
            player.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build());
            player.setDataSource(input.getFD());
            player.setOnPreparedListener(media -> {
                if (player != media) return;
                ready = true;
                seekBar.setMax(media.getDuration());
                if (position > 0 && position < media.getDuration()) media.seekTo(position, MediaPlayer.SEEK_CLOSEST);
                play.setEnabled(true);
                if (autoPlay) togglePlayback();
                tick.run();
            });
            player.setOnCompletionListener(media -> {
                if (player != media) return;
                if (chapterIndex + 1 < chapters.length()) {
                    chapterIndex += 1;
                    chapterPicker.setSelection(chapterIndex);
                    loadChapter(chapterIndex, 0, true);
                } else play.setText("Play");
            });
            player.setOnErrorListener((media, what, extra) -> {
                releasePlayer();
                message("Could not play this chapter.");
                return true;
            });
            player.prepareAsync();
        } catch (Exception error) {
            releasePlayer();
            message("Could not open chapter audio.");
        }
    }

    private void showText(JSONArray cues) {
        int size = cues.length();
        starts = new int[size];
        ends = new int[size];
        firstCharacters = new int[size];
        lastCharacters = new int[size];
        highlighted = -1;
        activeWord = null;
        words.clear();
        speakers.clear();
        showSpeaker("");
        SpannableStringBuilder builder = new SpannableStringBuilder();
        for (int index = 0; index < size; index++) {
            JSONObject cue = cues.optJSONObject(index);
            starts[index] = cue.optInt("start_ms");
            ends[index] = cue.optInt("end_ms");
            firstCharacters[index] = builder.length();
            builder.append(cue.optString("text"));
            lastCharacters[index] = builder.length();
            words.add(cueWords(cue.optJSONArray("words"), firstCharacters[index], lastCharacters[index], starts[index], ends[index]));
            speakers.add(cue.optString("character"));
            final int position = starts[index];
            builder.setSpan(new ClickableSpan() {
                @Override public void onClick(View view) {
                    if (!ready) return;
                    player.seekTo(position, MediaPlayer.SEEK_CLOSEST);
                    if (!player.isPlaying()) togglePlayback();
                }
                @Override public void updateDrawState(TextPaint paint) {
                    paint.setColor(INK);
                    paint.setUnderlineText(false);
                }
            }, firstCharacters[index], lastCharacters[index], Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
            builder.append("\n\n");
        }
        narration.setText(builder, TextView.BufferType.SPANNABLE);
        transcript = (Spannable) narration.getText();
        textScroll.scrollTo(0, 0);
    }

    private static List<TimedWord> cueWords(JSONArray source, int first, int last, int start, int end) {
        List<TimedWord> result = new ArrayList<>();
        if (source == null) return result;
        int previousEnd = start;
        int previousOffset = first;
        for (int i = 0; i < source.length(); i++) {
            JSONArray word = source.optJSONArray(i);
            if (word == null || word.length() != 4) continue;
            int from = word.optInt(0, -1), to = word.optInt(1, -1);
            int begin = word.optInt(2, -1), finish = word.optInt(3, -1);
            if (from < previousOffset - first || to <= from || to > last - first
                    || begin < previousEnd || finish <= begin || finish > end) continue;
            result.add(new TimedWord(first + from, first + to, begin, finish));
            previousEnd = finish;
            previousOffset = first + to;
        }
        return result;
    }

    private void loadCast(JSONArray source) {
        cast.clear();
        portraits.clear();
        activeSpeaker = "";
        if (source == null) return;
        for (int i = 0; i < Math.min(12, source.length()); i++) {
            JSONObject profile = source.optJSONObject(i);
            if (profile != null && !profile.optString("id").isEmpty() && !profile.optString("name").isEmpty()) {
                cast.put(profile.optString("id"), profile);
            }
        }
    }

    private Bitmap portrait(JSONObject profile) {
        String photo = profile.optString("photo");
        String prefix = "data:image/jpeg;base64,";
        if (photo.startsWith(prefix) && photo.length() <= 160000) {
            try {
                byte[] data = Base64.decode(photo.substring(prefix.length()), Base64.DEFAULT);
                BitmapFactory.Options limits = new BitmapFactory.Options();
                limits.inJustDecodeBounds = true;
                BitmapFactory.decodeByteArray(data, 0, data.length, limits);
                if (limits.outWidth > 0 && limits.outHeight > 0 && limits.outWidth <= 1024 && limits.outHeight <= 1024) {
                    return BitmapFactory.decodeByteArray(data, 0, data.length);
                }
            } catch (IllegalArgumentException ignored) {
                // Try the preset if the uploaded picture is unreadable.
            }
        }
        int index = Arrays.asList("alex", "maya", "sam", "nina").indexOf(profile.optString("portrait"));
        if (index < 0) return null;
        try (InputStream input = getAssets().open("cast-portraits.png")) {
            Bitmap sheet = BitmapFactory.decodeStream(input);
            if (sheet == null) return null;
            int width = sheet.getWidth() / 2, height = sheet.getHeight() / 2;
            return Bitmap.createBitmap(sheet, (index % 2) * width, (index / 2) * height, width, height);
        } catch (IOException ignored) {
            return null;
        }
    }

    private void showSpeaker(String id) {
        if (id.equals(activeSpeaker)) return;
        activeSpeaker = id;
        JSONObject profile = cast.get(id);
        speakerBadge.setVisibility(profile == null ? View.GONE : View.VISIBLE);
        if (profile == null) return;
        if (!portraits.containsKey(id)) portraits.put(id, portrait(profile));
        Bitmap image = portraits.get(id);
        portraitView.setImageBitmap(image);
        portraitView.setVisibility(image == null ? View.GONE : View.VISIBLE);
        speakerName.setText(profile.optString("name"));
    }

    private final Runnable tick = new Runnable() {
        @Override public void run() {
            if (!ready || player == null) return;
            int position = player.getCurrentPosition();
            if (!seeking) seekBar.setProgress(position);
            time.setText(clock(position) + " / " + clock(player.getDuration()));
            int cue = Arrays.binarySearch(starts, position);
            if (cue < 0) cue = -cue - 2;
            if (cue >= 0 && position >= ends[cue]) cue = -1;
            TimedWord current = null;
            if (cue >= 0) for (TimedWord word : words.get(cue)) {
                if (word.start > position) break;
                if (position < word.end) { current = word; break; }
            }
            if (cue != highlighted || current != activeWord) updateHighlight(cue, current);
            handler.postDelayed(this, player.isPlaying() ? 50 : 180);
        }
    };

    private void updateHighlight(int cue, TimedWord word) {
        boolean changedCue = cue != highlighted;
        highlighted = cue;
        activeWord = word;
        transcript.removeSpan(highlight);
        transcript.removeSpan(highlightEnd);
        transcript.removeSpan(wordHighlight);
        showSpeaker(cue < 0 ? "" : speakers.get(cue));
        if (cue < 0) return;
        int first = firstCharacters[cue], last = lastCharacters[cue];
        if (word == null) {
            transcript.setSpan(highlight, first, last, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
        } else {
            if (first < word.first) transcript.setSpan(highlight, first, word.first, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
            transcript.setSpan(wordHighlight, word.first, word.last, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
            if (word.last < last) transcript.setSpan(highlightEnd, word.last, last, Spannable.SPAN_EXCLUSIVE_EXCLUSIVE);
        }
        if (follow.isChecked() && narration.getLayout() != null) {
            android.text.Layout layout = narration.getLayout();
            int line = layout.getLineForOffset(word == null ? first : word.first);
            int top = layout.getLineTop(line), bottom = layout.getLineBottom(line);
            int scroll = textScroll.getScrollY(), height = textScroll.getHeight();
            if (changedCue || top < scroll || bottom > scroll + height) textScroll.smoothScrollTo(0, top - height / 3);
        }
    }

    private static String clock(int milliseconds) {
        int seconds = milliseconds / 1000;
        return String.format(Locale.ROOT, "%d:%02d", seconds / 60, seconds % 60);
    }

    private void togglePlayback() {
        if (!ready || player == null) return;
        if (player.isPlaying()) {
            player.pause();
            play.setText("Play");
            rememberPosition();
        } else {
            player.start();
            play.setText("Pause");
        }
    }

    private void releasePlayer() {
        handler.removeCallbacks(tick);
        ready = false;
        if (player != null) { player.release(); player = null; }
    }

    private void rememberPosition() {
        if (currentBook != null && ready && player != null) {
            preferences.edit().putInt(currentBook.getName() + ".chapter", chapterIndex)
                    .putInt(currentBook.getName() + ".time", player.getCurrentPosition()).apply();
        }
    }

    @Override protected void onPause() {
        if (ready && player.isPlaying()) togglePlayback();
        rememberPosition();
        super.onPause();
    }

    @Override protected void onDestroy() {
        releasePlayer();
        worker.shutdownNow();
        super.onDestroy();
    }

    @Override public void onBackPressed() {
        if (busy) return;
        if (currentBook != null) showLibrary();
        else super.onBackPressed();
    }
}
