// Optional Chromium acceptance run, started by dashboard_checks.py.
// The parent supplies a disposable login and releases the late commit over stdin.
const assert = require('node:assert/strict');
const readline = require('node:readline');
const path = require('node:path');
const { chromium } = require('playwright');

async function main() {
  const input = readline.createInterface({input: process.stdin})[Symbol.asyncIterator]();
  const password = (await input.next()).value;
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage({viewport: {width: 1180, height: 840}});
    page.setDefaultTimeout(10000);
    const detailPages = [];
    page.on('response', response => {
      if (new URL(response.url()).pathname === '/dashboard/requests') detailPages.push(response.status());
    });
    const ids = () => page.locator('#rows tr td:first-child').allTextContents();
    const metrics = () => page.locator('.card strong').allTextContents();
    const shot = async name => {
      if (process.env.DASHBOARD_SCREEN_DIR)
        await page.screenshot({path: path.join(process.env.DASHBOARD_SCREEN_DIR, name + '.png')});
    };
    async function chooseDay(day, expected) {
      await page.locator('#day').fill(day);
      await page.locator('#day').press('Tab');
      await page.waitForFunction(expected => !document.querySelector('#summary').hidden &&
        document.querySelector('#RequestsSubmitted').textContent === expected &&
        !document.querySelector('#requests').disabled, expected);
    }
    await page.goto(process.argv[2] + '/dashboard');
    await page.getByLabel('Login', {exact:true}).fill('auditor');
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', {name:'Sign in', exact:true}).click();
    await page.locator('#summary').waitFor();
    await chooseDay('2026-09-10','0');
    assert.deepEqual(await metrics(), ['0','0','$0.00','$0.00']);
    await chooseDay('2026-09-12','3');
    await page.locator('#requests').click();
    await page.getByText('1–3 of 3').waitFor();
    assert.deepEqual(await ids(), ['103','104','109']);
    assert.deepEqual(await metrics(), ['3','2','$1200.02','$420.03']);
    assert.match(await page.locator('#cutoff').innerText(), /2026-09-12 12:00:00.000000 UTC/);
    console.log('ready');
    assert.equal((await input.next()).value,'committed');
    const before = detailPages.length;
    await page.locator('#requests').click();
    await page.getByText('1–4 of 4').waitFor();
    assert.deepEqual(detailPages.slice(before), [409,200]);
    assert.deepEqual(await ids(), ['103','104','111','109']);
    assert.deepEqual(await metrics(), ['4','2','$1200.02','$420.03']);
    await shot('dashboard-refreshed');
    await chooseDay('2026-09-09','25');
    await page.locator('#requests').click();
    await page.getByText('1–20 of 25').waitFor();
    assert.deepEqual(await ids(), Array.from({length:20}, (_,i) => String(201+i)));
    await page.getByRole('button', {name:'Next',exact:true}).click();
    await page.getByText('21–25 of 25').waitFor();
    assert.deepEqual(await ids(), ['221','222','223','224','225']);
    assert.equal(await page.locator('#next').isDisabled(), true);
    await shot('dashboard-page-two');
    await page.getByRole('button', {name:'Previous',exact:true}).click();
    await page.getByText('1–20 of 25').waitFor();
    await page.getByRole('button', {name:'Sign out'}).click();
    await page.getByRole('button', {name:'Sign in', exact:true}).waitFor();
    assert.equal(await page.locator('#summary').isVisible(), false);
    await page.getByLabel('Login', {exact:true}).fill('admin');
    await page.getByLabel('Password').fill(password);
    await page.getByRole('button', {name:'Sign in', exact:true}).click();
    await page.locator('#summary').waitFor();
    await chooseDay('2026-09-12','4');
    assert.deepEqual(await metrics(), ['4','2','$1200.02','$420.03']);
    console.log('PASS Chromium ' + browser.version() + ': Administrator/Auditor sign-in, empty day, fixed cutoff, late-commit joint refresh, 20/5 rows, Previous and sign-out');
  } finally {
    await browser.close();
  }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
