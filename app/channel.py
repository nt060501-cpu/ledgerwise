"""Mã hóa tầng ứng dụng: kênh bảo mật giữa trình duyệt và máy chủ, đặt trên TLS.

Mục đích: dữ liệu kế toán, mật khẩu và mã xác thực hai lớp vẫn được mã hóa khi qua chặng không có TLS (reverse proxy gỡ TLS rồi chuyển
tiếp HTTP tới ứng dụng), vào nhật ký của proxy hoặc bị nghe lén ở chặng đó. KHÔNG thay thế TLS: tiêu đề HTTP, đường dẫn /api/_ch/*, kích
thước và thời điểm yêu cầu vẫn lộ; cuộc tấn công chủ động của kẻ nắm khóa nhận diện của máy chủ hoặc mã JavaScript giao cho trình duyệt thì
không chặn được.

Giao thức (phiên bản ketoan-channel-v1), dùng WebCrypto ở trình duyệt:
  1. Trình duyệt sinh cặp khóa ECDH P-256 tạm thời, gửi khóa công khai (65 byte) và số ngẫu nhiên cn (16 byte) tới /api/_ch/open.
  2. Máy chủ sinh cặp khóa ECDH tạm thời, tính bí mật chung, rồi HKDF-SHA256 (muối = cn + sn, info = phiên bản + mã kênh) ra hai khóa
     AES-256-GCM: chiều đi (trình duyệt tới máy chủ) và chiều về. Máy chủ ký bản ghi bắt tay (hai khóa công khai, hai số ngẫu nhiên, mã kênh)
     bằng khóa nhận diện dài hạn ECDSA P-256; trình duyệt kiểm tra chữ ký và ghim dấu vân tay khóa nhận diện ở lần dùng đầu tiên.
  3. Mỗi yêu cầu: AES-GCM với IV ngẫu nhiên 96 bit, AAD = "c2s|" + mã kênh; nội dung gồm thời điểm, phương thức, đường dẫn kèm truy vấn
     và thân JSON. Máy chủ từ chối thời điểm lệch quá 120 giây và IV đã thấy (chống phát lại). Phản hồi: AES-GCM chiều về với
     AAD = "s2c|" + mã kênh + IV của yêu cầu (gắn phản hồi với đúng yêu cầu).
  4. Phiên đăng nhập (cookie HttpOnly) tạo qua kênh được gắn với mã kênh: cookie bị nghe lén ở chặng thường vẫn vô dụng nếu không có khóa kênh.

Cần thư viện cryptography (AES-GCM, ECDH, ECDSA không có trong thư viện chuẩn Python). Không có thì tính năng tự tắt và máy chủ báo rõ.
"""
import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time

try:
    from cryptography.exceptions import InvalidTag
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    AVAILABLE = True
except ImportError:      # pragma: no cover
    AVAILABLE = False

VERSION = b"ketoan-channel-v1"
MAX_CHANNELS = 50_000
CHANNEL_TTL = 12 * 3600          # bằng thời hạn tuyệt đối của phiên đăng nhập
IDLE_TTL = 12 * 3600
SKEW_MS = 120_000
MAX_SEEN = 20_000
MODES = ("off", "optional", "required")
_B64 = re.compile(r"[A-Za-z0-9+/]*={0,2}")


class ChannelError(Exception):
    def __init__(self, status, message, code=None):
        super().__init__(message)
        self.status, self.message, self.code = status, message, code


def b64e(b):
    return base64.b64encode(b).decode("ascii")


def b64d(s, lo, hi, what="dữ liệu"):
    if not isinstance(s, str) or len(s) > hi * 2 or not _B64.fullmatch(s):
        raise ChannelError(400, f"{what} không hợp lệ")
    try:
        b = base64.b64decode(s, validate=True)
    except ValueError:
        raise ChannelError(400, f"{what} không hợp lệ")
    if not lo <= len(b) <= hi:
        raise ChannelError(400, f"{what} không hợp lệ")
    return b


class Identity:
    """Khóa nhận diện dài hạn của máy chủ (ECDSA P-256). Lưu ở data/channel.key hoặc biến môi trường KETOAN_CHANNEL_KEY (PEM)."""

    def __init__(self, private_key):
        self.key = private_key
        pub = private_key.public_key()
        self.pub_raw = pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.fingerprint = hashlib.sha256(self.pub_raw).hexdigest()

    @classmethod
    def load(cls, path):
        pem = os.environ.get("KETOAN_CHANNEL_KEY")
        if pem:
            return cls(serialization.load_pem_private_key(pem.encode("ascii"), None))
        if path and os.path.exists(path):
            with open(path, "rb") as f:
                return cls(serialization.load_pem_private_key(f.read(), None))
        key = ec.generate_private_key(ec.SECP256R1())
        if path:
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            data = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        return cls(key)

    def sign(self, msg):
        r, s = decode_dss_signature(self.key.sign(msg, ec.ECDSA(hashes.SHA256())))
        return r.to_bytes(32, "big") + s.to_bytes(32, "big")     # định dạng IEEE P1363 mà WebCrypto yêu cầu

    def pretty_fingerprint(self):
        return ":".join(self.fingerprint[i:i + 4] for i in range(0, 64, 4))


