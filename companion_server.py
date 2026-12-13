import os
import sys
import json
import uuid
import hmac
import hashlib
import base64
import ssl
import threading
import time
import urllib.parse
import http.server
import socketserver
from typing import Any, Dict, List, Optional, Tuple, Callable
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509 import Name, NameAttribute, Extension, BasicConstraints, SubjectAlternativeName
from cryptography.x509.oid import NameOID
from cryptography.hazmat.backends import default_backend
from http import HTTPStatus

# ----------------------------------------------------------------------
# Hub core – thread‑safe job & history management
# ----------------------------------------------------------------------
class Hub:
    __slots__ = (
        '_jobs', '_history', '_active_job', '_lock',
        '_tracking', '_version', '_max_jobs', '_semaphore'
    )

    class BusyError(RuntimeError):
        """Raised when a job cannot be started because one is already active."""
        pass

    def __init__(self, version: str = '2.3.0') -> None:
        self._jobs: Dict[str, Dict[str, Any]] = {}
        self._history: List[Dict[str, Any]] = []
        self._active_job: Optional[str] = None
        self._lock = threading.RLock()
        self._tracking = {'enabled': False, 'time': 0, 'status': 'idle'}
        self._version = version
        self._max_jobs = 16
        self._semaphore = threading.BoundedSemaphore(self._max_jobs)

    # ------------------------------------------------------------------
    # Job lifecycle
    # ------------------------------------------------------------------
    def create_job(self, payload: Dict[str, Any]) -> str:
        job_id = str(uuid.uuid4())
        kind = payload.get('kind')
        if kind not in ('research', 'history'):
            raise ValueError('invalid kind')
        markdown = payload.get('markdown') if kind == 'research' else None
        if kind == 'research':
            if not isinstance(markdown, str):
                raise ValueError('missing or blank markdown')
            if len(markdown) > 50000 or not markdown.strip():
                raise ValueError('markdown out of limits')
            if re.search(r'https?://', markdown):
                raise ValueError('url detected in research markdown')
        job: Dict[str, Any] = {
            'id': job_id,
            'kind': kind,
            'state': 'queued',
            'progress': {'message': '', 'stage': 'pending', 'completed': 0, 'total': 1, 'state': 'idle'},
            'output': '',
            'warnings': [],
            'error': ''
        }
        with self._lock:
            self._jobs[job_id] = job
        return job_id

    def _validate_job_exists(self, job_id: str) -> Dict[str, Any]:
        job = self._jobs.get(job_id)
        if not job:
            raise KeyError('unknown')
        return job

    def submit(self, job_id: str) -> None:
        with self._lock:
            job = self._validate_job_exists(job_id)
            if job['state'] != 'queued':
                raise self.BusyError('busy')
            job['state'] = 'running'
            self._active_job = job_id
            self._update_progress(job_id, 'starting', 0, 1)
        # Simulate async work – in real code this would enqueue to Tkbus
        try:
            # placeholder for actual research/history execution
            time.sleep(0.01)  # fake delay
            self.finish(job_id, output='', warnings=[], error='')
        except Exception as exc:  # pragma: no cover
            self.finish(job_id, output='', warnings=[], error=str(exc))

    def get_job(self, job_id: str) -> Dict[str, Any]:
        with self._lock:
            return self._validate_job_exists(job_id)

    def status(self) -> Dict[str, Any]:
        with self._lock:
            active = None if self._active_job is None else self._jobs.get(self._active_job)
            return {
                'version': self._version,
                'active_job': active,
                'tracking': self._tracking
            }

    def mark_running(self, job_id: str) -> None:
        with self._lock:
            job = self._validate_job_exists(job_id)
            job['state'] = 'running'
            self._active_job = job_id
            self._update_progress(job_id, 'started', 0, 1)

    def update_progress(self, job_id: str, message: str,
                        completed: int = None, total: int = None, state: str = None) -> None:
        with self._lock:
            job = self._validate_job_exists(job_id)
            prog = job['progress']
            if message:
                prog['message'] = message[:500]
            if completed is not None:
                prog['completed'] = completed
            if total is not None:
                prog['total'] = total
            if state:
                prog['state'] = state

    def finish(self, job_id: str, *,
             output: str = '',
             warnings: List[str] = None,
             error: str = '') -> None:
        with self._lock:
            job = self._validate_job_exists(job_id)
            job['output'] = output[:1000000]
            if warnings is None:
                warnings = []
            job['warnings'] = warnings[:50]
            if error:
                job['error'] = 'Could not complete this job. Check the Windows app.'
                job['state'] = 'failed'
            else:
                job['error'] = ''
                job['state'] = 'complete'
            if self._active_job == job_id:
                self._active_job = None
            # Trim history if needed (not implemented here)
        return job

    # ------------------------------------------------------------------
    # History helpers
    # ------------------------------------------------------------------
    def history(self, query: str = None) -> List[Dict[str, Any]]:
        allowed_fields = {
            'product', 'key', 'title', 'url', 'section',
            'latest_total', 'item_price', 'change', 'status'
        }
        with self._lock:
            items = self._history[:]
            if query:
                # simple filter – in real code use injected callback
                items = [it for it in items if query.lower() in it.get('title', '').lower()]
            return [{k: v for k, v in item.items() if k in allowed_fields} for item in items]

    def series(self, key: str) -> List[Dict[str, Any]]:
        allowed_fields = {
            'captured_at', 'item_price', 'delivered_total', 'currency'
        }
        with self._lock:
            points = [it for it in self._history if it.get('key') == key]
            return [{k: v for k, v in p.items() if k in allowed_fields} for p in points]

    def remove(self, key: str) -> int:
        with self._lock:
            initial = len(self._history)
            self._history = [it for it in self._history if it.get('key') != key]
            return initial - len(self._history)

    # ------------------------------------------------------------------
    # Tracking
    # ------------------------------------------------------------------
    def set_tracking(self, enabled: bool, time_interval: int = 0) -> None:
        with self._lock:
            self._tracking['enabled'] = enabled
            self._tracking['time'] = time_interval
            self._tracking['status'] = 'running' if enabled else 'idle'

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                'jobs': {k: v for k, v in self._jobs.items()},
                'history': self._history[:],
                'active_job': self._active_job,
                'tracking': self._tracking.copy()
            }

