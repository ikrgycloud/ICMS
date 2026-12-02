"""Bank field validation shared by faculty onboarding and salary payment."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from isolated_test_environment import prepare
prepare()
import unittest
from fastapi import HTTPException
from payroll_service import validate_bank_details


class BankDetailsTests(unittest.TestCase):
    def test_valid_formats_and_normalization(self):
        for code in ('SBIN0001234', 'HDFC0001234', 'ABCD0ABC123', '  sbin0001234  '):
            with self.subTest(code=code):
                self.assertEqual(validate_bank_details(' 00123456789 ', code, purpose='onboarding'), ('00123456789', code.strip().upper()))

    def test_invalid_codes_fail_before_account_creation_with_context(self):
        for code in ('', 'SBIN001234', 'SBIN00012345', 'SBINO001234', '12340001234', 'SBIN0 01234', 'SBIN0@01234'):
            with self.subTest(code=code), self.assertRaises(HTTPException) as caught:
                validate_bank_details('1234567890', code, purpose='onboarding')
            self.assertEqual(caught.exception.status_code, 422)
            self.assertIn('before creating the faculty account', caught.exception.detail)
            self.assertNotIn('paying salary', caught.exception.detail)

    def test_account_format_preserves_leading_zeroes(self):
        self.assertEqual(validate_bank_details('0012345', 'SBIN0001234')[0], '0012345')
        for account in ('', '1234', '1' * 36, '123 456', '123-456'):
            with self.subTest(account=account), self.assertRaises(HTTPException):
                validate_bank_details(account, 'SBIN0001234')

    def test_payroll_keeps_salary_context(self):
        with self.assertRaises(HTTPException) as caught:
            validate_bank_details('1234567890', 'invalid')
        self.assertIn('before paying salary', caught.exception.detail)


if __name__ == '__main__':
    unittest.main()
