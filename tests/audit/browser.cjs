// The parent runs a disposable server and provides fixture credentials over stdin.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('playwright');

async function main() {
  const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage({viewport: {width: 1380, height: 940}});
    page.setDefaultTimeout(10000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    const rows = page.locator('#rows tr');
    async function signIn(user) {
      await page.getByLabel('Login', {exact: true}).fill(user);
      await page.getByLabel('Password').fill(fixture.password);
      await page.getByRole('button', {name: 'Sign in'}).click();
      await page.getByRole('button', {name: 'Search history'}).waitFor();
    }
    async function search(mode = 'changes', expected = 200) {
      const [response] = await Promise.all([
        page.waitForResponse(response => new URL(response.url()).pathname === '/audit/' + mode),
        page.getByRole('button', {name: 'Search history'}).click()
      ]);
      assert.equal(response.status(), expected);
      return response.json();
    }
    const shot = async name => {
      if (process.env.AUDIT_SCREEN_DIR)
        await page.screenshot({path: path.join(process.env.AUDIT_SCREEN_DIR, name + '.png'), fullPage: true});
    };

    await page.goto(process.argv[2] + '/audit');
    assert.equal(await page.title(), 'Audit Trail');
    await signIn('demo6');
    await page.getByLabel('Request ID').fill('102');
    const broad = await search();
    assert.equal(broad.rows.length, 200);
    await page.getByRole('status').filter({hasText: 'Showing the first 200 rows'}).waitFor();
    assert.equal(await rows.count(), 200);

    await page.getByLabel('From (UTC, inclusive)').fill(fixture.paid_at);
    await page.getByLabel('Technical account').fill('repay_gateway@localhost');
    const settlement = await search();
    assert(settlement.rows.length > 0);
    await rows.filter({hasText: 'LoanState'}).filter({hasText: 'Repaid'}).waitFor();
    const allocation = rows.filter({hasText: 'RepaymentAllocation'}).filter({hasText: '502/3/3'});
    await allocation.first().waitFor();
    assert((await allocation.first().textContent()).includes(fixture.correlation));
    assert((await rows.filter({hasText: 'LoanState'}).textContent()).includes(fixture.correlation));
    await shot('audit-linked-repayment');

    const [point] = await Promise.all([
      page.waitForResponse(response => new URL(response.url()).pathname === '/audit/as-of'),
      allocation.first().getByRole('button', {name: /^View RepaymentAllocation 502\/3\/3 as of/}).click()
    ]);
    assert.equal(point.status(), 200);
    const allocationAt = settlement.rows.find(row => row.SourceTable === 'RepaymentAllocation').ValidFrom;
    const snapshot = (await point.json()).rows;
    assert(snapshot.length > 0 && snapshot.every(row => row.SourceTable === 'RepaymentAllocation'));
    assert(snapshot.some(row => row.FieldName === 'AllocatedPrincipal' && row.FieldValue === '200.00'));
    await page.getByRole('columnheader', {name: 'Valid until (UTC)'}).waitFor();
    assert.equal(await page.getByLabel('As of (UTC)').inputValue(), allocationAt);

    await page.getByLabel('Source table').selectOption('LoanRequest');
    await page.getByLabel('Record key').fill('102');
    await page.getByLabel('As of (UTC)').fill(fixture.start);
    await search('as-of');
    await rows.filter({hasText: 'TerminalReason'}).getByText('NULL', {exact: true}).waitFor();
    assert(!(await rows.allTextContents()).join(' ').includes(fixture.reason));
    await shot('audit-as-of-auditor');

    await page.getByRole('button', {name: 'Sign out'}).click();
    await signIn('demo5');
    await page.getByLabel('Request ID').fill('102');
    await page.getByLabel('Read mode').selectOption('as-of');
    await page.getByLabel('Source table').selectOption('LoanRequest');
    await page.getByLabel('Record key').fill('102');
    await page.getByLabel('As of (UTC)').fill(fixture.start);
    await search('as-of');
    await rows.filter({hasText: 'TerminalReason'}).getByText(fixture.reason, {exact: true}).waitFor();
    assert.equal(await page.locator('#rows review').count(), 0);

    await page.getByRole('button', {name: 'Sign out'}).click();
    await signIn('demo1');
    await page.getByLabel('Request ID').fill('102');
    await search('changes', 403);
    await page.getByRole('status').filter({hasText: 'cannot access audit history'}).waitFor();
    assert.equal(await rows.count(), 0);
    await shot('audit-forbidden');
    assert.deepEqual(errors, []);
    console.log('PASS Chromium sign-in, bounded timeline, linked repayment, as-of drill-in, redaction and 403');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