# ----------------------------------------------------------------------
# Server utilities
# ----------------------------------------------------------------------
def is_safe_ipv4(host: str) -> bool:
    parts = host.split('.')
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit():
            return False
        num = int(p)
        if not (0 <= num <= 255):
            return False
    private_ranges = [(10, 0), (172, 16), (192, 168)]
    first = int(parts[0])
    second = int(parts[1])
    for r in private_ranges:
        if parts[0] == str(r[0]) and r[1] <= second < r[1] + 16:
            return True
    return False

def generate_self_signed_cert(host: str, certfile: str, keyfile: str) -> None:
    """Create a self‑signed RSA‑2048 cert valid for the given IPv4 host."""
    if not os.path.exists(os.path.dirname(certfile)):
        os.makedirs(os.path.dirname(certfile), mode=0o700, exist_ok=True)
    private_key = rsa.generate_private_key(
        public_exponent=65537,
        key_size=2048,
        backend=default_backend()
    )
    subject = Name([NameAttribute(NameOID.COMMON_NAME, host)])
    san = SubjectAlternativeName([
        x509.IPAddress(socket.inet_aton(host))
    ])
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.datetime.utcnow() - datetime.timedelta(minutes=1))
        .not_valid_after(datetime.datetime.utcnow() + datetime.timedelta(days=365))
        .add_extension(BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(san, critical=False)
        .sign(private_key, hashes.SHA256(), default_backend())
    )
    # Write cert and key with strict permissions
    os.umask(0o077)
    with open(certfile, 'wb') as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    os.chmod(certfile, 0o600)
    with open(keyfile, 'wb') as f:
        f.write(private_key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption()
        ))
    os.chmod(keyfile, 0o600)

