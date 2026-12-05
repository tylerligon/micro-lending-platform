const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');

const [url] = process.argv.slice(2);
const {password} = JSON.parse(fs.readFileSync(0, 'utf8'));

async function signIn(browser, user, role) {
  const page = await browser.newPage();
  await page.goto(url);
  await page.getByRole('navigation').getByRole('link', {name: 'Operational reports'}).click();
  await page.getByLabel('Login', {exact: true}).fill(user);
  await page.getByLabel('Password', {exact: true}).fill(password);
  await page.getByRole('button', {name: 'Sign in', exact: true}).click();
  await page.getByLabel('Acting role').selectOption(role);
  return page;
}

async function main() {
  const browser = await chromium.launch({headless: true, executablePath: process.env.CHROMIUM_BIN});
  try {
    const admin = await signIn(browser, 'lending5', 'Administrator');
    await admin.getByLabel('From month (UTC)').fill('2025-01');
    await admin.getByLabel('Through month (UTC)').fill('2025-04');
    await admin.getByRole('button', {name: 'View repayments'}).click();
    await admin.getByText('Grand total $600.00', {exact: false}).waitFor();
    const april = admin.getByRole('row').filter({hasText: '2025-04'});
    assert.deepEqual(await april.getByRole('cell').allTextContents(),
      ['2025-04', '0', '0', '$0.00', 'Not applicable', '$600.00']);
    await admin.getByRole('button', {name: 'View queue'}).click();
    await admin.getByRole('button', {name: 'View 611'}).click();
    await admin.getByText('$1234.56', {exact: true}).waitFor();
    assert.deepEqual(await admin.locator('#report-table tbody tr td:first-child').allTextContents(), ['611', '612']);

    const auditor = await signIn(browser, 'lending6', 'Auditor');
    await auditor.getByRole('button', {name: 'View queue'}).click();
    await auditor.getByRole('cell', {name: '611', exact: true}).waitFor();
    assert.equal(await auditor.getByRole('button', {name: 'View 611'}).count(), 0);
    assert.equal(await auditor.getByText('$1234.56', {exact: true}).count(), 0);
    assert.equal((await auditor.request.get(url + '/review-queue/611',
      {headers: {'X-Acting-Role': 'Auditor'}})).status(), 403);
    console.log('PASS Chrome report navigation, monthly filters/totals, queue, Administrator drill-down and Auditor redaction');
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
