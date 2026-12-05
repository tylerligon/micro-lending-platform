const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const input = reader[Symbol.asyncIterator]();
  const {value:password} = await input.next();
  const barrier = async (name, id, next) => {
    console.log(name + ' ' + id);
    if (next) assert.equal((await input.next()).value,next);
  };
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const button = name => page.getByRole('button',{name,exact:true});
    const status = text => page.locator('#status').filter({hasText:text}).waitFor();
    const signIn = async (path, login) => {
      await page.goto(origin + path);
      await page.getByLabel('Login',{exact:true}).fill(login);
      await page.getByLabel('Password',{exact:true}).fill(password);
      await button('Sign in').click();
      await status('Signed in.');
    };
    const signOut = async () => { await button('Sign out').click(); await status('Signed out.'); };
    const post = async (path, click, expected) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => r.url() === origin + path && r.request().method() === 'POST'),click()
      ]);
      const body = await response.json();
      assert.equal(response.status(),expected,JSON.stringify(body));
      return body;
    };
    const direct = (path, data, includeToken = true) => page.evaluate(async ({path,data,includeToken}) => {
      let config;
      if (data !== undefined) {
        const session = await (await fetch('/session')).json();
        config = {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':includeToken ? session.csrf : ''},
          body:JSON.stringify(data)};
      }
      const response = await fetch(path,config);
      return {status:response.status,body:await response.json()};
    }, {path,data,includeToken});
    const loanPath = '/borrower/loans';
    const value = (label, text) => page.locator('#balance > div').filter({
      has:page.getByText(label,{exact:true})
    }).getByText(text,{exact:true}).waitFor();
    const cells = selector => page.locator(selector + ' tr').evaluateAll(nodes =>
      nodes.map(row => Array.from(row.cells,cell => cell.textContent)));
    const pay = async (amount) => {
      await page.getByLabel('Repayment amount',{exact:true}).fill(amount);
      return post('/repayments',() => button('Post repayment').click(),201);
    };

    const month = new Date().toISOString().slice(0,7);
    const monthlyPrincipal = async () => {
      const context = await browser.newContext();
      try {
        const report = await context.newPage();
        await report.goto(origin + '/operational-reports');
        await report.getByLabel('Login',{exact:true}).fill('auditor');
        await report.getByLabel('Password',{exact:true}).fill(password);
        await report.getByRole('button',{name:'Sign in',exact:true}).click();
        await report.getByLabel('Acting role',{exact:true}).selectOption('Auditor');
        await report.getByLabel('From month (UTC)',{exact:true}).fill(month);
        await report.getByLabel('Through month (UTC)',{exact:true}).fill(month);
        await report.getByRole('button',{name:'View repayments',exact:true}).click();
        const row = report.locator('#rows tr');
        await row.getByRole('cell',{name:month,exact:true}).waitFor();
        return Math.round(Number((await row.locator('td').nth(3).textContent()).slice(1))*100);
      } finally {
        await context.close();
      }
    };

    assert.equal((await page.request.get(origin + loanPath)).status(),401);
    await signIn('/borrower','repay-owner');
    await page.getByLabel('Monthly income',{exact:true}).fill('1200');
    await page.getByLabel('Monthly obligations outside this platform',{exact:true}).fill('0');
    await button('Save profile').click();
    await status('Profile saved.');
    await page.getByLabel('Purpose',{exact:true}).fill('Fictional repayment demo');
    await page.getByLabel('Requested principal',{exact:true}).fill('600');
    await page.getByLabel('Installment count').selectOption('3');
    const draft = await post('/borrower/requests',() => button('Create draft').click(),201);
    const requestId = draft.RequestID;
    const submitted = await post('/borrower/requests/' + requestId + '/submit',
      () => button('Submit').click(),200);
    assert.equal(submitted.RequestState,'PendingReview');
    await status(/Awaiting review/);
    await signOut();

    await signIn('/review-queue','repay-admin');
    await button('Review request #' + requestId).click();
    await page.getByLabel('Decision reason',{exact:true}).fill('Approved for the repayment walkthrough.');
    await button('Approve request').click();
    await status(/Funding closes/);
    await signOut();

    await signIn('/marketplace','lender1');
    await button('Fund request #' + requestId).click();
    await page.getByLabel('Your contribution',{exact:true}).fill('600');
    const funded = await post('/requests/' + requestId + '/contributions',
      () => button('Submit contribution').click(),201);
    const id = funded.loanID;
    await status('Contribution confirmed.');
    await button('Fund request #' + requestId).waitFor({state:'hidden'});
    await signOut();
    const beforeMonthly = await monthlyPrincipal();
    await barrier('activated',id,'repay');

    await signIn('/borrower/repayment','repay-other');
    await page.getByText('You have no loans on this page.').waitFor();
    const other = await direct(loanPath + '/' + id);
    const missing = await direct(loanPath + '/99999');
    assert.equal(other.status,404);
    assert.equal(other.body.error.code,missing.body.error.code);
    assert.equal((await direct('/repayments',{loan_id:id,amount:'1.00',reference:'wrong-owner'})).status,404);
    await signOut();

    // The restricted owner can still see and repay their own active loan.
    await signIn('/borrower/repayment','repay-owner');
    await button('View loan #' + id).click();
    await page.getByRole('heading',{name:'Loan #' + id,exact:true}).waitFor();
    await value('Outstanding principal','$600.00');
    const originalSchedule = await cells('#schedule');
    assert.deepEqual(originalSchedule.map(row => row[2]),['$200.00','$200.00','$200.00']);
    assert.equal((await direct('/repayments',{loan_id:id,amount:'1.00',reference:'without-token'},false)).status,403);
    const excess = await direct('/repayments',{loan_id:id,amount:'600.01',reference:'over-balance'});
    assert.equal(excess.status,400);
    assert.equal(excess.body.error.code,'PAYMENT_EXCEEDS_BALANCE');
    await page.getByLabel('Repayment amount',{exact:true}).fill('0.001');
    await button('Post repayment').click();
    await status(/Enter an amount from/);

    let lost;
    await page.route(origin + '/repayments',async route => {
      const response = await route.fetch();
      assert.equal(response.status(),201);
      lost = {receipt:await response.json(),intent:route.request().postDataJSON()};
      await route.abort();
    }, {times:1});
    await page.getByLabel('Repayment amount',{exact:true}).fill('250');
    await button('Post repayment').click();
    await status(/result is unconfirmed/);
    await page.reload();
    await button('Retry same repayment').waitFor();
    assert.equal(await page.getByLabel('Repayment amount',{exact:true}).inputValue(),'250.00');
    const afterRetry = page.waitForResponse(r => r.url() === origin + loanPath + '/' + id &&
       r.request().method() === 'GET' && r.ok());
    assert.deepEqual(await post('/repayments',() => button('Retry same repayment').click(),201),lost.receipt);
    assert.equal((await (await afterRetry).json()).payment.revision,'1');
    await status('Repayment confirmed.');
    await value('Outstanding principal','$350.00');
    await value('Total repaid','$250.00');
    assert.deepEqual(await cells('#allocations'),[['1','$200.00'],['2','$50.00']]);
    assert.deepEqual((await cells('#schedule')).map(row => row.slice(3)),[
      ['$200.00','$0.00'],['$50.00','$150.00'],['$0.00','$200.00']
    ]);
    await page.getByText(/\$350\.00 outstanding after this repayment/).waitFor();
    await barrier('partial',id,'settle');

    const auditorContext = await browser.newContext();
    try {
      const dashboard = await auditorContext.newPage();
      await dashboard.goto('http://127.0.0.1:' + process.argv[3] + '/dashboard');
      await dashboard.getByLabel('Login',{exact:true}).fill('auditor');
      await dashboard.getByLabel('Password',{exact:true}).fill(password);
      await dashboard.getByRole('button',{name:'Sign in',exact:true}).click();
      await dashboard.locator('#repayments').click();
      const paymentRow = dashboard.locator('#rows tr').filter({
        has:dashboard.getByRole('cell',{name:id,exact:true})
      });
      await paymentRow.getByRole('cell',{name:'$250.00',exact:true}).waitFor();
    } finally {
      await auditorContext.close();
    }

    await page.getByLabel('Repayment amount',{exact:true}).fill('150.00');
    await post('/repayments', () => button('Post repayment').click(), 409);
    await status('The amount format changed.');
    await page.getByLabel('Repayment amount',{exact:true}).fill('150');
    await button('Post repayment').click();
    await status(/exactly two decimal places/);
    const directBad = await direct('/repayments',{loan_id:id,amount:'150',reference:'format-invalid'});
    assert.equal(directBad.status,400);
    await pay('150.00');
    await value('Outstanding principal','$200.00');
    const final = await pay('200.00');
    assert.equal(final.loanState,'Repaid');
    assert.equal(final.outstandingAfter,'0.00');
    await value('Outstanding principal','$0.00');
    await value('Status','Repaid');
    await button('Post repayment').waitFor({state:'hidden'});
    assert.deepEqual((await cells('#schedule')).map(row => row.slice(0,3)),originalSchedule.map(row => row.slice(0,3)));
    assert.equal((await direct('/repayments',{loan_id:id,amount:'1.00',reference:'new-after-settlement'})).status,409);
    const replay = await direct('/repayments',{...lost.intent,amount:'250'});
    assert.equal(replay.status,201);
    assert.deepEqual(replay.body,lost.receipt);
    await signOut();
    await signIn('/audit-trail','auditor');
    await page.getByLabel('Request ID',{exact:true}).fill(String(requestId));
    await page.getByLabel('Source table',{exact:true}).selectOption('Repayment');
    await page.getByLabel('Record key',{exact:true}).fill(id + '/1');
    const [history] = await Promise.all([
      page.waitForResponse(r => new URL(r.url()).pathname === '/audit-trail/search'),
      button('Search history').click()
    ]);
    assert.equal(history.status(),200);
    const amount = (await history.json()).items.find(row => row.FieldName === 'Amount');
    assert.equal(amount.NewValue,'250.00');
    assert.equal(amount.VerifiedUserID,'70');
    assert.equal(amount.TechnicalAccount,'repay_gateway@localhost');
    await page.locator('#rows tr').filter({hasText:'Amount'}).getByText('250.00',{exact:true}).waitFor();
    assert.equal(await monthlyPrincipal() - beforeMonthly,60000);
    await barrier('settled',id);
  } finally {
    reader.close();
    await browser.close();
  }
}
main().catch(error => {console.error(error);process.exit(1);});
