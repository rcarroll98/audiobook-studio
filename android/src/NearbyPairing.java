package studio.audiobook.reader;

import org.json.JSONObject;

import java.io.DataInputStream;
import java.io.DataOutputStream;
import java.io.IOException;
import java.math.BigInteger;
import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.Socket;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import javax.crypto.Cipher;
import javax.crypto.Mac;
import javax.crypto.spec.GCMParameterSpec;
import javax.crypto.spec.SecretKeySpec;

final class NearbyPairing {
    private static final int DISCOVERY_PORT = 8768;
    private static final String CONTEXT = "audiobook-studio-nearby-v1";
    private static final String DISCOVERY = "audiobook-studio-discover-v1:";
    private static final SecureRandom RANDOM = new SecureRandom();
    // RFC 5054 Appendix A, 3072-bit group.
    private static final BigInteger MODULUS = new BigInteger(
            "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E08" +
            "8A67CC74020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B" +
            "302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C42E9" +
            "A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE6" +
            "49286651ECE45B3DC2007CB8A163BF0598DA48361C55D39A69163FA8" +
            "FD24CF5F83655D23DCA3AD961C62F356208552BB9ED529077096966D" +
            "670C354E4ABC9804F1746C08CA18217C32905E462E36CE3BE39E772C" +
            "180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718" +
            "3995497CEA956AE515D2261898FA051015728E5A8AAAC42DAD33170D" +
            "04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7D" +
            "B3970F85A6E1E4C7ABF5AE8CDB0933D71E8C94E04A25619DCEE3D226" +
            "1AD2EE6BF12FFA06D98A0864D87602733EC86A64521F2B18177B200C" +
            "BBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFC" +
            "E0FD108E4B82D120A93AD2CAFFFFFFFFFFFFFFFF", 16);
    private static final BigInteger GENERATOR = BigInteger.valueOf(5);

    static final class Device {
        final String id, name;
        final InetAddress host;
        final int port;

        Device(String id, String name, InetAddress host, int port) {
            this.id = id;
            this.name = name;
            this.host = host;
            this.port = port;
        }
    }

    static List<Device> find() throws IOException {
        byte[] nonce = random(16);
        byte[] request = concat(bytes(DISCOVERY), nonce);
        Map<String, Device> devices = new LinkedHashMap<>();
        try (DatagramSocket socket = new DatagramSocket()) {
            socket.setBroadcast(true);
            socket.setSoTimeout(350);
            List<InetAddress> targets = new ArrayList<>();
            targets.add(InetAddress.getByName("255.255.255.255"));
            for (NetworkInterface card : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                if (!card.isUp() || card.isLoopback()) continue;
                for (InterfaceAddress entry : card.getInterfaceAddresses()) {
                    if (entry.getBroadcast() != null) targets.add(entry.getBroadcast());
                }
            }
            long end = android.os.SystemClock.elapsedRealtime() + 2300;
            for (InetAddress target : targets) {
                try { socket.send(new DatagramPacket(request, request.length, target, DISCOVERY_PORT)); }
                catch (IOException ignored) { }
            }
            while (android.os.SystemClock.elapsedRealtime() < end && devices.size() < 24) {
                byte[] buffer = new byte[1024];
                DatagramPacket response = new DatagramPacket(buffer, buffer.length);
                try {
                    socket.receive(response);
                    JSONObject info = new JSONObject(new String(buffer, 0, response.getLength(), StandardCharsets.UTF_8));
                    String id = info.getString("id");
                    int port = info.getInt("port");
                    if (hex(nonce).equals(info.getString("nonce")) && id.matches("[0-9a-f]{32}") && port > 0 && port < 65536) {
                        devices.putIfAbsent(id, new Device(id, info.getString("name"), response.getAddress(), port));
                    }
                } catch (SocketTimeoutException | org.json.JSONException ignored) { }
            }
        }
        return new ArrayList<>(devices.values());
    }