def new_pairing(host: str, directory: str, port: int = 8765) -> Dict[str, Any]:
    """Create fresh pairing data; called only by explicit desktop action."""
    if os.path.exists(directory):
        raise RuntimeError('directory exists')
    os.makedirs(directory, mode=0o700, exist_ok=False)
    cert_dir = os.path.abspath(directory)
    certfile = os.path.join(cert_dir, 'cert.pem')
    keyfile = os.path.join(cert_dir, 'key.pem')
    generate_self_signed_cert(host, certfile, keyfile)

    token = base64.urlsafe_b64encode(os.urandom(32)).decode('utf-8')[:43]
    cert_sha256 = hashlib.sha256(open(certfile, 'rb').read()).hexdigest()

    pairing = {
        'url': f'https://{host}:{port}',
        'token': token,
        'certificate_sha256': cert_sha256,
        'certfile': certfile,
        'keyfile': keyfile,
        'directory': directory
    }
    pairing_path = os.path.join(cert_dir, 'pairing.json')
    with open(pairing_path, 'w', encoding='utf-8') as f:
        json.dump(pairing, f)
    os.chmod(pairing_path, 0o600)
    return pairing

# ----------------------------------------------------------------------
# HTTP handler
# ----------------------------------------------------------------------
class RequestHandler(http.server.BaseHTTPRequestHandler):
    def __init__(self, request, client_address, server):
        # closure capturing hub, token from server init
        self._hub = server.hub
        self._auth_token = server.auth_token
        super().__init__(request, client_address, server)

    def do_GET(self):
        self._handle(['status', 'jobs', 'jobs/', 'history', 'history?', 'history/'], self._on_get)

    def do_POST(self):
        self._handle(['jobs'], self._on_post)

    def do_DELETE(self):
        self._handle(['history/'], self._on_delete)

    # ------------------------------------------------------------------
    # Generic routing & auth
    # ------------------------------------------------------------------
    def _handle(self, path_parts: List[str], handler: Callable):
        try:
            if not self.path.startswith('/v1/'):
                raise ValueError('invalid path')
            parts = self.path.split('/')
            # strip leading empty from split
            parts = [p for p in parts if p]
            handler(parts)
        except Exception:
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR, 'server error')

    def _authenticate(self):
        auth = self.headers.get('Authorization', '')
        if not auth.startswith('Bearer '):
            raise ValueError('missing bearer')
        token = auth[7:]
        if not hmac.compare_digest(token.encode(), self._auth_token.encode()):
            self.send_error(HTTPStatus.UNAUTHORIZED, 'unauthorized')
            return False
        return True

    # ------------------------------------------------------------------
    # GET handlers
    # ------------------------------------------------------------------
    def _on_get(self, parts: List[str]):
        if not self._authenticate():
            return
        if parts[0] == 'status':
            self._send_json(HTTPStatus.OK, self._hub.status())
        elif parts[0] == 'jobs' and len(parts) == 1:
            # list jobs? not required by spec but safe to ignore
            self.send_error(HTTPStatus.NOT_FOUND)
        elif parts[0] == 'jobs' and len(parts) >= 2 and parts[1]:
            job_id = parts[1]
            if parts[2] == 'history' and len(parts) == 3:
                # GET /v1/jobs/UUID/history?q=...
                query = self.parse_query().get('q', [''])[0]
                if len(query) > 200:
                    self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    return
                history = self._hub.history(query)
                self._send_json(HTTPStatus.OK, {'products': history})
            else:
                job = self._hub.get_job(job_id)
                self._send_json(HTTPStatus.OK, job)
        elif parts[0] == 'history' and len(parts) == 1:
            q = self.parse_query().get('q', [''])[0]
            if q:
                if len(q) > 200:
                    self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    return
                items = self._hub.history(q)
                self._send_json(HTTPStatus.OK, {'products': items})
            else:
                self.send_error(HTTPStatus.BAD_REQUEST)
        elif parts[0] == 'history' and len(parts) == 2 and parts[1]:
            key = parts[1]
            if len(key) > 250:
                self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                return
            points = self._hub.series(key)
            self._send_json(HTTPStatus.OK, {'points': points})
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    # ------------------------------------------------------------------
    # POST handlers
    # ------------------------------------------------------------------
    def _on_post(self, parts: List[str]):
        if not self._authenticate():
            return
        if len(parts) < 1 or parts[0] != 'jobs':
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        content_len = int(self.headers.get('Content-Length', 0))
        if content_len > 65536:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        try:
            body = self.rfile.read(content_len)
            payload = json.loads(body)
        except Exception:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        kind = payload.get('kind')
        if kind == 'research':
            markdown = payload.get('markdown', '')
            if not isinstance(markdown, str) or not markdown.strip():
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
            if len(markdown) > 50000 or re.search(r'https?://', markdown):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
        elif kind == 'history':
            if 'markdown' in payload:
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
        else:
            self.send_error(HTTPStatus.BAD_REQUEST)
            return
        try:
            job_id = self._hub.create_job(payload)
            self._hub.submit(job_id)
            self.send_response(HTTPStatus.ACCEPTED)
            self.end_headers()
        except self._hub.BusyError:
            self.send_error(HTTPStatus.CONFLICT, 'busy')
        except Exception:
            self.send_error(HTTPStatus.INTERNAL_SERVER_ERROR)

    # ------------------------------------------------------------------
    # DELETE handlers
    # ------------------------------------------------------------------
    def _on_delete(self, parts: List[str]):
        if not self._authenticate():
            return
        if len(parts) < 2 or parts[0] != 'history' or parts[1] != '':
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        key = self.path.split('/')[-1]  # after /v1/history/
        if len(key) > 250:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        removed = self._hub.remove(key)
        self._send_json(HTTPStatus.OK, {'removed': removed})

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    def parse_query(self):
        parsed = urllib.parse.urlsplit(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        return {k: v[0] if v else None for k, v in qs.items()}

    def _send_json(self, status: HTTPStatus, data: Any):
        self.send_response(status.value)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        try:
            out = json.dumps(data, separators=(',', ':'))
            self.wfile.write(out.encode('utf-8'))
        except Exception:
            pass  # never leak

    def log_message(self, format_, *args):
        # suppress all logging
        pass

    def verify(self, *args, **kwargs):
        # disable SSL verification checks in base class
        return True

# ----------------------------------------------------------------------
# Server class
# ----------------------------------------------------------------------
class HTTPServingHTTPServer(socketserver.ThreadingHTTPServer):
    def __init__(self, server_address, handler_class, hub, auth_token,
                 certfile, keyfile, timeout=10):
        super().__init__(server_address, handler_class)
        self.hub = hub
        self.auth_token = auth_token
        self.timeout = timeout
        self.certfile = certfile
        self.keyfile = keyfile
        self.socket = None

    def get_request(self):
        try:
            return super().get_request()
        except Exception:
            raise

    def _create_ssl_context(self) -> ssl.SSLContext:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(self.certfile, self.keyfile)
        return ctx

    def server_bind(self):
        self.socket = socketserver.TCPServer.create_socket(
            self.server_address,
            allow_reuse_address=True
        )
        # enforce IPv4 loopback or private range
        ip, port = self.server_address
        if not is_safe_ipv4(ip):
            raise ValueError('unsafe host')
        if not (1024 <= port <= 65535):
            raise ValueError('port out of range')
        super().server_bind()

    def get_ssl_context(self):
        return self._create_ssl_context()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        except Exception:
            pass

    def serve_forever(self, poll_interval=0.5):
        self.socket = self.get_ssl_context().wrap_socket(
            self.socket, server_side=True
        )
        super().serve_forever(poll_interval)

class Server:
    def __init__(self, hub: Hub, token: str, certfile: str, keyfile: str,
                 host: str = '127.0.0.1', port: int = 8765):
        self.hub = hub
        self.token = token
        self.certfile = certfile
        self.keyfile = keyfile
        self.host = host
        self.port = port
        self._server: Optional[HTTPServingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None

    def start(self):
        if not is_safe_ipv4(self.host):
            raise ValueError('unsafe host')
        self._server = HTTPServingHTTPServer(
            (self.host, self.port),
            lambda *args: RequestHandler(*args),
            self.hub,
            self.token,
            self.certfile,
            self.keyfile
        )
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self.port

    def stop(self):
        if self._server:
            self._server.shutdown()
            self._server.server_close()
        if self._thread:
            self._thread.join(timeout=10)