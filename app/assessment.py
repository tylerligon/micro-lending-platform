"""FR-08 trusted worker entry point; no HTTP route or placeholder decryptor.

Call assess_request on a dedicated autocommit DB-API connection after submission
commits, or from a poller of Submitted requests. See docs/Assessment.md.
"""

from contextlib import suppress


def assess_request(connection, request_id, decrypt_snapshot):
    """Decrypt only frozen envelopes, then atomically finish their evaluation.

    decrypt_snapshot(envelope, *, request_id, context_hex, field) must return
    authenticated decimal text, rejecting malformed/unauthenticated ciphertext.
    The deployment supplies this callable and the dedicated service connection.
    Never pass financial values or this callable from an HTTP client.
    """
    if not callable(decrypt_snapshot):
        raise ValueError('A trusted authenticated snapshot decryptor is required')
    cursor = connection.cursor()
    try:
        cursor.execute('CALL sp_prepare_assessment(%s)', (request_id,))
        row = cursor.fetchone()
        if row is None:
            raise ValueError('No retained submission evaluation')
        income, obligations, burden, evaluation_id, completed, context_hex = row
        while cursor.nextset():
            pass
        values = [None, None, None]
        if completed is None:
            try:
                values = [decrypt_snapshot(envelope, request_id=request_id,
                           context_hex=context_hex, field=field)
                          for envelope, field in zip((income, obligations, burden),
                              ('SubmittedIncomeCipher', 'SubmittedObligationsCipher',
                               'PlatformBurdenCipher'))]
            except ValueError as error:
                try:
                    cursor.execute('CALL sp_abort_assessment_cipher()')
                    while cursor.nextset():
                        pass
                except Exception as audit_error:
                    error.add_note('Could not confirm durable assessment failure audit')
                    raise error from audit_error
                raise
        cursor.execute('CALL sp_assess_request(%s,%s,%s,%s,%s,%s,%s)',
                       (request_id, income, obligations, burden, *values))
        columns = [column[0] for column in cursor.description]
        result = dict(zip(columns, cursor.fetchone()))
        while cursor.nextset():
            pass
        return result
    except Exception:
        try:
            connection.rollback()
            cursor.execute('SET @ml_assessment_request=NULL')
        except Exception:
            # Discard a connection whose cleanup failed without masking the original error.
            with suppress(Exception):
                connection.close()
        raise
    finally:
        with suppress(Exception):
            cursor.close()
