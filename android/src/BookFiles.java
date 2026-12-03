package studio.audiobook.reader;

import android.content.Context;
import android.net.Uri;
import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.UUID;
import java.util.zip.ZipEntry;
import java.util.zip.ZipInputStream;

final class BookFiles {
    private static final long MAX_BYTES = 8L * 1024 * 1024 * 1024;
    private static final long MAX_MANIFEST_BYTES = 24L * 1024 * 1024;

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
            return unpack(context, input);
        }
    }

    static File download(Context context, String address, String code, String id) throws Exception {
        if (!id.matches("[0-9a-f]{32}")) throw new IOException("Invalid book ID.");
        HttpURLConnection connection = Tailcat.open(address, "/library/" + id + "/chapters.zip", code, null);
        try {
            if (connection.getResponseCode() != 200) throw new IOException("This book is unavailable from the PC.");
            try (InputStream input = connection.getInputStream()) {
                return unpack(context, input);
            }
        } finally {
            connection.disconnect();
        }
    }

    static JSONArray listRemote(String address, String code) throws Exception {
        return Tailcat.getJson(address, "/library", code, null).getJSONArray("books");
    }

    private static File unpack(Context context, InputStream source) throws Exception {
        File library = library(context);
        String id = UUID.randomUUID().toString();
        File pending = new File(library, "." + id);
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
            validate(pending);
            JSONObject manifest = manifest(pending);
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

    private static void validate(File directory) throws Exception {
        if (!new File(directory, "manifest.json").isFile()) throw new IOException("Choose a read-along ZIP exported by Audiobook Studio.");
        JSONObject book = manifest(directory);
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
