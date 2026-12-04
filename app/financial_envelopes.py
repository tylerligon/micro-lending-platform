"""TDD ML1 reader for a trusted service with an externally supplied key ring."""
import json
import re
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def snapshot_decryptor(keys):
    """Return a field-bound reader. Keys stay in memory and are never logged."""
    ring = dict(keys)
    if not ring or any(not isinstance(k, str) or not k.isascii() or not k
                       or len(k) > 255 or not isinstance(v, bytes) or len(v) != 32
                       for k, v in ring.items()):
        raise ValueError('A valid AES-256 key ring is required')

    def decrypt(envelope, *, request_id, context_hex, field):
        try:
            if field in ('SubmittedIncomeCipher', 'SubmittedObligationsCipher'):
                table, binding = 'LoanRequest', str(request_id)
            elif field == 'PlatformBurdenCipher' and re.fullmatch('[0-9a-f]{32}', context_hex):
                table, binding = 'RequestEvaluation', f'{request_id}/Submission/{context_hex}'
            else:
                raise ValueError()
            return decrypt_envelope(ring, envelope, table, binding, field)
        except (ValueError, KeyError, TypeError, InvalidTag):
            raise ValueError('Invalid authenticated financial envelope') from None
    return decrypt


def decrypt_envelope(keys, envelope, table, binding, field):
    """Open an ML1 amount for exactly one table, record and column."""
    try:
        if not isinstance(envelope, bytes) or not 33 <= len(envelope) <= 128 or envelope[:3] != b'ML1':
            raise ValueError()
        end = 4 + envelope[3]
        if envelope[3] == 0 or len(envelope) < end + 28:
            raise ValueError()
        key_id = envelope[4:end].decode('ascii')
        aad = json.dumps([table, str(binding), field], separators=(',', ':')).encode()
        value = AESGCM(keys[key_id]).decrypt(envelope[end:end+12], envelope[end+12:], aad).decode('ascii')
        if not re.fullmatch(r'(0|[1-9][0-9]{0,15})\.[0-9]{2}', value):
            raise ValueError()
        return value
    except (ValueError, KeyError, TypeError, InvalidTag):
        raise ValueError('Invalid authenticated financial envelope') from None


def encrypt_envelope(key_id, key, table, binding, field, value):
    """Seal one canonical amount using the same ML1 format as submission."""
    from secrets import token_bytes

    if not re.fullmatch(r'(0|[1-9][0-9]{0,15})\.[0-9]{2}', value):
        raise ValueError('Invalid envelope amount')
    key_name = key_id.encode('ascii')
    nonce = token_bytes(12)
    aad = json.dumps([table, str(binding), field], separators=(',', ':')).encode()
    envelope = (b'ML1' + bytes([len(key_name)]) + key_name + nonce
                + AESGCM(key).encrypt(nonce, value.encode('ascii'), aad))
    if not 33 <= len(envelope) <= 128:
        raise ValueError('Invalid envelope size')
    return envelope
