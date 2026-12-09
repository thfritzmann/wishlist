import unittest
from unittest.mock import patch, MagicMock
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
try:
    import wishlist_app as wa
except ImportError:
    wa = None

class BatchingTests(unittest.TestCase):
    @unittest.skipIf(wa is None, 'wishlist_app not available')
    def test_run_local_research_batches_large_section(self):
        calls = []
        def fake_run(*args, **kwargs):
            calls.append(args)
            return 'ok'
        markdown = "## basket\n\n" + "\n".join([f'- [product {i}](https://example.com/p/{i})' for i in range(5)]) + "\n"
        with patch.object(wa, '_run_chat_research', side_effect=fake_run):
            result = wa.run_local_research('', 'model-a', 'http://localhost:1234/v1/', '60646', '10.5', 'Chicago, Illinois', 'pipeline', markdown)
        self.assertEqual(len(calls), 2)
        self.assertIn('- [product 0](https://example.com/p/0)', calls[0][6])
        self.assertIn('- [product 1](https://example.com/p/1)', calls[0][6])
        self.assertIn('- [product 2](https://example.com/p/2)', calls[0][6])
        self.assertIn('- [product 3](https://example.com/p/3)', calls[1][6])
        self.assertIn('- [product 4](https://example.com/p/4)', calls[1][6])