"""Explicitly started, paired TLS bridge to desktop-owned work and history."""
import copy
import datetime
import hashlib
import hmac
import http.client
import http.server
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import socketserver
import ssl
import threading
import urllib.parse
import uuid
from pathlib import Path
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID


class BusyError(RuntimeError):
    """One desktop job is already queued or running."""


def _safe_record(record, fields):
    if not isinstance(record, dict):
        return {}
    return {key: value for key, value in record.items() if key in fields and
            (value is None or isinstance(value, (str, bool, int)) or
             isinstance(value, float) and math.isfinite(value))}


# Hub core: work is queued through injected desktop callbacks, never executed here.
class Hub:
    BusyError = BusyError

    def __init__(self, submit, history_list, history_series, history_remove,
                 tracking_status, version='2.3.0'):
        self._submit = submit
        self._history_list, self._history_series = history_list, history_series
        self._history_remove, self._tracking_status = history_remove, tracking_status
        self._version, self._jobs, self._active_job = str(version), {}, None
        self._lock = threading.RLock()
        self._max_jobs = 16

    def create_job(self, payload):
        if not isinstance(payload, dict):
            raise TypeError('invalid job')
        kind = payload.get('kind')
        if kind == 'research':
            markdown = payload.get('markdown')
            if set(payload) != {'kind', 'markdown'} or not isinstance(markdown, str):
                raise ValueError('invalid job')
            if not markdown.strip() or len(markdown) > 50000 or not re.search(r'https?://[^\s<>]+', markdown):
                raise ValueError('invalid research')
        elif kind != 'history' or set(payload) != {'kind'}:
            raise ValueError('invalid job')
        with self._lock:
            if self._active_job is not None:
                raise BusyError('busy')
            job_id = str(uuid.uuid4())
            job = dict(id=job_id, kind=kind, state='queued', output='', warnings=[], error='',
                       progress=dict(message='', stage='pending', completed=None, total=None, state='queued'))
            self._jobs[job_id], self._active_job = job, job_id
            while len(self._jobs) > self._max_jobs:
                del self._jobs[next(iter(self._jobs))]
            queued = copy.deepcopy(job)
            if kind == 'research':
                queued['markdown'] = markdown
        try:
            self._submit(queued)
        except Exception:
            self.finish(job_id, error=True)
        return self.get_job(job_id)

    def _validate_job_exists(self, job_id):
        if job_id not in self._jobs:
            raise KeyError('unknown job')
        return self._jobs[job_id]

    def get_job(self, job_id):
        with self._lock:
            return copy.deepcopy(self._validate_job_exists(job_id))

    def status(self):
        tracking = _safe_record(self._tracking_status(), {'enabled', 'time', 'status'})
        tracking = dict(enabled=bool(tracking.get('enabled', False)),
                        time=tracking.get('time', ''), status=tracking.get('status', ''))
        with self._lock:
            active = self._jobs.get(self._active_job)
            return dict(version=self._version, active_job=copy.deepcopy(active), tracking=tracking)

    def mark_running(self, job_id):
        with self._lock:
            job = self._validate_job_exists(job_id)
            if self._active_job != job_id or job['state'] not in {'queued', 'running'}:
                raise BusyError('inactive job')
            job['state'] = 'running'
            job['progress']['state'] = 'running'

    def update_progress(self, job_id, event):
        data = event.snapshot() if callable(getattr(event, 'snapshot', None)) else {'message': str(event)}
        if not isinstance(data, dict):
            data = {'message': ''}
        progress = dict(message=str(data.get('message', ''))[:500],
                        stage=str(data.get('stage', 'working'))[:100],
                        state=str(data.get('state', 'running'))[:30])
        for field in ('completed', 'total'):
            value = data.get(field)
            progress[field] = max(0, value) if type(value) is int else None
        if progress['completed'] is not None and progress['total'] is not None:
            progress['completed'] = min(progress['completed'], progress['total'])
        with self._lock:
            self._validate_job_exists(job_id)['progress'] = progress

    def finish(self, job_id, *, output='', warnings=None, summary=None, error=None):
        with self._lock:
            job = self._validate_job_exists(job_id)
            job['output'] = output[:1000000] if isinstance(output, str) else ''
            job['warnings'] = [value[:1000] for value in (warnings or [])[:50] if isinstance(value, str)]
            job['error'] = 'Could not complete this job. Check the Windows app.' if error else ''
            job['state'] = 'failed' if error else 'complete'
            job['progress']['state'] = 'error' if error else 'complete'
            if self._active_job == job_id:
                self._active_job = None
            return copy.deepcopy(job)

    def history(self, query=''):
        fields = {'product', 'key', 'title', 'url', 'section', 'latest_total', 'item_price', 'change', 'status'}
        return [_safe_record(item, fields) for item in self._history_list(query)]

    def series(self, key):
        fields = {'captured_at', 'item_price', 'delivered_total', 'currency'}
        return [_safe_record(item, fields) for item in self._history_series(key)]

    def remove(self, key):
        return int(self._history_remove(key))

    def snapshot(self):
        with self._lock:
            return dict(jobs=copy.deepcopy(self._jobs), active_job=self._active_job)


