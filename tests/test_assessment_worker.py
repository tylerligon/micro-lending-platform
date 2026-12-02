import unittest
from unittest.mock import Mock
from app.assessment import assess_request


class AssessmentWorkerTests(unittest.TestCase):
    def setup_connection(self, completed=None):
        cursor = Mock()
        cursor.fetchone.side_effect = [
            (b'income', b'obligations', b'burden', 7, completed, '0'*32), (7, 'Pass')]
        cursor.description = [('EvaluationID',), ('Result',)]
        cursor.nextset.return_value = None
        connection = Mock()
        connection.cursor.return_value = cursor
        return connection, cursor

    def test_uses_only_submission_envelopes(self):
        connection, cursor = self.setup_connection()
        decrypt = Mock(side_effect=['500', '100', '200'])
        self.assertEqual(assess_request(connection, 4, decrypt)['Result'], 'Pass')
        self.assertEqual([c.args[0] for c in decrypt.call_args_list],
                         [b'income', b'obligations', b'burden'])
        self.assertEqual(decrypt.call_args_list[0].kwargs,
                         dict(request_id=4, context_hex='0'*32, field='SubmittedIncomeCipher'))
        self.assertNotIn('BorrowerProfile', cursor.execute.call_args_list[0].args[0])
        self.assertEqual(cursor.execute.call_args_list[1].args[1],
                         (4, b'income', b'obligations', b'burden', '500', '100', '200'))
        cursor.close.assert_called_once()

    def test_invalid_cipher_never_calls_assessment(self):
        connection, cursor = self.setup_connection()
        with self.assertRaises(ValueError):
            assess_request(connection, 4, Mock(side_effect=ValueError('Invalid cipher')))
        self.assertEqual(cursor.execute.call_args_list[1].args,
                         ('CALL sp_abort_assessment_cipher()',))
        self.assertFalse(any('CALL sp_assess_request' in c.args[0]
                             for c in cursor.execute.call_args_list))
        connection.rollback.assert_called_once()
        cursor.close.assert_called_once()

    def test_completed_retry_needs_no_decryption(self):
        connection, cursor = self.setup_connection(completed='2026-12-02')
        decrypt = Mock()
        assess_request(connection, 4, decrypt)
        decrypt.assert_not_called()
        self.assertEqual(cursor.execute.call_args_list[1].args[1][-3:], (None, None, None))


class EnvelopeTests(unittest.TestCase):
    def test_authentication_and_binding(self):
        import json
        import os
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        from app.financial_envelopes import snapshot_decryptor
        key = AESGCM.generate_key(bit_length=256)
        decrypt = snapshot_decryptor({'k': key})
        context = '0'*32
        for table, binding, field in (
            ('LoanRequest','4','SubmittedIncomeCipher'),
            ('RequestEvaluation',f'4/Submission/{context}','PlatformBurdenCipher')):
            nonce = os.urandom(12)
            aad = json.dumps([table,binding,field],separators=(',', ':')).encode()
            envelope = b'ML1\x01k' + nonce + AESGCM(key).encrypt(nonce,b'200.00',aad)
            args = dict(request_id=4,context_hex=context,field=field)
            self.assertEqual(decrypt(envelope,**args),'200.00')
            for wrong in (b'placeholder', envelope[:-1], envelope[:-1]+bytes([envelope[-1]^1])):
                with self.assertRaises(ValueError):
                    decrypt(wrong,**args)
            with self.assertRaises(ValueError):
                decrypt(envelope,**{**args,'request_id':5})
            with self.assertRaises(ValueError):
                snapshot_decryptor({'other':key})(envelope,**args)
            if field == 'PlatformBurdenCipher':
                with self.assertRaises(ValueError):
                    decrypt(envelope,**{**args,'context_hex':'1'*32})


if __name__ == '__main__':
    unittest.main()
