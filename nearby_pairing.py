import hashlib
import hmac
import json
import secrets
import socket
import socketserver
import struct
import sys
import threading
import time


DISCOVERY_PORT = 8768
DISCOVERY = b'audiobook-studio-discover-v1:'
CONTEXT = b'audiobook-studio-nearby-v1'
# RFC 5054 Appendix A, 3072-bit group.
MODULUS_HEX = ''.join('''
FFFFFFFF FFFFFFFF C90FDAA2 2168C234 C4C6628B 80DC1CD1 29024E08
8A67CC74 020BBEA6 3B139B22 514A0879 8E3404DD EF9519B3 CD3A431B
302B0A6D F25F1437 4FE1356D 6D51C245 E485B576 625E7EC6 F44C42E9
A637ED6B 0BFF5CB6 F406B7ED EE386BFB 5A899FA5 AE9F2411 7C4B1FE6
49286651 ECE45B3D C2007CB8 A163BF05 98DA4836 1C55D39A 69163FA8
FD24CF5F 83655D23 DCA3AD96 1C62F356 208552BB 9ED52907 7096966D
670C354E 4ABC9804 F1746C08 CA18217C 32905E46 2E36CE3B E39E772C
180E8603 9B2783A2 EC07A28F B5C55DF0 6F4C52C9 DE2BCBF6 95581718
3995497C EA956AE5 15D22618 98FA0510 15728E5A 8AAAC42D AD33170D
04507A33 A85521AB DF1CBA64 ECFB8504 58DBEF0A 8AEA7157 5D060C7D
B3970F85 A6E1E4C7 ABF5AE8C DB0933D7 1E8C94E0 4A25619D CEE3D226
1AD2EE6B F12FFA06 D98A0864 D8760273 3EC86A64 521F2B18 177B200C
BBE11757 7A615D6C 770988C0 BAD946E2 08E24FA0 74E5AB31 43DB5BFC
E0FD108E 4B82D120 A93AD2CA FFFFFFFF FFFFFFFF
'''.split())
MODULUS = int(MODULUS_HEX, 16)
GENERATOR = 5


def hashed(*parts):
    digest = hashlib.sha256()
    for part in parts:
        digest.update(part)
    return digest.digest()


def integer(data):
    return int.from_bytes(data, 'big')


def pad(value):
    return value.to_bytes(384, 'big')


MULTIPLIER = integer(hashed(pad(MODULUS), pad(GENERATOR)))
GROUP_PROOF = bytes(a ^ b for a, b in zip(hashed(pad(MODULUS)), hashed(pad(GENERATOR))))


def read_frame(source):
    prefix = source.read(4)
    if len(prefix) != 4:
        raise EOFError
    length, = struct.unpack('>I', prefix)
    if not 0 < length <= 16384:
        raise ValueError('Invalid pairing message size.')
    data = source.read(length)
    if len(data) != length:
        raise EOFError
    result = json.loads(data)
    if not isinstance(result, dict):
        raise ValueError('Invalid pairing message.')
    return result


def write_frame(target, data):
    payload = json.dumps(data, ensure_ascii=False).encode('utf-8')
    target.write(struct.pack('>I', len(payload)) + payload)
    target.flush()


class NearbyHandler(socketserver.StreamRequestHandler):
    timeout = 10

    def handle(self):
        nearby = self.server.nearby
        if not nearby.slots.acquire(blocking=False):
            return
        try:
            nearby.handshake(self.rfile, self.wfile)
        except (OSError, EOFError, ValueError, TypeError, KeyError):
            pass
        finally:
            nearby.slots.release()


class DiscoveryHandler(socketserver.BaseRequestHandler):
    def handle(self):
        payload, transport = self.request
        if not payload.startswith(DISCOVERY) or len(payload) != len(DISCOVERY) + 16:
            return
        nearby = self.server.nearby
        with nearby.pairing.lock:
            if not nearby.active():
                return
            response = {'id': nearby.identity, 'name': socket.gethostname()[:100], 'port': nearby.tcp.server_address[1],
                        'nonce': payload[-16:].hex()}
        transport.sendto(json.dumps(response).encode('utf-8'), self.client_address)


