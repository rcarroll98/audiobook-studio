package studio.audiobook.reader;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.InetAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.Proxy;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.Collections;

final class Tailcat {
    private static int handle;

    private static native String invoke(String request);

    private static JSONObject call(JSONObject data) throws Exception {
        data.put("handle", handle);
        String result = invoke(data.toString());
        if (result == null) throw new IOException("Tailcat did not respond.");
        JSONObject response = new JSONObject(result);
        if (response.has("error")) throw new IOException(response.getString("error"));
        return response;
    }

    private static JSONArray interfaces() throws Exception {
        JSONArray result = new JSONArray();
        for (NetworkInterface card : Collections.list(NetworkInterface.getNetworkInterfaces())) {
            if (!card.isUp()) continue;
            JSONArray addresses = new JSONArray();
            for (InterfaceAddress entry : card.getInterfaceAddresses()) {
                InetAddress address = entry.getAddress();
                if (address != null && entry.getNetworkPrefixLength() >= 0) {
                    addresses.put(address.getHostAddress().split("%", 2)[0] + "/" + entry.getNetworkPrefixLength());
                }
            }
            result.put(new JSONObject().put("name", card.getName()).put("index", card.getIndex())
                    .put("loopback", card.isLoopback()).put("addresses", addresses));
        }
        return result;
    }

    static synchronized HttpURLConnection open(String address, String path, String token, JSONObject payload) throws Exception {
        if (!address.matches("tc[A-Za-z0-9_-]{38,2046}")) throw new IOException("Invalid Tailcat link.");
        if (handle == 0) {
            System.loadLibrary("audiobook_tailcat_jni");
            handle = call(new JSONObject().put("op", "create")).getInt("handle");
        }
        int port = call(new JSONObject().put("op", "dial").put("address", address)
                .put("interfaces", interfaces().toString())).getInt("port");
        HttpURLConnection connection = (HttpURLConnection) new URL("http://127.0.0.1:" + port + path).openConnection(Proxy.NO_PROXY);
        connection.setRequestProperty("Connection", "close");
        connection.setInstanceFollowRedirects(false);
        connection.setConnectTimeout(5000);
        connection.setReadTimeout(30000);
        if (token != null) connection.setRequestProperty("Authorization", "Bearer " + token);
        if (payload != null) {
            byte[] body = payload.toString().getBytes(StandardCharsets.UTF_8);
            connection.setDoOutput(true);
            connection.setRequestMethod("POST");
            connection.setRequestProperty("Content-Type", "application/json");
            connection.setFixedLengthStreamingMode(body.length);
            try (java.io.OutputStream output = connection.getOutputStream()) {
                output.write(body);
            } catch (Exception error) {
                connection.disconnect();
                throw error;
            }
        }
        return connection;
    }

    static JSONObject getJson(String address, String path, String token, JSONObject payload) throws Exception {
        return getJson(address, path, token, payload, false);
    }

    static JSONObject getJson(String address, String path, String token, JSONObject payload, boolean optional) throws Exception {
        HttpURLConnection connection = open(address, path, token, payload);
        try {
            int status = connection.getResponseCode();
            if (optional && status == 404) return null;
            if (status != 200 && status != 202) {
                if (status == 401) throw new IOException("This device needs a new pairing link.");
                if (status == 403) throw new IOException("The pairing link expired, was declined, or is already in use.");
                throw new IOException("The PC returned HTTP " + status + ".");
            }
            return readJson(connection.getInputStream(), 24 * 1024 * 1024);
        } finally {
            connection.disconnect();
        }
    }

    static JSONObject readJson(InputStream input, int limit) throws Exception {
        try (InputStream source = input; ByteArrayOutputStream output = new ByteArrayOutputStream()) {
            byte[] data = new byte[8192];
            int count;
            while ((count = source.read(data)) != -1) {
                if (output.size() + count > limit) throw new IOException("The PC response is too large.");
                output.write(data, 0, count);
            }
            return new JSONObject(new String(output.toByteArray(), StandardCharsets.UTF_8));
        }
    }

    static String challenge() {
        byte[] data = new byte[32];
        new SecureRandom().nextBytes(data);
        StringBuilder result = new StringBuilder(64);
        for (byte value : data) {
            result.append(Character.forDigit((value >> 4) & 15, 16));
            result.append(Character.forDigit(value & 15, 16));
        }
        return result.toString();
    }
}
