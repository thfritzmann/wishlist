"""Optional catalog integration stays read-only and never enters the cache."""
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import marketplace_library as library


def source(host, name='Source', kind='retailer'):
    return library.Source(source_id=name, name=name, url='https://' + host,
                          host=host, type=kind, markets='USD; shipping unverified',
                          categories='cameras; personal care', condition='mixed',
                          notes='shipping unverified', evidence='PAGE',
                          category_tokens=frozenset({'cameras', 'personal care'}))


class MarketplaceMergeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.curated = [source('curated.example', 'Curated', 'marketplace')]
        self.discovered = [source('new.example', 'New')]
        self.module = types.SimpleNamespace(sources=Mock(return_value=self.discovered))
        for active in (patch.dict(library._CACHE, {'signature': None, 'sources': (), 'text': ''}, clear=True),
                       patch.object(library, 'library_path', return_value=Path(temp.name) / 'absent.md'),
                       patch.object(library, '_fallback_sources', return_value=self.curated),
                       patch.dict(sys.modules, {'site_catalog': self.module})):
            active.start()
            self.addCleanup(active.stop)

    def test_merge_preserves_source_lists_and_keeps_only_curated_cache(self):
        original_curated, original_discovered = list(self.curated), list(self.discovered)
        merged = library.load(force=True)
        self.assertEqual(merged, [*original_curated, *original_discovered])
        self.assertEqual(self.curated, original_curated)
        self.assertEqual(self.discovered, original_discovered)
        self.assertEqual(library._CACHE['sources'], tuple(original_curated))
        merged.clear()
        self.assertEqual(library.load(), [*original_curated, *original_discovered])
        self.assertEqual(self.module.sources.call_count, 2)

    def test_cached_load_reads_new_discoveries_and_removals_each_time(self):
        self.assertEqual([row.host for row in library.load()], ['curated.example', 'new.example'])
        self.module.sources.return_value = [source('newer.example')]
        self.assertEqual([row.host for row in library.load()], ['curated.example', 'newer.example'])
        self.module.sources.return_value = []
        self.assertEqual(library.load(), self.curated)
        self.assertEqual(library._CACHE['sources'], tuple(self.curated))

    def test_canonical_host_deduplication_keeps_curated_then_first_discovery(self):
        self.curated.append(source('xn--bcher-kva.example', 'Curated IDNA'))
        duplicate = source('WWW.CURATED.EXAMPLE.', 'Discovered override')
        idna_duplicate = source('www.BÜCHER.example.', 'IDNA override')
        self.discovered.extend([duplicate, idna_duplicate, source('WWW.NEW.EXAMPLE.', 'Repeated')])
        merged = library.load()
        self.assertEqual([row.name for row in merged], ['Curated', 'Curated IDNA', 'New'])
        self.assertIs(merged[0], self.curated[0])
        self.assertEqual(duplicate.host, 'WWW.CURATED.EXAMPLE.')

    def test_discovery_import_and_read_failures_fall_back_to_curated(self):
        with patch.dict(sys.modules, {'site_catalog': None}):
            self.assertEqual(library.load(), self.curated)
        self.module.sources.side_effect = OSError('catalog unavailable')
        self.assertEqual(library.load(), self.curated)
        self.assertEqual(library.stats()['total'], 1)

    def test_discovery_runs_outside_lock_for_cold_and_cached_loads(self):
        acquired = []
        def discovered():
            available = library._LOCK.acquire(blocking=False)
            acquired.append(available)
            if available:
                library._LOCK.release()
            return self.discovered
        self.module.sources.side_effect = discovered
        library.load(force=True)
        library.load()
        self.assertEqual(acquired, [True, True])

    def test_stats_count_current_distinct_merged_hosts(self):
        self.discovered.append(source('www.curated.example.', 'Duplicate'))
        report = library.stats()
        self.assertEqual(report['total'], 2)
        self.assertEqual(report['by_type'], {'marketplace': 1, 'retailer': 1})
        self.assertFalse(report['found'])
        self.module.sources.return_value = []
        self.assertEqual(library.stats()['total'], 1)


class DiscoveryRoutingTests(unittest.TestCase):
    def test_one_matching_discovery_follows_known_sources_without_claiming_domestic_delivery(self):
        known = [source(host, host, 'marketplace') for host in ('ebay.com', 'amazon.com', 'walmart.com', 'target.com', 'known-one.example', 'known-two.example')]
        for row in known:
            row.markets = 'US'
        new = source('new-floss.example', 'New Floss')
        unrelated = source('camera-only.example', 'Only Cameras')
        unrelated.category_tokens = frozenset({'cameras'})
        with patch.object(library, 'load', return_value=[*known, new, unrelated]):
            selected = library.rank_sources('dental floss', limit=6)
        self.assertEqual([row.host for row in selected[:4]], ['ebay.com', 'amazon.com', 'walmart.com', 'target.com'])
        self.assertEqual(selected[-1], new)
        self.assertEqual(len(selected), 6)
        self.assertNotIn(unrelated, selected)
        self.assertFalse(library._is_domestic(new))
        self.assertEqual(new.markets, 'USD; shipping unverified')
        self.assertTrue(library.is_shipping_unverified(new))

    def test_screened_merchants_do_not_inherit_unverified_free_shipping(self):
        import wishlist_app as app
        new = source('new-floss.example')
        with patch.object(library, 'load', return_value=[new]):
            result = app.delivered_estimate('https://new-floss.example/products/floss', 100, 10.5)
        self.assertEqual(result['delivered_total'], 116.49)
        self.assertEqual(result['shipping'], 5.99)
        self.assertIn('provisional', result['shipping_note'])
        self.assertIn('delivery eligibility unverified', result['shipping_note'])
        self.assertNotIn('free', result['shipping_note'])

    def test_lookalike_host_does_not_receive_retailer_specific_shipping(self):
        import wishlist_app as app
        with patch.object(library, 'load', return_value=[]):
            self.assertEqual(app.shipping_estimate('https://notarget.com/products/item', 40)[0], 5.99)
            self.assertEqual(app.shipping_estimate('https://target.com/products/item', 40)[0], 0)
            self.assertEqual(app.shipping_estimate('https://shop.target.com/products/item', 40)[0], 0)


if __name__ == '__main__':
    unittest.main()
