"""Translate DB field definitions and validate submitted form values."""
from collections import defaultdict
from decimal import Decimal
import re

from admin_console import ActionError


def form_fields(fields, choices):
    options = defaultdict(list)
    for item in choices:
        options[item['IndicatorCode']].append({'value': item['ValueCode'], 'label': item['Label']})
    forms = defaultdict(list)
    for field in fields:
        forms[field['FormCode']].append({
            'name': field['FieldCode'], 'label': field['Label'], 'type': field['FieldType'],
            'required': bool(int(field['IsRequired'])), 'maxLength': int(field['MaxLength']) if field['MaxLength'] is not None else None,
            'min': str(field['MinAmount']) if field['MinAmount'] is not None else None,
            'max': str(field['MaxAmount']) if field['MaxAmount'] is not None else None,
            'options': options[field['IndicatorCode']],
        })
    return forms


def validate(fields, data, extra=()):
    if data.keys() - {field['name'] for field in fields} - set(extra):
        raise ValueError('Unexpected input')
    result = {}
    for field in fields:
        name = field['name']
        value = data.get(name, '')
        if field['type'] == 'boolean':
            if type(value) is not bool:
                raise ActionError('INVALID_FIELD', 422, details={'field': name})
            result[name] = value
            continue
        valid = isinstance(value, str)
        if valid:
            if field['type'] != 'select':
                value = value.strip()
            if not value and not field['required']:
                result[name] = value
                continue
            if field['type'] == 'select':
                valid = value in {option['value'] for option in field['options']}
            elif field['type'] == 'money':
                valid = bool(re.fullmatch(r'(0|[1-9][0-9]{0,15})(\.[0-9]{1,2})?', value))
                if valid:
                    amount = Decimal(value)
                    valid = Decimal(field['min']) <= amount <= Decimal(field['max'])
                    value = format(amount, '.2f')
            elif field['type'] in ('id', 'version'):
                pattern = r'[1-9][0-9]{0,19}' if field['type'] == 'id' else r'[0-9]{1,20}'
                valid = bool(re.fullmatch(pattern, value)) and int(value) < 2**64
                valid = valid and len(value) <= field['maxLength']
            else:
                valid = bool(value) and len(value) <= field['maxLength']
        if not valid:
            raise ActionError('INVALID_FIELD', 422, details={'field': name})
        result[name] = value
    return result


def current_fields(db, form):
    rows = db.delegated('lending_form', form)
    fields = {row['FieldCode']: row for row in rows}
    if not fields:
        raise ActionError('INTEGRITY_FAILURE', 503)
    choices = ({'IndicatorCode': row['IndicatorCode'], 'ValueCode': row['ValueCode'], 'Label': row['ValueLabel']}
               for row in rows if row['ValueCode'] is not None)
    return form_fields(fields.values(), choices)[form]
