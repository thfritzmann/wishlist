import copy
import unittest
from similar_identity import is_original_product

A = "https://one.example/products/source123"
B = "https://two.example/products/candidate456"
VALID = "194644227531"

def rec(url, **values):
    return {"url": url, **values}

class OriginalIdentityTests(unittest.TestCase):
    def test_exact_listing_even_without_metadata(self):
        self.assertTrue(is_original_product(rec(A), [rec(A)]))

    def test_retailer_listing_alias(self):
        original = rec("https://www.amazon.com/dp/B012345678?tag=one")
        candidate = rec("https://www.amazon.com/gp/product/B012345678?tag=two")
        self.assertTrue(is_original_product(candidate, [original]))

    def test_different_variant_selectors_on_same_family(self):
        self.assertFalse(is_original_product(rec(A + "?variant=blue"), [rec(A + "?variant=red")]))

    def test_global_gtin_matches_other_seller_and_length(self):
        original = rec(A, identifiers={"gtin12": VALID})
        candidate = rec(B, identifiers={"gtin14": "00" + VALID})
        self.assertTrue(is_original_product(candidate, [original]))

    def test_invalid_check_digit_is_not_a_global_identifier(self):
        bad = VALID[:-1] + "2"
        self.assertFalse(is_original_product(rec(B, identifiers={"upc": bad}), [rec(A, identifiers={"upc": bad})]))

    def test_explicit_pack_counts_remain_distinct(self):
        original = rec(A, identifiers={"gtin12": VALID}, variants={"pack": 1})
        candidate = rec(B, identifiers={"gtin12": VALID}, variants={"pack": 3})
        self.assertFalse(is_original_product(candidate, [original]))

    def test_multipack_title_is_not_the_original_single_pack(self):
        original = rec(A, title="Acme dental floss 55 yd", identifiers={"gtin12": VALID})
        candidate = rec(B, title="Acme dental floss 55 yd 3-Pack", identifiers={"gtin12": VALID})
        self.assertFalse(is_original_product(candidate, [original]))

    def test_explicit_size_and_flavor_conflicts(self):
        original = rec(A, identifiers={"upc": VALID}, variants={"size": "55yd", "flavor": "mint"})
        candidate = rec(B, identifiers={"upc": VALID}, variants={"size": "30yd", "flavor": "coconut"})
        self.assertFalse(is_original_product(candidate, [original]))

    def test_one_sided_variant_is_ambiguous_parent_gtin(self):
        original = rec(A, identifiers={"upc": VALID})
        candidate = rec(B, identifiers={"upc": VALID}, variants={"color": "red"})
        self.assertFalse(is_original_product(candidate, [original]))

    def test_manufacturer_model_and_brand_identity(self):
        original = rec(A, brand={"name": "ACME"}, identifiers={"model": "AB-100"})
        candidate = rec(B, brand="Acme", identifiers={"mpn": "ab100"})
        self.assertTrue(is_original_product(candidate, [original]))

    def test_retaler_local_sku_is_not_global_identity(self):
        self.assertFalse(is_original_product(rec(B, identifiers={"sku": "STORE1"}), [rec(A, identifiers={"sku": "STORE1"})]))

    def test_generic_category_and_brand_do_not_prove_identity(self):
        self.assertFalse(is_original_product(rec(B, title="Dental floss", brand="Acme"), [rec(A, title="Dental floss", brand="Acme")]))

    def test_empty_and_missing_values_do_not_match(self):
        self.assertFalse(is_original_product({}, [{}]))
        self.assertFalse(is_original_product(rec(B), []))
        self.assertFalse(is_original_product(rec(B), [rec(A)]))

    def test_matching_variant_facts_resolve_one_sellers_query_selector(self):
        original = rec(A + '?variant=red', identifiers={'upc': VALID}, variants={'color': 'red'})
        candidate = rec(B, identifiers={'gtin14': '00' + VALID}, variants={'color': 'red'})
        self.assertTrue(is_original_product(candidate, [original]))

    def test_different_local_variant_ids_across_sellers_are_not_global_conflicts(self):
        original = rec(A + '?variant=12345', identifiers={'upc': VALID}, variants={'size': '55yd'})
        candidate = rec(B + '?variant=98765', identifiers={'upc': VALID}, variants={'size': '55yd'})
        self.assertTrue(is_original_product(candidate, [original]))

    def test_one_sided_selector_without_variant_facts_stays_ambiguous(self):
        original = rec(A + '?variant=red', identifiers={'upc': VALID})
        candidate = rec(B, identifiers={'upc': VALID})
        self.assertFalse(is_original_product(candidate, [original]))

    def test_records_are_not_mutated(self):
        original = rec(A, identifiers={"upc": VALID}, variants={"size": "55yd"})
        candidate = rec(B, identifiers={"upc": VALID}, variants={"size": "55yd"})
        before = copy.deepcopy((candidate, [original]))
        self.assertTrue(is_original_product(candidate, [original]))
        self.assertEqual((candidate, [original]), before)

if __name__ == "__main__":
    unittest.main()
