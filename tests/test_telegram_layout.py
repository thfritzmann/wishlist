"""Make original/new prices readable without interpreting arrows or ordering."""
import unittest
import telegram_format


class TelegramLayoutTests(unittest.TestCase):
    def event(self):
        return dict(title='Dental floss', old_price=20, price=16, old_total=25, total=21,
                    quantity=1, stock='In stock', verified_at='2026-12-13 07:00 Central',
                    url='https://shop.example/products/floss')

    def test_original_and_new_prices_are_separate_adjacent_labeled_lines(self):
        message = telegram_format.price_message(self.event())
        self.assertIn('Original price: $20.00\nNew price: $16.00\n', message)
        self.assertIn('Price change: -$4.00 (-20.00%)', message)
        self.assertIn('Original delivered total: $25.00\nNew delivered total: $21.00\n', message)
        self.assertIn('Original = previous verified price.', message)
        self.assertTrue(message.endswith(self.event()['url']))

    def test_daily_details_use_the_same_original_new_layout(self):
        message = telegram_format.daily_message('2026-12-13',
                    dict(checked=1, verified=1, up=0, down=1, changes=[self.event()]),
                    dict(total_sites=300, new_24h=4))
        self.assertIn('Original price: $20.00\nNew price: $16.00\n', message)
        self.assertIn('Original delivered total: $25.00\nNew delivered total: $21.00\n', message)
        self.assertIn('Shopping sites: 300; added in 24h: 4', message)

    def test_daily_catalog_unavailable_is_distinct_from_verified_zero_for_all_aliases(self):
        for catalog in (None, {}, {'total': None, 'new_today': 'unavailable'},
                        {'total_sites': None, 'new_24h': None, 'new_sites': 4}):
            with self.subTest(catalog=catalog):
                message = telegram_format.daily_message('2026-12-13', {}, catalog)
                self.assertIn('Shopping sites: unavailable;', message)
                label = 'added in 24h' if catalog and 'new_24h' in catalog else 'new today'
                self.assertIn(f'{label}: unavailable', message)
        for total in ('total', 'sites_total', 'total_sites'):
            for additions in ('new_today', 'new_sites', 'new', 'new_24h'):
                with self.subTest(total=total, additions=additions):
                    message = telegram_format.daily_message('2026-12-13', {}, {total: 0, additions: 0})
                    label = 'added in 24h' if additions == 'new_24h' else 'new today'
                    self.assertIn(f'Shopping sites: 0; {label}: 0', message)

    def test_new_source_alert_states_source_previous_price_savings_and_history(self):
        message = telegram_format.source_price_message(dict(
            product='Mint dental floss', source_host='newshop.com', price=100.0, new_total=105.99,
            old_total=150.0, quantity=2, match='exact product match',
            checked_at='2026-12-20T12:00:00+00:00',
            offer_url='https://newshop.com/products/mint-floss'))
        self.assertIn('Better price found at a new library source: Mint dental floss', message)
        self.assertIn('New source: newshop.com', message)
        self.assertIn('Price at source: $100.00 each -> $105.99 delivered', message)
        self.assertIn('Previous best: $150.00 delivered', message)
        self.assertIn('Savings: $44.01', message)
        self.assertIn('Match: exact product match', message)
        self.assertTrue(message.endswith(
            'https://newshop.com/products/mint-floss\nAdded to History as a tracked offer.'))
