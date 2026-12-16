"""Companion tests use temporary credentials and synthetic data on loopback only."""
import hashlib
import http.client
import json
from pathlib import Path
import ssl
import socket
import tempfile
import unittest
from unittest.mock import Mock, patch
import companion_server as server
from research_progress import ProgressUpdate


class HubTests(unittest.TestCase):
    def hub(self):
        self.queued = []
        return server.Hub(submit=self.queued.append,
            history_list=lambda query: [{'key': 'a', 'title': query, 'url': 'https://example.com/p/1', 'identity_json': 'PRIVATE', 'token': 'PRIVATE'}],
            history_series=lambda key: [{'captured_at': 'today', 'delivered_total': 12, 'secret': 'PRIVATE'}],
            history_remove=lambda key: 1,
            tracking_status=lambda: {'enabled': True, 'time': '07:00', 'status': 'Ready', 'token': 'PRIVATE'})

    def test_single_job_progress_snapshots_completion_and_retention(self):
        hub = self.hub()
        first = hub.create_job({'kind': 'research', 'markdown': '- [Floss](https://example.com/p/1)'})
        self.assertEqual(len(self.queued), 1)
        self.assertEqual(self.queued[0]['markdown'], '- [Floss](https://example.com/p/1)')
        with self.assertRaises(server.BusyError):
            hub.create_job({'kind': 'history'})
        hub.mark_running(first['id'])
        hub.update_progress(first['id'], ProgressUpdate('Checking 2/5', stage='history', completed=2, total=5))
        snapshot = hub.get_job(first['id'])
        self.assertEqual(snapshot['progress']['completed'], 2)
        snapshot['progress']['completed'] = 99
        self.assertEqual(hub.get_job(first['id'])['progress']['completed'], 2)
        hub.finish(first['id'], output='Original price -> delivered total', warnings=['Shortfall'])
        self.assertEqual(hub.get_job(first['id'])['state'], 'complete')
        self.assertIsNone(hub.status()['active_job'])
        for _ in range(20):
            job = hub.create_job({'kind': 'history'})
            hub.finish(job['id'], error='SECRET TRACEBACK')
            self.assertNotIn('SECRET', json.dumps(hub.get_job(job['id'])))
        try:
            oldest = hub.get_job(first['id'])
        except (KeyError, ValueError):
            oldest = None
        self.assertIsNone(oldest)

    def test_invalid_jobs_do_not_queue_work(self):
        hub = self.hub()
        for payload in ({}, {'kind': 'other'}, {'kind': 'research', 'markdown': ''},
                        {'kind': 'research', 'markdown': 'no links'},
                        {'kind': 'research', 'markdown': 'https://x.com/' + 'x' * 50000},
                        {'kind': 'history', 'markdown': 'https://example.com'},
                        {'kind': 'history', 'settings': {'token': 'bad'}}):
            with self.subTest(payload=str(payload)[:65]), self.assertRaises((ValueError, TypeError)):
                hub.create_job(payload)
        self.assertEqual(self.queued, [])

    def test_submit_failure_is_safe_and_queue_payload_cannot_mutate_job(self):
        hub = self.hub()
        job = hub.create_job({'kind': 'research', 'markdown': 'https://example.com/p/1'})
        self.queued[0]['progress']['message'] = 'MUTATED'
        self.assertNotIn('MUTATED', json.dumps(hub.get_job(job['id'])))
        self.assertNotIn('markdown', hub.get_job(job['id']))
        hub.finish(job['id'])
        hub._submit = Mock(side_effect=RuntimeError('PRIVATE provider key'))
        failed = hub.create_job({'kind': 'history'})
        self.assertEqual(failed['state'], 'failed')
        self.assertNotIn('PRIVATE', json.dumps(failed))
        self.assertIsNone(hub.status()['active_job'])


