const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');

async function main() {
  const {password} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN});
  const url = process.argv[2];
  try {
    async function notesPage(login) {
      const page = await browser.newPage();
      const session = await page.request.post(url + '/login', {data: {login, password}});
      assert.equal(session.status(), 200);
      await page.goto(url + '/oversight/notes');
      await page.getByLabel('Target').selectOption('requestID');
      await page.getByLabel('ID', {exact: true}).fill('102');
      await page.getByRole('button', {name: 'Load notes'}).click();
      return page;
    }

    const admin = await notesPage('demo5');
    const original = 'Contact the administrator <review>';
    await admin.getByLabel('Reason').fill(original);
    await admin.getByRole('button', {name: 'Append note'}).click();
    const status = admin.getByRole('status').filter({hasText: 'Appended note'});
    await status.waitFor();
    const firstID = (await status.textContent()).match(/Appended note (\d+)/)[1];
    await admin.getByLabel('Reason').fill('Correction saved for the review.');
    await admin.getByLabel('Prior note ID to correct (optional)').fill(firstID);
    await admin.getByRole('button', {name: 'Append note'}).click();
    await admin.getByText('Corrects note ' + firstID, {exact: false}).waitFor();
    assert.equal(await admin.locator('#history li').count(), 2);
    assert.equal(await admin.locator('#history li p').first().textContent(), original);
    assert.equal(await admin.locator('#history review').count(), 0);

    const auditor = await notesPage('demo6');
    await auditor.getByText('Correction saved for the review.').waitFor();
    assert.equal(await auditor.locator('#history li').count(), 2);
    assert.equal(await auditor.getByRole('button', {name: 'Append note'}).isVisible(), false);
    console.log('PASS Chrome oversight form and read-only Auditor history');
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
