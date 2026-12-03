import ctypes
import hashlib
import hmac
import json
import re
import secrets
import threading
import time

from nearby_pairing import NearbyPairing


class Pairing:
    def __init__(self, storage, library):
        self.storage = storage
        self.library = library
        self.lock = threading.RLock()
        self.address = None
        self.invite = None
        self.pending = None
        self.results = {}
        self.state = 'idle'
        self.error = ''
        self.handle = 0
        self.native = None
        self.peers_path = storage / 'readers.json'
        self.peers = json.loads(self.peers_path.read_text(encoding='utf-8')) if self.peers_path.exists() else {}
        self.nearby = NearbyPairing(self)

    def save(self, path, data):
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(data, ensure_ascii=False), encoding='utf-8')
        temp.replace(path)

    def call(self, operation, **fields):
        data = json.dumps({'op': operation, 'handle': self.handle, **fields}).encode('utf-8')
        result = self.native.rh_tailcat_call(data)
        if not result:
            raise RuntimeError('Tailcat did not return a response.')
        try:
            response = json.loads(ctypes.string_at(result))
        finally:
            self.native.rh_tailcat_free(result)
        if 'error' in response:
            raise RuntimeError(response['error'])
        return response

    def start(self, port, mode='invite'):
        try:
            if not self.library.is_file():
                raise RuntimeError('The Windows Tailcat library is missing from the app folder.')
            self.native = ctypes.CDLL(str(self.library))
            self.native.rh_tailcat_call.argtypes = [ctypes.c_char_p]
            self.native.rh_tailcat_call.restype = ctypes.c_void_p
            self.native.rh_tailcat_free.argtypes = [ctypes.c_void_p]
            self.native.rh_tailcat_free.restype = None
            path = self.storage / 'tailcat-identity.json'
            saved = json.loads(path.read_text(encoding='utf-8')) if path.exists() else ''
            created = self.call('create', state=saved)
            self.handle = created['handle']
            self.save(path, created['state'])
            started = self.call('start', target=f'127.0.0.1:{port}')
            self.save(path, started['state'])
            with self.lock:
                self.address = started['address']
                self.state = 'ready'
                if mode == 'invite':
                    self.new_invite()
                elif mode == 'nearby':
                    self.nearby.enable()
        except (OSError, RuntimeError, ValueError) as exc:
            self.close()
            with self.lock:
                self.state = 'failed'
                self.error = str(exc)

    def close(self):
        if self.handle:
            try:
                self.call('close')
            finally:
                self.handle = 0

    def new_invite(self):
        self.nearby.disable()
        self.invite = (secrets.token_urlsafe(24), time.monotonic() + 120)
        self.pending = None

    def expire(self):
        if self.invite and self.invite[1] <= time.monotonic():
            self.invite = None
        if self.pending and self.pending['expires'] <= time.monotonic():
            self.pending = None
        now = time.monotonic()
        self.results = {key: result for key, result in self.results.items() if result['expires'] > now}

    def local_action(self, action, port, peer_id=''):
        with self.lock:
            self.expire()
            if action in {'invite', 'nearby'}:
                if self.state == 'ready':
                    if action == 'invite':
                        self.new_invite()
                    else:
                        self.invite = self.pending = None
                        self.nearby.enable()
                elif self.state != 'connecting':
                    self.state, self.error = 'connecting', ''
                    threading.Thread(target=self.start, args=(port, action), daemon=True).start()
            elif action == 'accept' and self.pending:
                token = secrets.token_hex(32)
                peer_id = secrets.token_hex(12)
                self.peers[peer_id] = {'name': self.pending['name'], 'hash': hashlib.sha256(token.encode()).hexdigest()}
                self.save(self.peers_path, self.peers)
                self.results[self.pending['challenge']] = {'token': token, 'peer': peer_id, 'channel': self.pending['channel'],
                                                           'expires': time.monotonic() + 60}
                self.pending = None
                self.invite = None
                self.nearby.disable()
            elif action == 'decline':
                self.pending = None
                self.invite = None
                self.nearby.disable()
            elif action == 'revoke' and peer_id in self.peers:
                del self.peers[peer_id]
                self.results = {key: result for key, result in self.results.items() if result['peer'] != peer_id}
                self.save(self.peers_path, self.peers)
            return self.local_status()

    def local_status(self):
        with self.lock:
            self.expire()
            link = f'audiobookstudio://pair/v1#{self.address}.{self.invite[0]}' if self.invite else ''
            return {'state': self.state, 'message': self.error, 'invite': link,
                    'ttl': max(0, round(self.invite[1] - time.monotonic())) if self.invite else 0,
                    'pending': self.pending['name'] if self.pending else '', 'nearby': self.nearby.status(),
                    'peers': [{'id': key, 'name': peer['name']} for key, peer in self.peers.items()]}

    def request_pairing(self, payload):
        name, code, challenge = (payload.get(key, '') for key in ('name', 'code', 'challenge'))
        if (not all(isinstance(value, str) for value in (name, code, challenge)) or not name.strip()
                or len(name) > 80 or not re.fullmatch(r'[0-9a-f]{64}', challenge)):
            return False
        with self.lock:
            self.expire()
            if self.pending and hmac.compare_digest(challenge, self.pending['challenge']):
                return True
            if self.pending or not self.invite or not hmac.compare_digest(code.encode(), self.invite[0].encode()):
                return False
            return self.queue(name, challenge, self.invite[1], 'tailcat')

    def queue(self, name, challenge, deadline, channel):
        self.expire()
        if self.pending or not isinstance(name, str) or not name.strip() or len(name) > 80:
            return False
        self.pending = {'name': name.strip(), 'challenge': challenge, 'expires': deadline, 'channel': channel}
        return True

    def pairing_result(self, challenge, channel='tailcat'):
        with self.lock:
            self.expire()
            if not re.fullmatch(r'[0-9a-f]{64}', challenge):
                return None
            result = self.results.get(challenge)
            if result and result['channel'] == channel:
                return result['token']
            if self.pending and self.pending['channel'] == channel and hmac.compare_digest(challenge, self.pending['challenge']):
                return ''
            return None

    def authorized(self, header):
        if not re.fullmatch(r'Bearer [0-9a-f]{64}', header):
            return False
        digest = hashlib.sha256(header[7:].encode()).hexdigest()
        with self.lock:
            return any(hmac.compare_digest(digest, peer['hash']) for peer in self.peers.values())