class HTTPTests(HubTests):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.pair = server.new_pairing('127.0.0.1', Path(self.temp.name)/'pair')
        self.hub_value = self.hub()
        self.service = server.Server(self.hub_value, self.pair['token'], self.pair['certfile'], self.pair['keyfile'], host='127.0.0.1', port=0)
        port = self.service.start()
        self.port = port
        self.addCleanup(self.service.stop)
        self.context = ssl.create_default_context(cafile=self.pair['certfile'])

    def request(self, method, route, payload=None, headers=None, authenticate=True):
        connection = http.client.HTTPSConnection('127.0.0.1', self.port, context=self.context, timeout=5)
        self.addCleanup(connection.close)
        supplied = {'Authorization': 'Bearer ' + self.pair['token']} if authenticate else {}
        if payload is not None:
            supplied['Content-Type'] = 'application/json'
        supplied.update(headers or {})
        connection.request(method, route, body=json.dumps(payload) if payload is not None else None, headers=supplied)
        response = connection.getresponse()
        return response.status, json.loads(response.read()), dict(response.getheaders())

    def test_auth_is_required_on_every_route_before_data_or_work(self):
        for method, route, payload in [('GET', '/v1/status', None), ('GET', '/v1/history', None),
                                      ('GET', '/v1/history/a', None), ('DELETE', '/v1/history/a', None),
                                      ('POST', '/v1/jobs', {'kind': 'history'})]:
            status, _, _ = self.request(method, route, payload, authenticate=False)
            self.assertEqual(status, 401)
        self.assertEqual(self.queued, [])
        status, _, _ = self.request('GET', '/v1/status', headers={'Authorization': 'Bearer wrong'})
        self.assertEqual(status, 401)

    def test_safe_fields_search_encoded_removal_and_job_round_trip(self):
        status, content, headers = self.request('GET', '/v1/history?q=floss%20mint')
        self.assertEqual(status, 200)
        self.assertEqual(content['products'][0]['title'], 'floss mint')
        self.assertNotIn('PRIVATE', json.dumps(content))
        self.assertEqual(headers.get('Cache-Control'), 'no-store')
        status, points, _ = self.request('GET', '/v1/history/a%3Ab%2Fc')
        self.assertEqual(status, 200)
        self.assertNotIn('PRIVATE', json.dumps(points))
        self.assertEqual(self.request('DELETE', '/v1/history/a%3Ab%2Fc')[0], 200)
        status, job, _ = self.request('POST', '/v1/jobs', {'kind': 'history'})
        self.assertEqual(status, 202)
        self.hub_value.mark_running(job['id'])
        self.hub_value.update_progress(job['id'], ProgressUpdate('Checking', completed=1, total=2))
        status, active, _ = self.request('GET', '/v1/jobs/' + job['id'])
        self.assertEqual((status, active['progress']['completed']), (200, 1))
        self.assertEqual(self.request('POST', '/v1/jobs', {'kind': 'history'})[0], 409)
        self.hub_value.finish(job['id'], output='Verified result')
        self.assertEqual(self.request('GET', '/v1/jobs/' + job['id'])[1]['state'], 'complete')
        self.assertNotIn('PRIVATE', json.dumps(self.request('GET', '/v1/status')[1]))

    def test_browser_origins_unknown_routes_and_non_json_are_rejected(self):
        self.assertGreaterEqual(self.request('GET', '/v1/history', headers={'Origin': 'https://evil.example'})[0], 400)
        self.assertEqual(self.request('GET', '/v1/settings')[0], 404)
        self.assertGreaterEqual(self.request('POST', '/v1/jobs', {'kind': 'history'}, headers={'Content-Type': 'text/plain'})[0], 400)

    def test_plaintext_and_untrusted_tls_cannot_reach_api(self):
        client = http.client.HTTPSConnection('127.0.0.1', self.port, timeout=5)
        self.addCleanup(client.close)
        with self.assertRaises(ssl.SSLError):
            client.request('GET', '/v1/status')
        self.assertEqual(self.queued, [])

    def test_large_and_duplicate_lengths_rejected_without_reading_body(self):
        for lengths, expected in [(['70000'], 413), (['2', '2'], 400)]:
            client = http.client.HTTPSConnection('127.0.0.1', self.port, context=self.context, timeout=5)
            self.addCleanup(client.close)
            client.putrequest('POST', '/v1/jobs')
            client.putheader('Authorization', 'Bearer ' + self.pair['token'])
            client.putheader('Content-Type', 'application/json')
            for length in lengths:
                client.putheader('Content-Length', length)
            client.endheaders()
            response = client.getresponse()
            self.assertEqual(response.status, expected)
            response.read()

    def test_host_transfer_encoding_duplicate_auth_and_header_budget(self):
        for headers in ({'Host': 'evil.example'}, {'Transfer-Encoding': 'chunked'}, {'X-Pad': 'x' * 17000}):
            with self.subTest(headers=list(headers)):
                status, body, received = self.request('GET', '/v1/status', headers=headers)
                self.assertEqual(status, 400)
                self.assertEqual(received['Connection'], 'close')
                self.assertNotIn('PRIVATE', json.dumps(body))
        client = http.client.HTTPSConnection('127.0.0.1', self.port, context=self.context, timeout=5)
        self.addCleanup(client.close)
        client.putrequest('GET', '/v1/status')
        for _ in range(2):
            client.putheader('Authorization', 'Bearer ' + self.pair['token'])
        client.endheaders()
        response = client.getresponse()
        self.assertEqual(response.status, 400)
        response.read()
        self.assertEqual(self.queued, [])

    def test_plaintext_rejected_and_callback_errors_redacted(self):
        client = socket.create_connection(('127.0.0.1', self.port), timeout=2)
        self.addCleanup(client.close)
        client.sendall(b'GET /v1/status HTTP/1.1\r\nHost: localhost\r\n\r\n')
        try:
            data = client.recv(256)
        except ConnectionResetError:
            data = b''
        self.assertNotIn(b'HTTP/1.', data)
        self.assertEqual(self.queued, [])
        self.hub_value._history_list = Mock(side_effect=RuntimeError('PRIVATE secret traceback'))
        status, content, _ = self.request('GET', '/v1/history')
        self.assertEqual(status, 500)
        self.assertNotIn('PRIVATE', json.dumps(content))
        self.assertEqual(self.service.start(), self.port)

    def test_unsupported_methods_and_invalid_jobs_never_queue(self):
        for method, route, payload in [('PUT', '/v1/jobs', {'kind': 'history'}),
                                      ('POST', '/v1/jobs', {'kind': 'history', 'settings': {'secret': 'PRIVATE'}}),
                                      ('POST', '/v1/jobs', ['history']), ('GET', '/v1/jobs/not-a-uuid', None)]:
            with self.subTest(method=method, route=route):
                status, body, _ = self.request(method, route, payload)
                self.assertIn(status, (400, 404))
                self.assertNotIn('PRIVATE', json.dumps(body))
        self.assertEqual(self.queued, [])

    def test_binding_uses_numeric_address_without_reverse_dns(self):
        self.service.stop()
        with patch.object(socket, 'getfqdn', side_effect=AssertionError('unexpected DNS')):
            self.assertEqual(self.service.start(), self.port)
        self.assertEqual(self.request('GET', '/v1/status')[0], 200)