    static JSONObject pair(Device device, String code, String name) throws Exception {
        if (!code.matches("[0-9]{6}")) throw new IOException("Enter the six digits shown on the PC.");
        try (Socket socket = new Socket()) {
            socket.connect(new InetSocketAddress(device.host, device.port), 6000);
            socket.setSoTimeout(10000);
            DataInputStream input = new DataInputStream(socket.getInputStream());
            DataOutputStream output = new DataOutputStream(socket.getOutputStream());
            BigInteger privateKey = new BigInteger(256, RANDOM).add(BigInteger.ONE);
            BigInteger clientPublic = GENERATOR.modPow(privateKey, MODULUS);
            write(output, new JSONObject().put("target", device.id).put("public", hex(pad(clientPublic))));
            JSONObject challenge = read(input);
            byte[] salt = decode(challenge.getString("salt"));
            byte[] publicBytes = decode(challenge.getString("public"));
            BigInteger serverPublic = number(publicBytes);
            if (salt.length != 32 || publicBytes.length != 384 || serverPublic.signum() <= 0 || serverPublic.compareTo(MODULUS) >= 0) {
                throw new IOException("Invalid proof from the PC.");
            }
            byte[] identity = bytes(CONTEXT + ":" + device.id);
            BigInteger secret = number(hash(salt, hash(identity, bytes(":" + code))));
            BigInteger multiplier = number(hash(pad(MODULUS), pad(GENERATOR)));
            BigInteger scrambling = number(hash(pad(clientPublic), publicBytes));
            if (scrambling.signum() == 0) throw new IOException("Invalid proof from the PC.");
            BigInteger base = serverPublic.subtract(multiplier.multiply(GENERATOR.modPow(secret, MODULUS))).mod(MODULUS);
            if (base.signum() == 0) throw new IOException("Invalid proof from the PC.");
            byte[] session = hash(pad(base.modPow(privateKey.add(scrambling.multiply(secret)), MODULUS)));
            byte[] group = hash(pad(MODULUS));
            byte[] generator = hash(pad(GENERATOR));
            for (int i = 0; i < group.length; i++) group[i] ^= generator[i];
            byte[] proof = hash(group, hash(identity), salt, pad(clientPublic), publicBytes, session);
            write(output, new JSONObject().put("proof", hex(proof)));
            if (!MessageDigest.isEqual(hash(pad(clientPublic), proof, session), decode(read(input).getString("proof")))) {
                throw new IOException("The PC could not verify the code.");
            }
            byte[] extracted = mac(salt, session);
            byte[] nonce = random(12);
            byte[] sealed = cipher(Cipher.ENCRYPT_MODE, mac(extracted, bytes(CONTEXT + ":request\u0001")), nonce)
                    .doFinal(bytes(new JSONObject().put("name", name).toString()));
            write(output, new JSONObject().put("sealed", hex(concat(nonce, sealed))));
            socket.setSoTimeout(125000);
            byte[] response = decode(read(input).getString("sealed"));
            if (response.length < 28) throw new IOException("Invalid response from the PC.");
            byte[] plaintext = cipher(Cipher.DECRYPT_MODE, mac(extracted, bytes(CONTEXT + ":response\u0001")), Arrays.copyOf(response, 12))
                    .doFinal(response, 12, response.length - 12);
            JSONObject result = new JSONObject(new String(plaintext, StandardCharsets.UTF_8));
            if (!result.optString("token").matches("[0-9a-f]{64}") || !result.optString("address").matches("tc[A-Za-z0-9_-]{38,2046}")) {
                throw new IOException("The request was declined or expired. Show a new code on the PC.");
            }
            return result;
        } catch (java.io.EOFException error) {
            throw new IOException("The PC ended pairing. Check the code and try again.");
        }
    }

    private static Cipher cipher(int mode, byte[] key, byte[] nonce) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(mode, new SecretKeySpec(key, "AES"), new GCMParameterSpec(128, nonce));
        cipher.updateAAD(bytes(CONTEXT));
        return cipher;
    }

    private static byte[] mac(byte[] key, byte[] message) throws Exception {
        Mac mac = Mac.getInstance("HmacSHA256");
        mac.init(new SecretKeySpec(key, "HmacSHA256"));
        return mac.doFinal(message);
    }

    private static byte[] hash(byte[]... input) throws Exception {
        MessageDigest digest = MessageDigest.getInstance("SHA-256");
        for (byte[] part : input) digest.update(part);
        return digest.digest();
    }

    private static byte[] pad(BigInteger value) {
        byte[] raw = value.toByteArray();
        byte[] result = new byte[384];
        int amount = Math.min(raw.length, result.length);
        System.arraycopy(raw, raw.length - amount, result, result.length - amount, amount);
        return result;
    }

    private static BigInteger number(byte[] value) { return new BigInteger(1, value); }
    private static byte[] bytes(String value) { return value.getBytes(StandardCharsets.UTF_8); }

    private static byte[] random(int size) {
        byte[] data = new byte[size];
        RANDOM.nextBytes(data);
        return data;
    }

    private static byte[] concat(byte[] first, byte[] second) {
        byte[] result = Arrays.copyOf(first, first.length + second.length);
        System.arraycopy(second, 0, result, first.length, second.length);
        return result;
    }

    private static byte[] decode(String value) throws IOException {
        if (!value.matches("(?:[0-9a-fA-F]{2})+")) throw new IOException("Invalid pairing data.");
        byte[] data = new byte[value.length() / 2];
        for (int i = 0; i < data.length; i++) data[i] = (byte) Integer.parseInt(value.substring(2 * i, 2 * i + 2), 16);
        return data;
    }

    private static String hex(byte[] value) {
        StringBuilder output = new StringBuilder(value.length * 2);
        for (byte b : value) output.append(Character.forDigit((b >> 4) & 15, 16)).append(Character.forDigit(b & 15, 16));
        return output.toString();
    }

    private static JSONObject read(DataInputStream input) throws Exception {
        int length = input.readInt();
        if (length <= 0 || length > 16384) throw new IOException("Invalid pairing message size.");
        byte[] data = new byte[length];
        input.readFully(data);
        return new JSONObject(new String(data, StandardCharsets.UTF_8));
    }

    private static void write(DataOutputStream output, JSONObject message) throws IOException {
        byte[] data = bytes(message.toString());
        output.writeInt(data.length);
        output.write(data);
        output.flush();
    }
}
