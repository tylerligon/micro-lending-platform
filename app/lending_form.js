/* Render the field definitions returned by Lending. Pages own action buttons and payloads. */
const LendingForm = (() => {
  function cents(value) {
    const [whole, fraction = ''] = value.split('.');
    return BigInt(whole + fraction.padEnd(2, '0'));
  }

  function render(container, fields, values = {}, {
    blank = {}, ids = {}, labelIds = {}, nativeMoney = true, codePointLength = false
  } = {}) {
    container.replaceChildren();
    for (const field of fields) {
      const label = document.createElement('label');
      label.textContent = field.label;
      if (labelIds[field.name]) label.id = labelIds[field.name];
      const control = document.createElement({select: 'select', text: 'textarea'}[field.type] || 'input');
      control.name = field.name;
      control.setAttribute('aria-label', field.label);
      if (ids[field.name]) control.id = ids[field.name];
      control.required = field.required;
      if (field.maxLength != null) {
        if (codePointLength && field.type === 'text') {
          control.addEventListener('input', () => control.setCustomValidity(
            [...control.value.trim()].length <= field.maxLength ? '' : 'Use at most ' + field.maxLength + ' characters.'
          ));
        } else {
          control.maxLength = field.maxLength;
        }
      }
      if (field.type === 'select') {
        if (!field.required || blank[field.name]) control.add(new Option(blank[field.name] || 'Select an option', ''));
        for (const option of field.options) control.add(new Option(option.label, option.value));
      }
      if (field.type === 'money') {
        control.inputMode = 'decimal';
        if (nativeMoney) {
          control.pattern = '(0|[1-9][0-9]{0,15})([.][0-9]{1,2})?';
          control.addEventListener('input', () => {
            control.setCustomValidity('');
            if (control.value && !control.validity.patternMismatch &&
                (cents(control.value) < cents(field.min) || cents(control.value) > cents(field.max))) {
              control.setCustomValidity('Enter a value between ' + field.min + ' and ' + field.max + '.');
            }
          });
        }
      }
      if (field.type === 'id' || field.type === 'version') {
        control.inputMode = 'numeric';
        control.pattern = field.type === 'id' ? '[1-9][0-9]{0,19}' : '[0-9]{1,20}';
      }
      if (['date','month'].includes(field.type)) control.type = field.type;
      if (field.type === 'boolean') {
        control.type = 'checkbox';
        control.checked = Boolean(values[field.name]);
      } else {
        control.value = values[field.name] ?? (field.type === 'select' ? control.options[0]?.value ?? '' : '');
      }
      label.append(control);
      container.append(label);
    }
  }

  async function load(form) {
    const response = await fetch('/lending-form?' + new URLSearchParams({form}));
    const fields = await response.json();
    if (!response.ok) throw fields;
    return fields;
  }

  return {render, load};
})();
