// The parent holds the MySQL commit and permission change at explicit barriers.
const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

const loans = Array.from({length: 25}, (_, i) => String(701 + i));
const payments = [[721, 7], [722, 7], [723, 7], [724, 4]].flatMap(([id, count]) =>
  Array.from({length: count}, (_, i) => id + '/' + (i + 1)));
const specs = [
  {metric: 'loans', title: 'Activated loans', keys: loans, headers: ['Loan ID', 'Activated at (UTC)']},
  {metric: 'funded-principal', title: 'Funded principal by loan', keys: loans, amount: '$15000.25',
    headers: ['Loan ID', 'Activated at (UTC)', 'Simulated principal']},
  {metric: 'repayments', title: 'Posted repayments', keys: payments, amount: '$228.25',
    headers: ['Loan ID', 'Repayment number', 'Posted at (UTC)', 'Simulated principal']}
];
const cents = amount => {
  assert.match(amount, /^\$[0-9]+\.[0-9]{2}$/);
  return BigInt(amount.slice(1).replace('.', ''));
};

async function main() {
  const input = readline.createInterface({input: process.stdin})[Symbol.asyncIterator]();
  const password = (await input.next()).value;
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage({viewport: {width: 1180, height: 840}});
    page.setDefaultTimeout(10000);
    const rows = () => page.locator('#rows tr').evaluateAll(nodes =>
      nodes.map(row => Array.from(row.cells, cell => cell.textContent)));
    const tiles = () => page.locator('.card strong').allTextContents();
    const range = value => page.getByText(value, {exact: true}).waitFor();
    const observe = async (path, control) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === '/dashboard/' + path),
        page.locator('#' + control).click()
      ]);
      return response;
    };
    async function getPage(metric, control, offset, expectedRange) {
      const response = await observe(metric, control);
      assert.equal(response.status(), 200);
      assert.equal(response.request().postDataJSON().offset, offset);
      assert.equal(response.request().postDataJSON().size, 20);
      await range(expectedRange);
      const visible = await rows();
      assert.equal((await response.json()).rows.length, visible.length);
      return visible;
    }
    async function chooseDay(day, expected) {
      await page.locator('#day').fill(day);
      await page.locator('#day').press('Tab');
      await page.waitForFunction(expected => !document.querySelector('#summary').hidden &&
        document.querySelector('#LoansActivated').textContent === expected &&
        !document.querySelector('#loans').disabled, expected);
    }
    async function checkMetric(spec) {
      const {metric, title, keys, headers, amount} = spec;
      const first = await getPage(metric, metric, 0, '1–20 of ' + keys.length);
      assert.equal(await page.getByRole('heading', {name: title, exact: true}).isVisible(), true);
      assert.equal(await page.locator('#' + metric).getAttribute('aria-pressed'), 'true');
      assert.deepEqual(await page.getByRole('columnheader').allTextContents(), headers);
      const second = await getPage(metric, 'next', 20, '21–' + keys.length + ' of ' + keys.length);
      await page.waitForFunction(() => document.querySelector('#next').disabled &&
        !document.querySelector('#prev').disabled);
      const joined = first.concat(second);
      assert.deepEqual(joined.map(row => metric === 'repayments' ? row.slice(0, 2).join('/') : row[0]), keys);
      if (amount) assert.equal(joined.reduce((total, row) => total + cents(row.at(-1)), 0n), cents(amount));
      assert.deepEqual(await getPage(metric, 'prev', 0, '1–20 of ' + keys.length), first);
    }

    await page.goto(process.argv[2] + '/dashboard');
    await page.getByLabel('Login', {exact: true}).fill('auditor');
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', {name: 'Sign in', exact: true}).click();
    await page.locator('#summary').waitFor();
    await chooseDay('2026-09-10', '0');
    for (const [metric, empty] of [['loans', 'No loans activated'], ['funded-principal', 'No funded loans'],
                                  ['repayments', 'No repayments posted']]) {
      assert.deepEqual(await getPage(metric, metric, 0, empty), []);
    }
    await chooseDay('2026-09-12', '2');
    assert.deepEqual(await tiles(), ['3', '2', '$1200.02', '$420.03']);
    assert.deepEqual((await getPage('funded-principal', 'funded-principal', 0, '1–2 of 2')).map(r => r[0]),
                     ['502', '504']);
    assert.deepEqual((await getPage('repayments', 'repayments', 0, '1–4 of 4')).map(r => r.slice(0, 2).join('/')),
                     ['502/1', '502/2', '501/2', '504/1']);
    await chooseDay('2026-09-09', '25');
    assert.deepEqual(await tiles(), ['25', '25', '$15000.25', '$228.25']);
    for (const spec of specs) await checkMetric(spec);
    await getPage('funded-principal', 'funded-principal', 0, '1–20 of 25');
    console.log('ready');
    assert.equal((await input.next()).value, 'committed');

    const refreshed = [];
    page.on('response', r => {
      const route = new URL(r.url()).pathname;
      if (['/dashboard/summary', '/dashboard/funded-principal'].includes(route))
        refreshed.push([route.split('/').at(-1), r.status(), r.request().postDataJSON().offset]);
    });
    assert.equal((await observe('funded-principal', 'next')).status(), 409);
    await page.getByText('Dashboard refreshed. Showing the updated totals and first page.', {exact: true}).waitFor();
    assert.deepEqual(refreshed, [['funded-principal', 409, 20], ['summary', 200, undefined],
                                 ['funded-principal', 200, 0]]);
    await range('1–20 of 26');
    assert.equal((await rows())[0][0], '700');
    assert.deepEqual(await tiles(), ['25', '26', '$15600.26', '$238.26']);
    assert.match(await page.locator('#cutoff').innerText(), /2026-09-12 12:00:00\.000000 UTC/);
    const latePayments = [...payments];
    latePayments.splice(21, 0, '723/8');
    await checkMetric({...specs[2], keys: latePayments, amount: '$238.26'});

    console.log('revocation-ready');
    assert.equal((await input.next()).value, 'revoked');
    assert.equal((await observe('repayments', 'next')).status(), 403);
    await page.getByText('Your account does not have dashboard access.', {exact: true}).waitFor();
    assert.equal(await page.locator('#summary').isVisible(), false);
    assert.equal(await page.locator('#detail').isVisible(), false);
    assert.deepEqual(await rows(), []);
    console.log('PASS Chromium ' + browser.version() + ': all financial tiles, safe columns, 20/5 and 20/6 pages, ' +
                'exact cents, boundary and empty days, metric-specific refresh, visible data cleared on revocation');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
