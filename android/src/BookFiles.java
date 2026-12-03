package studio.audiobook.reader;

import android.content.Context;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;
import java.util.Locale;
import java.util.UUID;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

final class BookFiles {
    private static final long MAX_BYTES = 8L * 1024 * 1024 * 1024;
    private static final long MAX_MANIFEST_BYTES = 24L * 1024 * 1024;
    private static final long MAX_UPLOAD_BYTES = 64L * 1024 * 1024;

    static File library(Context context) {
        File library = new File(context.getFilesDir(), "library");
        library.mkdirs();
        return library;
    }

    static JSONObject manifest(File directory) throws Exception {
        File file = new File(directory, "manifest.json");
        if (file.length() > MAX_MANIFEST_BYTES) throw new IOException("The book manifest is too large.");
        return new JSONObject(new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
    }

    static File importDocument(Context context, Uri uri) throws Exception {
        try (InputStream input = context.getContentResolver().openInputStream(uri)) {
            if (input == null) throw new IOException("Could not open this file.");
            return unpack(context, input, UUID.randomUUID().toString());
        }
    }

    static File download(Context context, String address, String code, String id) throws Exception {
        if (!id.matches("[0-9a-f]{32}")) throw new IOException("Invalid book ID.");
        File existing = new File(library(context), "pc-" + id);
        if (existing.isDirectory()) {
            sync(existing, address, code);
            return existing;
        }
        HttpURLConnection connection = Tailcat.open(address, "/library/" + id + "/chapters.zip", code, null);
        File downloaded;
        try {
            if (connection.getResponseCode() != 200) throw new IOException("This book is unavailable from the PC.");
            try (InputStream input = connection.getInputStream()) {
                downloaded = unpack(context, input, existing.getName());
            }
        } finally {
            connection.disconnect();
        }
        try {
            sync(downloaded, address, code);
        } catch (Exception ignored) {
            // The downloaded ZIP is usable offline even if the metadata request fails.
        }
        return downloaded;
    }

    static boolean sync(File directory, String address, String code) throws Exception {
        String name = directory.getName();
        if (!name.matches("pc-[0-9a-f]{32}")) throw new IOException("Download the book from the PC library to enable syncing.");
        JSONObject updated = Tailcat.getJson(address, "/library/" + name.substring(3) + "/manifest.json", code, null, true);
        if (updated == null) return false;
        JSONObject current = manifest(directory);
        JSONArray before = current.getJSONArray("chapters");
        JSONArray after = updated.getJSONArray("chapters");
        if (before.length() != after.length() || !current.getString("title").equals(updated.getString("title")))
            throw new IOException("The PC book differs from the local copy.");
        for (int i = 0; i < before.length(); i++) {
            if (!before.getJSONObject(i).getString("audio").equals(after.getJSONObject(i).getString("audio")))
                throw new IOException("The PC chapter list differs from the local copy.");
        }
        validate(directory, updated);
        File temporary = new File(directory, ".manifest.tmp");
        try {
            Files.write(temporary.toPath(), updated.toString().getBytes(StandardCharsets.UTF_8));
            Files.move(temporary.toPath(), new File(directory, "manifest.json").toPath(),
                    StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING);
        } finally {
            Files.deleteIfExists(temporary.toPath());
        }
        return true;
    }

    static String sendDocument(Context context, Uri uri, String address, String code) throws Exception {
        String name = "";
        try (Cursor cursor = context.getContentResolver().query(uri, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (cursor != null && cursor.moveToFirst() && !cursor.isNull(0)) name = cursor.getString(0);
        }
        String lower = name.toLowerCase(Locale.ROOT);
        String media = lower.endsWith(".pdf") ? "application/pdf"
                : lower.endsWith(".epub") ? "application/epub+zip" : null;
        if (media == null) throw new IOException("Choose an EPUB or PDF file.");
        File temporary = File.createTempFile("send-book-", ".tmp", context.getCacheDir());
        try {
            try (InputStream input = context.getContentResolver().openInputStream(uri);
                 FileOutputStream staged = new FileOutputStream(temporary)) {
                if (input == null) throw new IOException("Could not open this document.");
                copy(input, staged, MAX_UPLOAD_BYTES);
            }
            if (temporary.length() == 0) throw new IOException("The document is empty.");
            HttpURLConnection connection = Tailcat.open(address, "/inbox", code, null);
            try {
                connection.setRequestMethod("POST");
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", media);
                connection.setRequestProperty("X-Book-Name", URLEncoder.encode(name, "UTF-8").replace("+", "%20"));
                connection.setFixedLengthStreamingMode(temporary.length());
                connection.setReadTimeout(120000);
                try (InputStream input = Files.newInputStream(temporary.toPath());
                     java.io.OutputStream output = connection.getOutputStream()) {
                    copy(input, output, MAX_UPLOAD_BYTES);
                }
                int response = connection.getResponseCode();
                if (response == 404) throw new IOException("Update the PC Studio to receive documents.");
                if (response != 201) {
                    InputStream error = connection.getErrorStream();
                    throw new IOException(error == null ? "The PC could not accept this document."
                            : Tailcat.readJson(error, 65536).optString("error", "The PC could not accept this document."));
                }
                return Tailcat.readJson(connection.getInputStream(), 2 * 1024 * 1024).getString("title");
            } finally {
                connection.disconnect();
            }
        } finally {
            Files.deleteIfExists(temporary.toPath());
        }
    }

    private static void copy(InputStream input, java.io.OutputStream output, long limit) throws IOException {
        byte[] buffer = new byte[65536];
        long total = 0;
        int count;
        while ((count = input.read(buffer)) != -1) {
            total += count;
            if (total > limit) throw new IOException("Choose a document no larger than 64 MB.");
            output.write(buffer, 0, count);
        }
    }

    static JSONArray listRemote(String address, String code) throws Exception {
        return Tailcat.getJson(address, "/library", code, null).getJSONArray("books");
    }

    private static File unpack(Context context, InputStream source, String id) throws Exception {
        File library = library(context);
        File pending = new File(library, "." + UUID.randomUUID());
        if (!pending.mkdir()) throw new IOException("Could not prepare space for the book.");
        boolean complete = false;
        try {
            try (ZipInputStream zip = new ZipInputStream(source)) {
                ZipEntry entry;
                byte[] buffer = new byte[65536];
                long written = 0;
                while ((entry = zip.getNextEntry()) != null) {
                    String name = entry.getName();
                    boolean isManifest = "manifest.json".equals(name);
                    if (entry.isDirectory() || (!isManifest && !name.matches("chapter-[0-9]{3,}\\.mp3"))) {
                        throw new IOException("Choose an unmodified read-along ZIP from Audiobook Studio.");
                    }
                    {
                        File file = new File(pending, name);
                        if (file.exists()) throw new IOException("The ZIP has duplicate entries.");
                        try (FileOutputStream output = new FileOutputStream(file)) {
                            long entrySize = 0;
                            int count;
                            while ((count = zip.read(buffer)) != -1) {
                                written += count;
                                entrySize += count;
                                if (written > MAX_BYTES || (isManifest && entrySize > MAX_MANIFEST_BYTES)) {
                                    throw new IOException("The book exceeds the import size limit.");
                                }
                                output.write(buffer, 0, count);
                            }
                        }
                    }
                    zip.closeEntry();
                }
            }
            if (!new File(pending, "manifest.json").isFile())
                throw new IOException("Choose a read-along ZIP exported by Audiobook Studio.");
            JSONObject manifest = manifest(pending);
            validate(pending, manifest);
            Files.write(new File(pending, "title.txt").toPath(), manifest.getString("title").getBytes(StandardCharsets.UTF_8));
            File destination = new File(library, id);
            if (!pending.renameTo(destination)) throw new IOException("Could not save the book.");
            complete = true;
            return destination;
        } finally {
            if (!complete) {
                File[] contents = pending.listFiles();
                if (contents != null) for (File file : contents) file.delete();
                pending.delete();
            }
        }
    }

    private static void validate(File directory, JSONObject book) throws Exception {
        book.getString("title");
        JSONArray chapters = book.getJSONArray("chapters");
        if (book.getInt("version") != 1 || chapters.length() == 0) throw new IOException("Unsupported book format.");
        for (int index = 0; index < chapters.length(); index++) {
            JSONObject chapter = chapters.getJSONObject(index);
            String audio = chapter.getString("audio");
            chapter.getString("title");
            if (!audio.matches("chapter-[0-9]{3,}\\.mp3") || new File(directory, audio).length() == 0) {
                throw new IOException("The book is missing chapter audio.");
            }
            JSONArray cues = chapter.getJSONArray("cues");
            int previous = 0;
            for (int number = 0; number < cues.length(); number++) {
                JSONObject cue = cues.getJSONObject(number);
                int start = cue.getInt("start_ms");
                int end = cue.getInt("end_ms");
                if (start < previous || end <= start || cue.getString("text").isEmpty()) throw new IOException("Invalid read-along timings.");
                previous = end;
            }
        }
    }
}
