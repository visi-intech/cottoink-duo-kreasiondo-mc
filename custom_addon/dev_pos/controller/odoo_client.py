import json
import random
import socket
import http.client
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


class OdooClient:

    # Batas waktu (detik) per operasi socket: mencegah sync menggantung selamanya
    # kalau store tidak merespons. Dibuat longgar karena ada RPC yang memang lama.
    DEFAULT_TIMEOUT = 900

    # Konstruktor
    def __init__(self, url, db, username, password, server_name, timeout=None):
        self.url = url
        self.db = db
        self.username = username
        self.password = password
        self.server_name = server_name
        self.timeout = timeout or self.DEFAULT_TIMEOUT
        self.uid = self.authenticate()

    # Melakukan autentikasi ke instance Odoo dan mendapatkan UID
    def authenticate(self):
        return self.call_odoo('common', 'authenticate', self.db, self.username, self.password, {})

    # Memanggil layanan JSON-RPC Odoo
    def call_odoo(self, service, method, *args):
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
        req = urllib.request.Request(self.url, data, headers)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                result = json.loads(resp.read().decode('utf-8'))
        except CONNECTION_ERRORS as e:
            raise OdooConnectionError(getattr(self, 'server_name', None), self.url, e) from e
        if result.get('error'):
            raise Exception(result['error'])
        return result['result']
