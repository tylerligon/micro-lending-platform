const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const {value:password} = await reader[Symbol.asyncIterator]().next();
  reader.close();
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const year = process.argv[3];
  const action = '/admin/loans/701/evaluate';
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const button = name => page.getByRole('button',{name,exact:true});
    const status = value => page.locator('#status').filter({hasText:value}).waitFor();
    const signIn = async (login, expected) => {
      await page.goto(origin + '/admin/delinquency');
      await page.getByLabel('Login',{exact:true}).fill(login);
      await page.getByLabel('Password',{exact:true}).fill(password);
      await button('Sign in').click();
      await status(expected);
    };
    const value = (label,text) => page.locator('#fields > div').filter({
      has:page.getByText(label,{exact:true})
    }).getByText(text,{exact:true}).waitFor();
    const direct = async (path,data,withCsrf = true) => {
      const session = await (await page.request.get(origin + '/session')).json();
      return page.request.post(origin + path,{data,
        headers:{'X-CSRF-Token':withCsrf ? session.csrf : ''}});
    };
    assert.equal((await page.request.get(origin + '/admin/delinquency/access')).status(),401);
    await signIn('auditor','Your account does not have permission to evaluate loans.');
    assert.equal(await button('Check delinquency').count(),0);
    assert.equal((await direct(action,{})).status(),403);
    await button('Sign out').click();
    await status('Signed out.');

    await signIn('delinquency-admin','Signed in.');
    assert.equal((await direct(action,{},false)).status(),403);
    assert.equal((await direct(action,{at:year + '-01-15',actor:74})).status(),400);
    assert.equal((await direct('/admin/loans/99999/evaluate',{})).status(),404);
    await page.getByLabel('Loan ID',{exact:true}).fill('701');
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === origin + action && r.request().method() === 'POST'),
      button('Check delinquency').click()
    ]);
    assert.equal(response.status(),200,await response.text());
    const result = await response.json();
    assert.equal(result.loanState,'Active');
    assert.equal(result.condition,'Delinquent');
    assert.equal(result.overduePrincipal,'150.00');
    assert.equal(result.oldestOverdueDueDate,year + '-02-15');
    assert.equal(result.daysPastDue,1);
    assert(result.conditionChanged);
    await value('Overdue principal','$150.00');
    await value('Days past due','1');
    await value('Payment condition','Delinquent');
    await status('Payment condition changed.');
    await page.getByRole('link',{name:'Oversight notes for this loan'}).click();
    await page.getByRole('heading',{name:'Notes for Loan #701',exact:true}).waitFor();
  } finally {
    await browser.close();
  }
}
main().catch(error => {console.error(error);process.exit(1);});
