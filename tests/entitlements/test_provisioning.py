"""Initial setup decisions without contacting MySQL or using real credentials."""
import sys
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).parents[2] / 'app'))
from provision_admin import DEMO_ACCOUNTS, prompt_hash, provision, setup_demo


def accounts(encoded='fixture-not-a-login'):
    return [{'UserID': str(user), 'LoginName': login, 'PasswordHash': encoded}
            for user, login, _ in DEMO_ACCOUNTS]


class ProvisioningTests(unittest.TestCase):
    def test_rerun_never_prompts_or_writes_existing_credentials(self):
        db, prompt = Mock(), Mock()
        with patch('provision_admin.account', side_effect=accounts('scrypt$existing')):
            setup_demo(db, prompt=prompt, report=Mock())
        prompt.assert_not_called()
        db.query.assert_not_called()

    def test_partial_setup_resumes_only_missing_accounts(self):
        rows = accounts()
        rows[0]['PasswordHash'] = rows[2]['PasswordHash'] = 'scrypt$existing'
        prompt = Mock(return_value='scrypt$new')
        with patch('provision_admin.account', side_effect=rows), \
                patch('provision_admin.provision') as write:
            setup_demo(Mock(), prompt=prompt, report=Mock())
        self.assertEqual(prompt.call_args_list[0].args, ('demo2', 'Lender'))
        self.assertEqual(prompt.call_args_list[1].args, ('demo6', 'Auditor'))
        self.assertEqual([call.args[1] for call in write.call_args_list], [2, 6])

    def test_wrong_seed_identity_or_unknown_hash_stops_before_any_write(self):
        for field, value in (('LoginName', 'another-user'), ('PasswordHash', 'unknown-format')):
            with self.subTest(field=field):
                rows = accounts()
                rows[-1][field] = value
                prompt = Mock()
                with patch('provision_admin.account', side_effect=rows), \
                        patch('provision_admin.provision') as write:
                    with self.assertRaises(ValueError):
                        setup_demo(Mock(), prompt=prompt, report=Mock())
                prompt.assert_not_called()
                write.assert_not_called()

    def test_mismatched_confirmation_never_hashes_password(self):
        with patch('getpass.getpass', side_effect=['private first', 'different']), \
                patch('provision_admin.hash_password') as encode:
            with self.assertRaises(ValueError):
                prompt_hash('demo1', 'Borrower')
        encode.assert_not_called()

    def test_interrupt_retains_completed_accounts_and_stops_remaining_work(self):
        with patch('provision_admin.account', side_effect=accounts()), \
                patch('provision_admin.provision') as write:
            with self.assertRaises(KeyboardInterrupt):
                setup_demo(Mock(), prompt=Mock(side_effect=['scrypt$new', KeyboardInterrupt()]), report=Mock())
        self.assertEqual(write.call_count, 1)
        self.assertEqual(write.call_args.args[1], 1)

    def test_changed_account_is_not_reported_as_provisioned(self):
        db = Mock()
        db.query.return_value = [{'changed': '0'}]
        with self.assertRaisesRegex(ValueError, 'account changed'):
            provision(db, 1, 'Borrower', 'fixture-not-a-login', 'scrypt$new')


if __name__ == '__main__':
    unittest.main()
