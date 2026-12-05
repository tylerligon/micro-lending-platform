"""Scoped borrower loan and repayment reads through the Lending runtime."""
from datetime import datetime
import re
import secrets

from admin_console import literal
from page_cursor import make_cursor, read_cursor, utc


def normalize_times(row):
    for name in ('AsOfUtc', 'ActivatedAt', 'CompletedAt', 'PostedAt', 'LastEvaluatedAt'):
        if row.get(name):
            row[name] = utc(datetime.fromisoformat(row[name]))
    return row


def make_borrower_loan_reader():
    key = secrets.token_bytes(32)

    def read(database, loan_id, filters):
        allowed = {'beforePayment'} if loan_id is not None else {'before'}
        if filters.keys() - allowed or any(len(values) != 1 for values in filters.values()):
            raise ValueError('Unsupported loan filter')
        if loan_id is not None and not 0 < loan_id < 2**64:
            raise ValueError('Invalid loan ID')
        before = filters.get('before', [None])[0]
        before_time, before_id = read_cursor(key, before, database.actor) if before is not None else (None, None)
        payment = filters.get('beforePayment', [None])[0]
        if payment is not None and (not re.fullmatch(r'[0-9]{1,10}', payment) or not 0 < int(payment) < 2**32):
            raise ValueError('Invalid repayment cursor')

        args = ','.join(map(literal, (loan_id, before_time, before_id, int(payment) if payment else None)))
        meta, result, *detail = database.query(f'CALL sp_borrower_loans({args});', result_sets=True)
        response = normalize_times(meta[0])
        if loan_id is None:
            next_before = None
            if len(result) > 20:
                last = result[19]
                next_before = make_cursor(key, datetime.fromisoformat(last['ActivatedAt']),
                                          last['LoanID'], database.actor)
            return {**response, 'loans': [normalize_times(row) for row in result[:20]], 'nextBefore': next_before}

        schedule, history = detail
        loan = normalize_times(result[0])
        payment = None
        if loan.pop('CanPost') == '1':
            terms, = database.query(f'CALL sp_repayment_form_terms({literal(loan_id)},NULL,NULL,NULL);')
            payment = {'label':terms['Label'], 'required':terms['IsRequired'] == '1', 'min':'0.01', 'max':loan['OutstandingPrincipal'],
                       'revision':terms['Revision'], 'minFractionDigits':int(terms['MinFractionDigits'])}
        return {**response, 'loan':loan, 'schedule':schedule, 'payment':payment,
                'repayments':[normalize_times(row) for row in history[:10]],
                'nextBeforePayment':history[9]['RepaymentNumber'] if len(history) > 10 else None}

    return read