class NearbyPairing:
    def __init__(self, pairing):
        self.pairing = pairing
        self.identity = secrets.token_hex(16)
        self.slots = threading.BoundedSemaphore(5)
        self.code = ''
        self.deadline = 0
        self.attempts = 0
        self.tcp = self.udp = None
        self.aes = None
        self.error = ''

    def active(self):
        return self.code and time.monotonic() < self.deadline and self.attempts > 0

    def enable(self):
        try:
            if self.aes is None:
                dependencies = self.pairing.library.parent.parent / '.studio-deps'
                if dependencies.is_dir() and str(dependencies) not in sys.path:
                    sys.path.insert(0, str(dependencies))
                from Cryptodome.Cipher import AES
                self.aes = AES
            if self.tcp is None:
                tcp = socketserver.ThreadingTCPServer(('0.0.0.0', 0), NearbyHandler)
                try:
                    udp = socketserver.UDPServer(('0.0.0.0', DISCOVERY_PORT), DiscoveryHandler)
                except OSError:
                    tcp.server_close()
                    raise
                tcp.daemon_threads = True
                for server in (tcp, udp):
                    server.nearby = self
                    threading.Thread(target=server.serve_forever, daemon=True).start()
                self.tcp, self.udp = tcp, udp
            self.code = f'{secrets.randbelow(1_000_000):06d}'
            self.attempts = 5
            self.deadline = time.monotonic() + 120
            self.error = ''
        except (ImportError, OSError) as exc:
            self.error = f'Wi-Fi pairing could not start. {exc}'

    def disable(self):
        self.code = ''
        self.attempts = 0

    def status(self):
        return {'code': self.code if self.active() else '',
                'ttl': max(0, int(self.deadline - time.monotonic())) if self.active() else 0,
                'message': self.error}

    def close(self):
        for server in (self.udp, self.tcp):
            if server:
                server.shutdown()
                server.server_close()

    def handshake(self, source, target):
        hello = read_frame(source)
        public_hex = hello.get('public', '')
        if hello.get('target') != self.identity or not isinstance(public_hex, str) or len(public_hex) != 768:
            return
        public = int(public_hex, 16)
        if not 0 < public < MODULUS:
            return
        with self.pairing.lock:
            if not self.active() or self.pairing.pending:
                return
            code, deadline = self.code, self.deadline
            self.attempts -= 1
        salt = secrets.token_bytes(32)
        private = secrets.randbits(256) or 1
        identity = CONTEXT + b':' + self.identity.encode('ascii')
        password_key = integer(hashed(salt, hashed(identity, b':', code.encode('ascii'))))
        verifier = pow(GENERATOR, password_key, MODULUS)
        server_public = (MULTIPLIER * verifier + pow(GENERATOR, private, MODULUS)) % MODULUS
        scrambling = integer(hashed(pad(public), pad(server_public)))
        if not scrambling or not server_public:
            return
        secret = pow(public * pow(verifier, scrambling, MODULUS) % MODULUS, private, MODULUS)
        session = hashed(pad(secret))
        proof = hashed(GROUP_PROOF, hashed(identity), salt, pad(public), pad(server_public), session)
        write_frame(target, {'salt': salt.hex(), 'public': pad(server_public).hex()})
        request = read_frame(source)
        client_proof = bytes.fromhex(request.get('proof', ''))
        if not hmac.compare_digest(proof, client_proof):
            return
        write_frame(target, {'proof': hashed(pad(public), proof, session).hex()})

        # HKDF extract and a single SHA-256 expansion block. Use separate AES keys per direction.
        extracted = hmac.digest(salt, session, 'sha256')
        incoming = hmac.digest(extracted, CONTEXT + b':request\x01', 'sha256')
        outgoing = hmac.digest(extracted, CONTEXT + b':response\x01', 'sha256')
        encrypted = bytes.fromhex(read_frame(source)['sealed'])
        cipher = self.aes.new(incoming, self.aes.MODE_GCM, nonce=encrypted[:12])
        cipher.update(CONTEXT)
        name = json.loads(cipher.decrypt_and_verify(encrypted[12:-16], encrypted[-16:])).get('name', '')
        challenge = secrets.token_hex(32)
        with self.pairing.lock:
            valid = self.deadline == deadline and time.monotonic() < deadline and self.code == code
            queued = valid and self.pairing.queue(name, challenge, deadline, 'nearby')
        token = ''
        if queued:
            while time.monotonic() < deadline + 1:
                result = self.pairing.pairing_result(challenge, 'nearby')
                if result is None or result:
                    token = result or ''
                    break
                time.sleep(.2)
        envelope = {'token': token, 'address': self.pairing.address if token else ''}
        nonce = secrets.token_bytes(12)
        cipher = self.aes.new(outgoing, self.aes.MODE_GCM, nonce=nonce)
        cipher.update(CONTEXT)
        message, tag = cipher.encrypt_and_digest(json.dumps(envelope).encode('utf-8'))
        write_frame(target, {'sealed': (nonce + message + tag).hex()})
