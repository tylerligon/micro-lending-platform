"""Field definitions shared by lending-form responses and service validation."""
import re


def field_definition(row):
    if row['FieldKind'] != 'Money':
        raise RuntimeError('Unsupported lending field kind')
    minimum = int(row['MinFractionDigits'])
    fraction = {
        0: r'(?:[.][0-9]{1,2})?',
        1: r'[.][0-9]{1,2}',
        2: r'[.][0-9]{2}',
    }[minimum]
    help_text = {
        0: 'Enter up to two decimal places, for example 25 or 25.50.',
        1: 'Enter at least one decimal place, for example 25.0.',
        2: 'Enter exactly two decimal places, for example 25.00.',
    }[minimum]
    return {
        'name': row['FieldCode'],
        'label': row['Label'],
        'type': 'text',
        'inputMode': 'decimal',
        'required': row['IsRequired'] == '1',
        'pattern': r'[0-9]{1,16}' + fraction,
        'maxLength': 19,
        'help': help_text,
    }


def validate_fields(fields, values):
    if values.keys() - {field['name'] for field in fields}:
        raise ValueError('Unknown lending field')
    for field in fields:
        value = values.get(field['name'], '')
        if not isinstance(value, str) or len(value) > field['maxLength']:
            raise ValueError('Invalid lending field')
        if not value and not field['required']:
            continue
        if not re.fullmatch(field['pattern'], value):
            raise ValueError('Invalid lending field')
