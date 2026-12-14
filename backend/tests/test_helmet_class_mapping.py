import unittest

from modules.helmet_detection import (
    is_confirmed_violation,
    normalize_model_class,
)
from modules.violation_logic import normalize_violation_type


class HelmetClassMappingTests(unittest.TestCase):
    def test_nutshell_means_improper_helmet_violation(self):
        self.assertEqual(normalize_model_class('Nutshell'), 'improper_helmet')
        self.assertEqual(
            normalize_model_class('nutshell_helmet'), 'improper_helmet')

    def test_legacy_value_is_canonicalized_before_database_storage(self):
        self.assertEqual(
            normalize_violation_type('Nutshell'), 'improper_helmet')

    def test_no_helmet_means_no_helmet_violation(self):
        self.assertEqual(normalize_model_class('no_helmet'), 'no_helmet')
        self.assertEqual(normalize_model_class('no-helmet'), 'no_helmet')

    def test_helmet_means_compliant_with_helmet(self):
        self.assertEqual(normalize_model_class('helmet'), 'with_helmet')
        self.assertEqual(normalize_model_class('with-helmet'), 'with_helmet')

    def test_temporary_nutshell_priority_reclassifies_ambiguous_helmet(self):
        self.assertEqual(
            normalize_model_class('helmet', prioritize_nutshell=True),
            'improper_helmet')
        # Explicit classes remain unchanged in temporary mode.
        self.assertEqual(
            normalize_model_class('no_helmet', prioritize_nutshell=True),
            'no_helmet')

    def test_nutshell_is_confirmed_at_reviewed_camera_threshold(self):
        self.assertTrue(is_confirmed_violation(
            normalize_model_class('Nutshell'), 0.55,
            ['improper_helmet'], {'improper_helmet': 0.55}))
        self.assertFalse(is_confirmed_violation(
            normalize_model_class('Nutshell'), 0.54,
            ['improper_helmet'], {'improper_helmet': 0.55}))

    def test_explicit_improper_helmet_remains_improper(self):
        self.assertEqual(
            normalize_model_class('improper-helmet'), 'improper_helmet')
        self.assertEqual(
            normalize_violation_type('improper helmet'), 'improper_helmet')

    def test_low_confidence_improper_helmet_is_not_a_violation(self):
        self.assertFalse(is_confirmed_violation(
            'Nutshell', 0.65, ['no_helmet', 'Nutshell'],
            {'no_helmet': 0.50, 'improper_helmet': 0.75}))

    def test_strong_improper_helmet_is_a_violation(self):
        self.assertTrue(is_confirmed_violation(
            'Nutshell', 0.80, ['no_helmet', 'Nutshell'],
            {'no_helmet': 0.50, 'improper_helmet': 0.75}))

    def test_no_helmet_keeps_lower_threshold(self):
        self.assertTrue(is_confirmed_violation(
            'no_helmet', 0.52, ['no_helmet', 'Nutshell'],
            {'no_helmet': 0.50, 'improper_helmet': 0.75}))

    def test_with_helmet_never_becomes_violation(self):
        self.assertFalse(is_confirmed_violation(
            'helmet', 0.99, ['no_helmet', 'Nutshell'],
            {'no_helmet': 0.50, 'improper_helmet': 0.75}))


if __name__ == '__main__':
    unittest.main()