class Channel:
    def __init__(self, cid, k_c2s, k_s2c):
        self.id = cid
        self.c2s, self.s2c = AESGCM(k_c2s), AESGCM(k_s2c)
        self.created = self.last = time.time()
        self.seen = {}           # IV -> thời điểm hết hạn nhớ
        self.lock = threading.Lock()


class Registry:
    def __init__(self, identity, max_channels=MAX_CHANNELS):
        self.identity, self.max = identity, max_channels
        self.chans, self.lock = {}, threading.Lock()

    # ---- bắt tay ----
    def open(self, cpub_b64, cn_b64):
        cpub = b64d(cpub_b64, 65, 65, "Khóa công khai")
        cn = b64d(cn_b64, 16, 32, "Số ngẫu nhiên")
        try:
            peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), cpub)
        except ValueError:
            raise ChannelError(400, "Khóa công khai không hợp lệ")
        eph = ec.generate_private_key(ec.SECP256R1())
        spub = eph.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        sn = secrets.token_bytes(32)
        cid = secrets.token_hex(16)
        cidb = cid.encode("ascii")
        shared = eph.exchange(ec.ECDH(), peer)
        okm = HKDF(algorithm=hashes.SHA256(), length=64, salt=cn + sn, info=VERSION + b"|" + cidb).derive(shared)
        sig = self.identity.sign(VERSION + b"|" + cpub + cn + spub + sn + cidb)
        ch = Channel(cid, okm[:32], okm[32:])
        with self.lock:
            if len(self.chans) >= self.max:
                self._evict()
            self.chans[cid] = ch
        return {"id": cid, "spub": b64e(spub), "sn": b64e(sn), "sig": b64e(sig), "ipk": b64e(self.identity.pub_raw),
                "ttl": CHANNEL_TTL}

    def _evict(self):
        now = time.time()
        for k in [k for k, c in self.chans.items() if now - c.created > CHANNEL_TTL or now - c.last > IDLE_TTL]:
            del self.chans[k]
        if len(self.chans) >= self.max:      # vẫn đầy: bỏ kênh cũ nhất
            for k in sorted(self.chans, key=lambda k: self.chans[k].last)[: max(1, self.max // 100)]:
                del self.chans[k]

    def get(self, cid):
        if not isinstance(cid, str) or not re.fullmatch(r"[0-9a-f]{32}", cid):
            return None
        ch = self.chans.get(cid)
        if ch is None:
            return None
        now = time.time()
        if now - ch.created > CHANNEL_TTL or now - ch.last > IDLE_TTL:
            self.chans.pop(cid, None)
            return None
        return ch

    def drop(self, cid):
        self.chans.pop(cid, None)

    # ---- mã hóa từng yêu cầu ----
    def decrypt(self, ch, iv_b64, ct_b64):
        iv = b64d(iv_b64, 12, 12, "IV")
        ct = b64d(ct_b64, 17, 4 * 1024 * 1024, "Nội dung mã hóa")
        try:
            plain = ch.c2s.decrypt(iv, ct, b"c2s|" + ch.id.encode("ascii"))
        except InvalidTag:
            raise ChannelError(400, "Không giải mã được yêu cầu (sai khóa kênh hoặc dữ liệu bị sửa)", "bad")
        try:
            obj = json.loads(plain.decode("utf-8"))
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise ChannelError(400, "Nội dung yêu cầu không hợp lệ")
        if (not isinstance(obj, dict) or isinstance(obj.get("ts"), bool) or not isinstance(obj.get("ts"), int)
                or not 0 < obj["ts"] < 10**15):
            raise ChannelError(400, "Nội dung yêu cầu không hợp lệ")
        now = time.time()
        if abs(now * 1000 - obj["ts"]) > SKEW_MS:
            raise ChannelError(400, "Thời điểm yêu cầu lệch quá 2 phút so với máy chủ (kiểm tra đồng hồ máy tính)", "skew")
        with ch.lock:
            for k in [k for k, exp in ch.seen.items() if exp < now]:
                del ch.seen[k]
            if iv in ch.seen:
                raise ChannelError(400, "Yêu cầu bị phát lại", "replay")
            if len(ch.seen) >= MAX_SEEN:
                raise ChannelError(429, "Quá nhiều yêu cầu trên kênh này, vui lòng thử lại sau")
            ch.seen[iv] = now + 2 * SKEW_MS / 1000 + 5
            ch.last = now
        return obj, iv

    def encrypt(self, ch, req_iv, obj):
        iv = secrets.token_bytes(12)
        data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return b64e(iv), b64e(ch.s2c.encrypt(iv, data, b"s2c|" + ch.id.encode("ascii") + req_iv))


def raw_to_json(result):
    """Phản hồi nhị phân (tệp CSV) đưa vào gói mã hóa."""
    return {"k": "raw", "b64": b64e(result.body), "ct": result.ctype, "fn": result.filename or "export.csv"}
