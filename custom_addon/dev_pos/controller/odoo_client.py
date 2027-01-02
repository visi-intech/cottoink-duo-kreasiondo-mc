import http.client
import json
import random
import socket
import threading
import time
import urllib.error
import urllib.request


class OdooConnectionError(Exception):
    """Server tujuan tidak bisa dihubungi (timeout, ditolak, putus, DNS, HTTP 5xx dari proxy, dll).
    Dipakai sync MC <-> SS untuk melewati store yang sedang tidak bisa dihubungi dan mencatatnya di log note."""

    def __init__(self, server_name, url, original):
        self.server_name = server_name
        self.url = url
        self.original = original
        reason = getattr(original, 'reason', None) or original
        super().__init__(f"Tidak bisa terhubung ke {server_name or url}: {reason}")


# Error jaringan yang dianggap "server tidak bisa dihubungi"
CONNECTION_ERRORS = (
    urllib.error.URLError,      # termasuk HTTPError dan WinError 10060 / 10061
    socket.timeout,
    TimeoutError,
    ConnectionError,            # ConnectionRefused / ConnectionReset / RemoteDisconnected
    http.client.HTTPException,  # IncompleteRead, BadStatusLine, dll
)


# Error dari server tujuan yang sifatnya sementara (server sibuk) -> dicoba ulang.
# "The Connection Pool Is Full": semua koneksi database Odoo tujuan sedang terpakai.
RETRYABLE_SERVER_ERRORS = ('PoolError', 'The Connection Pool Is Full')


class OdooClient:

    # Batas waktu (detik) per operasi socket: mencegah sync menggantung selamanya
    # kalau store tidak merespons. Dibuat longgar karena ada RPC yang memang lama.
    DEFAULT_TIMEOUT = 900
    # Timeout login awal (authenticate). Login itu ringan, jadi kalau lebih dari ini server
    # dianggap tidak bisa dihubungi dan store di-skip, tidak menunggu DEFAULT_TIMEOUT.
    CONNECT_TIMEOUT = 20

    # Batas request bersamaan ke SATU server (dibagi semua thread / semua sync ke URL yang sama).
    # Sync memakai ThreadPoolExecutor sampai 20 thread; tanpa batas ini pool koneksi database
    # Odoo tujuan (db_maxconn) bisa penuh -> PoolError.
    MAX_CONCURRENT_CALLS = 8
    RETRY_ATTEMPTS = 4          # total percobaan untuk error sementara
    RETRY_BASE_DELAY = 2        # detik, naik 2x tiap percobaan (2, 4, 8)

    _semaphores = {}
    _semaphores_lock = threading.Lock()

    @classmethod
    def _get_semaphore(cls, url):
        with cls._semaphores_lock:
            sem = cls._semaphores.get(url)
            if sem is None:
                sem = cls._semaphores[url] = threading.BoundedSemaphore(cls.MAX_CONCURRENT_CALLS)
            return sem

    @staticmethod
    def _is_retryable_error(error):
        data = error.get('data') or {}
        text = f"{data.get('name', '')} {data.get('message', '')} {error.get('message', '')}"
        return any(marker in text for marker in RETRYABLE_SERVER_ERRORS)

    # Konstruktor
    def __init__(self, url, db, username, password, server_name, timeout=None):
        self.url = url
        self.db = db
        self.username = username
        self.password = password
        self.server_name = server_name
        self.timeout = timeout or self.DEFAULT_TIMEOUT
        # Diisi error koneksi pertama. Setelah itu semua call_odoo ke server ini langsung gagal
        # (tanpa menunggu timeout lagi), supaya sync melewati store ini dan lanjut ke store lain.
        # Client dibuat baru setiap sync, jadi sync berikutnya mencoba server ini lagi.
        self.unreachable = None
        self.uid = self.authenticate()

    # Melakukan autentikasi ke instance Odoo dan mendapatkan UID
    def authenticate(self):
        return self._call(self.CONNECT_TIMEOUT, 'common', 'authenticate',
                          self.db, self.username, self.password, {})

    # Memanggil layanan JSON-RPC Odoo
    def call_odoo(self, service, method, *args):
        return self._call(self.timeout, service, method, *args)

    def _call(self, timeout, service, method, *args):
        if self.unreachable is not None:
            raise OdooConnectionError(getattr(self, 'server_name', None), self.url, self.unreachable)
        payload = {
            'jsonrpc': '2.0',
            'method': 'call',
            'params': {
                'service': service,
                'method': method,
                'args': args,
            },
            'id': random.randint(0, 1000000000),
        }
        headers = {'Content-Type': 'application/json'}
        data = json.dumps(payload).encode('utf-8')
        semaphore = self._get_semaphore(self.url)
        for attempt in range(1, self.RETRY_ATTEMPTS + 1):
            req = urllib.request.Request(self.url, data, headers)
            try:
                with semaphore:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        result = json.loads(resp.read().decode('utf-8'))
            except CONNECTION_ERRORS as e:
                self.unreachable = e
                raise OdooConnectionError(getattr(self, 'server_name', None), self.url, e) from e
            error = result.get('error')
            if not error:
                return result['result']
            if attempt < self.RETRY_ATTEMPTS and self._is_retryable_error(error):
                time.sleep(self.RETRY_BASE_DELAY * (2 ** (attempt - 1)))
                continue
            raise Exception(error)