# Explicit pairing utilities: fresh credentials are never created by import/start.
def is_safe_ipv4(host):
    if not isinstance(host, str):
        return False
    try:
        address = ipaddress.IPv4Address(host)
        return any(address in ipaddress.IPv4Network(network) for network in
                   ('127.0.0.0/8', '10.0.0.0/8', '172.16.0.0/12', '192.168.0.0/16'))
    except (ValueError, TypeError):
        return False


def _port(port):
    if type(port) is not int or not (port == 0 or 1024 <= port <= 65535):
        raise ValueError('invalid port')
    return port


def _private_write(path, data):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(descriptor, 'wb') as handle:
        handle.write(data)
    os.chmod(path, 0o600)


def generate_self_signed_cert(host, certfile, keyfile):
    if not is_safe_ipv4(host):
        raise ValueError('invalid private host')
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'Wishlist')])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(minutes=1))
            .not_valid_after(now + datetime.timedelta(days=365))
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address(host))]), critical=False)
            .sign(key, hashes.SHA256()))
    _private_write(certfile, cert.public_bytes(serialization.Encoding.PEM))
    _private_write(keyfile, key.private_bytes(serialization.Encoding.PEM,
                   serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    return cert


def new_pairing(host, directory, port=8765):
    if not is_safe_ipv4(host):
        raise ValueError('invalid private host')
    _port(port)
    directory = Path(directory).absolute()
    directory.mkdir(mode=0o700, exist_ok=False)
    owned = directory.stat(follow_symlinks=False)
    try:
        os.chmod(directory, 0o700)
        certfile, keyfile = directory / 'cert.pem', directory / 'key.pem'
        cert = generate_self_signed_cert(host, certfile, keyfile)
        pairing = dict(url=f'https://{host}:{port}', token=secrets.token_urlsafe(32),
                       certificate_sha256=hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest())
        _private_write(directory / 'pairing.json', json.dumps(pairing).encode('utf-8'))
        return dict(pairing, certfile=str(certfile), keyfile=str(keyfile), directory=str(directory))
    except Exception:
        try:
            current = directory.stat(follow_symlinks=False)
            if directory.is_symlink() or getattr(current, 'st_file_attributes', 0) & 1024 or (current.st_dev, current.st_ino) != (owned.st_dev, owned.st_ino):
                raise OSError('pairing directory changed')
            for name in ('cert.pem', 'key.pem', 'pairing.json'):
                try:
                    (directory / name).unlink()
                except OSError:
                    pass
            directory.rmdir()
        except OSError:
            pass
        raise


# HTTP handler: authentication precedes route data and work dispatch.
class RequestHandler(http.server.BaseHTTPRequestHandler):
    server_version = 'Wishlist'
    sys_version = ''

    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def parse_request(self):
        stream, used = self.rfile, [0]
        class HeaderBudget:
            def readline(inner, limit=-1):
                line = stream.readline(min(limit if limit > 0 else 16385, max(1, 16385-used[0])))
                used[0] += len(line)
                if used[0] > 16384:
                    raise http.client.LineTooLong('request headers')
                return line
        self.rfile = HeaderBudget()
        try:
            return super().parse_request()
        finally:
            self.rfile = stream

    def do_GET(self):
        self._handle()

    def do_POST(self):
        self._handle()

    def do_DELETE(self):
        self._handle()

    def _authenticate(self):
        auth = self.headers.get('Authorization', '')
        token = auth[7:] if auth.startswith('Bearer ') else ''
        if not re.fullmatch(r'[A-Za-z0-9_-]{43,256}', token) or not hmac.compare_digest(token.encode('ascii'), self.server.auth_token.encode('ascii')):
            self.send_error(401)
            return False
        return True

    def _handle(self):
        try:
            for name in ('Authorization', 'Content-Length', 'Content-Type', 'Host'):
                if len(self.headers.get_all(name, [])) > 1:
                    self.send_error(400)
                    return
            if self.headers.get_all('Transfer-Encoding'):
                self.send_error(400)
                return
            length = self.headers.get('Content-Length', '0')
            if not re.fullmatch(r'[0-9]{1,10}', length):
                self.send_error(400)
                return
            length = int(length)
            if length > 65536:
                self.send_error(413)
                return
            if not self._authenticate():
                return
            if self.headers.get('Origin', '').strip() or self.headers.get('Host') != self.server.expected_host:
                self.send_error(400)
                return
            parsed = urllib.parse.urlsplit(self.path)
            if len(self.path) > 4096 or parsed.scheme or parsed.netloc or parsed.fragment or not parsed.path.startswith('/v1/'):
                self.send_error(404 if len(self.path) <= 4096 else 413)
                return
            path = parsed.path[4:]
            if self.command == 'GET':
                self._on_get(path, parsed.query)
            elif self.command == 'DELETE':
                self._on_delete(path, parsed.query)
            else:
                self._on_post(path, parsed.query, length)
        except KeyError:
            self.send_error(404)
        except (ValueError, TypeError, UnicodeError):
            self.send_error(400)
        except Exception:
            self.send_error(500)

    def _key(self, path):
        key = urllib.parse.unquote(path[len('history/'):], errors='strict')
        if not key or len(key) > 250 or '\0' in key:
            raise ValueError('invalid history key')
        return key

    def _on_get(self, path, query):
        if path == 'status' and not query:
            self._send_json(200, self.server.hub.status())
        elif path.startswith('jobs/') and not query:
            job_id = path[len('jobs/'):]
            try:
                uuid.UUID(job_id)
            except ValueError:
                self.send_error(404)
                return
            self._send_json(200, self.server.hub.get_job(job_id))
        elif path == 'history':
            values = urllib.parse.parse_qs(query, keep_blank_values=True, max_num_fields=10)
            if set(values) - {'q'} or len(values.get('q', [''])) != 1:
                raise ValueError('invalid query')
            search = values.get('q', [''])[0]
            if len(search) > 200:
                raise ValueError('long query')
            self._send_json(200, {'products': self.server.hub.history(search)})
        elif path.startswith('history/') and not query:
            self._send_json(200, {'points': self.server.hub.series(self._key(path))})
        else:
            self.send_error(404)

    def _on_post(self, path, query, length):
        if path != 'jobs' or query:
            self.send_error(404)
            return
        if self.headers.get('Content-Type', '').split(';', 1)[0].strip().lower() != 'application/json' or not self.headers.get('Content-Length'):
            self.send_error(400)
            return
        body = self.rfile.read(length)
        if len(body) != length:
            raise ValueError('short body')
        payload = json.loads(body.decode('utf-8'), parse_constant=lambda value: (_ for _ in ()).throw(ValueError('invalid number')))
        try:
            job = self.server.hub.create_job(payload)
        except BusyError:
            self.send_error(409)
            return
        self._send_json(202, job)

    def _on_delete(self, path, query):
        if not path.startswith('history/') or query:
            self.send_error(404)
            return
        self._send_json(200, {'removed': self.server.hub.remove(self._key(path))})

    def _send_json(self, status, data):
        try:
            body = json.dumps(data, separators=(',', ':'), allow_nan=False).encode('utf-8')
        except (TypeError, ValueError):
            status, body = 500, b'{"error":"Server error."}'
        self.close_connection = True
        self.send_response(status)
        for name, value in [('Content-Type', 'application/json'), ('Content-Length', str(len(body))),
                            ('Cache-Control', 'no-store'), ('X-Content-Type-Options', 'nosniff'), ('Connection', 'close')]:
            self.send_header(name, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def send_error(self, code, message=None, explain=None):
        code = {431: 400, 501: 404, 414: 413}.get(code, code)
        messages = {400: 'Invalid request.', 401: 'Unauthorized.', 404: 'Not found.',
                    409: 'Desktop busy.', 413: 'Request too large.', 500: 'Server error.'}
        if code not in messages:
            code = 400
        self._send_json(code, {'error': messages[code]})

    def log_message(self, *args):
        pass


class HTTPServingHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address, hub, auth_token, context):
        self.hub, self.auth_token, self.context = hub, auth_token, context
        self._slots = threading.BoundedSemaphore(16)
        super().__init__(address, RequestHandler)
        self.expected_host = f'{address[0]}:{self.server_address[1]}'

    def server_bind(self):
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address

    def get_request(self):
        request, address = super().get_request()
        request.settimeout(10)
        try:
            return self.context.wrap_socket(request, server_side=True), address
        except Exception:
            request.close()
            raise

    def process_request(self, request, client_address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._slots.release()

    def handle_error(self, request, client_address):
        pass


class Server:
    def __init__(self, hub, token, certfile, keyfile, *, host='127.0.0.1', port=8765):
        if not is_safe_ipv4(host) or not isinstance(token, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43,256}', token):
            raise ValueError('invalid server configuration')
        self.hub, self.token, self.certfile, self.keyfile = hub, token, certfile, keyfile
        self.host, self.port = host, _port(port)
        self._server = self._thread = None

    def start(self):
        if self._server is not None:
            return self.port
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(self.certfile, self.keyfile)
        service = HTTPServingHTTPServer((self.host, self.port), self.hub, self.token, context)
        thread = threading.Thread(target=service.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True)
        try:
            thread.start()
        except Exception:
            service.server_close()
            raise
        self._server, self._thread, self.port = service, thread, service.server_address[1]
        return self.port

    def stop(self):
        service, thread = self._server, self._thread
        self._server = self._thread = None
        if service is not None:
            service.shutdown()
            service.server_close()
        if thread is not None:
            thread.join(timeout=10)
