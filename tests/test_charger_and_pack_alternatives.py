"""Observed functional-substitute errors, using synthetic offline merchant facts."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import wishlist_app as app


def merchant(url, title, price=25.99, **extra):
    return {'url': url, 'title': title, 'page_title': title, 'brand': 'Anker',
            'price_value': price, 'currency': 'USD', 'price_status': 'verified',
            'verification_state': 'merchant', 'availability': 'In stock',
            'identifiers': {}, 'variants': {}, 'quantity': 1, **extra}


WALL = merchant('https://www.anker.com/products/a2147', 'Anker 30W USB-C Wall Charger',
                15.99, availability='Out of stock')
BANK = merchant('https://merchant.example/products/power-bank',
                'Anker Nano Power Bank, 10,000mAh 30W Portable Charger, Built-in USB-C Cable | '
                '30W Recharging and Output, USB-C and USB-A Ports, for iPhone 17/16/15 Series, '
                'MacBook, Galaxy, AirPods, and More', 49.99)
BOARD = merchant('https://store-usa.arduino.cc/products/nano-every?variant=40377134678223',
                 'Arduino Nano EveryDefault Title', 12.90, brand='Arduino',
                 verification_state='unknown', price_status='unverified')
PACK = merchant('https://merchant.example/products/arduino-nano-every-pack',
                'Arduino Nano Every - Pack', 72.60, brand='Arduino')


class ChargerAndPackAlternativeTests(unittest.TestCase):
    def offer(self, original, candidate, label='alternative'):
        return app._offer_from_evidence(candidate['url'], candidate, original, 0, label)

    def test_power_bank_and_wall_charger_are_not_reciprocal_substitutes(self):
        for original, candidate in ((WALL, BANK), (BANK, {**WALL, 'availability': 'In stock'})):
            with self.subTest(original=original['title']):
                self.assertFalse(app._alternative_relevant(original, candidate))
                self.assertIsNone(self.offer(original, candidate))

    def test_portable_power_bank_can_still_have_a_distinct_power_bank_alternative(self):
        other = merchant('https://other.example/products/bank', 'Other Powerbank Battery Portable Charger', 30)
        self.assertTrue(app._alternative_relevant(BANK, other))
        self.assertIsNotNone(self.offer(BANK, other))

    def test_plain_45w_same_offer_and_distinct_65w_wall_charger_still_pass_all_gates(self):
        original = merchant('https://www.eufy.com/products/a2692-45w-usb-c-fast-charger',
                            'Anker Nano Charger (45W) with USB-C to USB-C Cable',
                            identifiers={'gtin12': '194644227531'})
        same = {**original, 'url': 'https://www.anker.com/products/a2692'}
        self.assertIsNotNone(self.offer(original, same, 'same'))
        alternative = merchant('https://merchant.example/products/nano-neo',
                               'Anker Nano Neo USB-C Wall Charger 65W', 19.99,
                               identifiers={'gtin12': '194644300920'})
        self.assertIsNotNone(self.offer(original, alternative))
        for changes in ({'currency': 'EUR'}, {'availability': 'Out of stock'}, {'verification_state': 'lead'}):
            with self.subTest(changes=changes):
                self.assertIsNone(self.offer(original, {**alternative, **changes}))

    def test_same_base_board_repackaging_is_not_a_different_product(self):
        for title in ('Arduino Nano Every - Pack', 'Arduino Nano Every (3-Pack)', 'Arduino Nano Every Pack of 3'):
            candidate = {**PACK, 'title': title, 'page_title': title}
            with self.subTest(title=title):
                self.assertFalse(app._alternative_relevant(BOARD, candidate))
                self.assertFalse(app._alternative_relevant(candidate, BOARD))
                self.assertIsNone(self.offer(BOARD, candidate))

    def test_distinct_board_models_and_usb_c_compatible_variant_remain_eligible(self):
        for title in ('Arduino Uno Rev3', 'Arduino Nano 33 BLE'):
            candidate = merchant('https://merchant.example/products/other-board', title, brand='Arduino')
            with self.subTest(title=title):
                self.assertIsNotNone(self.offer(BOARD, candidate))
        pico = merchant('https://www.adafruit.com/product/4864', 'Raspberry Pi Pico RP2040', 4, brand='Raspberry Pi')
        compatible = merchant('https://merchant.example/products/compatible-board',
                              '3-Pack USB-C Raspberry Pi Pico Compatible RP2040 Board pre-soldered Pink ENIG', 12,
                              brand='Other')
        offer = self.offer(pico, compatible)
        self.assertIsNotNone(offer)
        self.assertEqual(offer['price_value'], 12, 'Use the complete quoted pack price; never divide it into an invented per-board price')

    def test_model_repair_and_autofill_cannot_reintroduce_either_invalid_substitute(self):
        for original, candidate in ((WALL, BANK), (BOARD, PACK)):
            with self.subTest(original=original['title']):
                cache = {original['url']: original, candidate['url']: candidate}
                text = (f'- [Requested product]({original["url"]})\n'
                        f'    - Alternative product: [Wrong substitute]({candidate["url"]}) — $1.00 -> $1.00 delivered\n')
                repaired = app.repair_options(text, 0, '60646', evidence=[original], evidence_cache=cache)
                self.assertNotIn(candidate['url'], repaired)
                with patch.object(app, '_find_cheaper_options', return_value={'alternative_options': [candidate]}):
                    filled = app.auto_fill_cheaper_options(repaired, [original], 0, '60646', evidence_cache=cache)
                self.assertNotIn(candidate['url'], filled)


if __name__ == '__main__':
    unittest.main()
