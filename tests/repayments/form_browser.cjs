const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const [url, password] = process.argv.slice(2);
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN || undefined, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1024, height: 768}});
    await page.goto(url + '/borrower/repayments');
    await page.getByRole('textbox', {name: 'Login'}).fill('fiction71');
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', {name: 'Sign in'}).click();
    const amount = page.getByLabel('Repayment amount (USD)', {exact: true});
    await amount.waitFor();
    assert.deepEqual(await page.locator('#loan option').evaluateAll(options => options.map(option => option.value)),
      ['4101', '4102', '4104']);
    assert.match(await page.locator('#balance').innerText(), /\$350\.00/);
    assert.match(await page.locator('#help-amount').innerText(), /up to two/);
    await amount.fill('0.001');
    assert.equal(await amount.evaluate(input => input.validity.patternMismatch), true);
    await amount.fill('350');
    assert.equal(await amount.evaluate(input => input.validity.valid), true);

    const commands = readline.createInterface({input: process.stdin});
    const [proceed] = await Promise.all([
      new Promise(resolve => commands.once('line', resolve)),
      process.stdout.write('READY_FOR_METADATA\n')
    ]);
    commands.close();
    assert.equal(proceed, 'updated');

    const postPath = '**/api/v1/loans/4101/repayments';
    const postResponse = page.waitForResponse(response => response.url().endsWith('/4101/repayments'));
    await page.getByRole('button', {name: 'Post repayment'}).click();
    assert.equal((await postResponse).status(), 409);
    await page.getByText('The form has changed.', {exact: false}).waitFor();
    assert.equal(await page.getByRole('heading', {name: 'Repayment posted'}).isVisible(), false);
    await page.getByRole('button', {name: 'Refresh form'}).click();
    await page.getByText('Enter exactly two decimal places', {exact: false}).waitFor();
    await amount.fill('350');
    assert.equal(await amount.evaluate(input => input.validity.patternMismatch), true);
    await amount.fill('350.00');

    let original;
    let originalBody;
    await page.route(postPath, async route => {
      const response = await route.fetch();
      original = route.request().headers()['idempotency-key'];
      assert.equal(response.status(), 201);
      originalBody = await response.text();
      await route.abort();
    }, {times: 1});
    await page.getByRole('button', {name: 'Post repayment'}).click();
    await page.getByText('The repayment result is unknown.', {exact: false}).waitFor();
    assert.equal(await page.getByRole('heading', {name: 'Repayment posted'}).isVisible(), false);
    await page.reload();
    const retry = page.waitForResponse(response => response.url().endsWith('/4101/repayments'));
    await page.getByRole('button', {name: 'Check result / retry same payment'}).click();
    const response = await retry;
    assert.equal(response.status(), 201);
    assert.equal(response.request().headers()['idempotency-key'], original);
    assert.equal(await response.text(), originalBody);
    await page.getByRole('heading', {name: 'Repayment posted'}).waitFor();
    assert.match(await page.locator('#receipt-details').innerText(), /\$350\.00/);
    assert.match(await page.locator('#receipt-details').innerText(), /Repaid/);
    assert.deepEqual(await page.locator('#allocations tr').allTextContents(), ['2$150.00', '3$200.00']);
    await page.getByText('Outstanding principal $0.00', {exact: true}).waitFor();
    console.log('PASS Chromium metadata rendering, stale rejection, committed response loss, reload and exact receipt retry');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