class PairingTests(unittest.TestCase):
    def test_partial_pairing_failure_cleans_only_its_fresh_directory(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            sibling = root / 'preserve.txt'
            sibling.write_text('unchanged')
            original_write = server._private_write
            def fail_key(path, data):
                if Path(path).name == 'key.pem':
                    raise OSError('synthetic write failure')
                return original_write(path, data)
            with patch.object(server, '_private_write', side_effect=fail_key):
                with self.assertRaises(OSError):
                    server.new_pairing('127.0.0.1', root / 'pair')
            self.assertFalse((root / 'pair').exists())
            self.assertEqual(sibling.read_text(), 'unchanged')

    def test_private_host_validation_fingerprint_and_non_overwrite(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import serialization
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'pair'
            pair = server.new_pairing('192.168.1.50', path)
            cert = x509.load_pem_x509_certificate(Path(pair['certfile']).read_bytes())
            self.assertEqual(pair['certificate_sha256'], hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest())
            self.assertEqual(len(pair['token']), 43)
            original = Path(pair['keyfile']).read_bytes()
            with self.assertRaises((ValueError, FileExistsError)):
                server.new_pairing('192.168.1.50', path)
            self.assertEqual(Path(pair['keyfile']).read_bytes(), original)
            for host in ['0.0.0.0', '8.8.8.8', '169.254.1.2', 'example.com', '224.0.0.1']:
                with self.subTest(host=host), self.assertRaises(ValueError):
                    server.new_pairing(host, Path(folder)/host.replace('.', '_'))
