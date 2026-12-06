const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const {value:password} = await reader[Symbol.asyncIterator]().next();
  reader.close();
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(12000);
    const button = name => page.getByRole('button',{name,exact:true});
    const status = text => page.locator('#status').filter({hasText:text}).waitFor();
    const direct = (path, data, reference) => page.evaluate(async ({path,data,reference}) => {
      let config;
      if (data !== undefined) {
        const session = await (await fetch('/session')).json();
        config = {method:'POST',headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf},
          body:JSON.stringify(data)};
        if (reference) config.headers['Idempotency-Key'] = reference;
      }
      const response = await fetch(path,config);
      return {status:response.status,body:await response.json()};
    }, {path,data,reference});
    const signIn = async (path, login, outcome = 'Signed in.') => {
      await page.goto(origin + path);
      await page.getByLabel('Login',{exact:true}).fill(login);
      await page.getByLabel('Password',{exact:true}).fill(password);
      await button('Sign in').click();
      await status(outcome);
    };
    const signOut = async () => { await button('Sign out').click(); await status('Signed out.'); };
    const submission = async (purpose, principal, term) => {
      const draft = await direct('/borrower/requests',{purpose,principal,installmentCount:term});
      assert.equal(draft.status,201,JSON.stringify(draft.body));
      const result = await direct('/borrower/requests/' + draft.body.RequestID + '/submit',
        {expectedVersion:draft.body.RowVersion});
      assert.equal(result.status,200,JSON.stringify(result.body));
      assert.equal(result.body.RequestState,'PendingReview');
      return result.body;
    };
    const marketplace = '/fundable-requests';
    const filter = async (minimum = '', maximum = '', term = '') => {
      await page.getByLabel('Minimum principal',{exact:true}).fill(minimum);
      await page.getByLabel('Maximum principal',{exact:true}).fill(maximum);
      await page.getByLabel('Installment count',{exact:true}).selectOption(term);
      const [response] = await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === marketplace),
        button('Apply filters').click()]);
      assert.equal(response.status(),200);
      return response.json();
    };
    const contributionPath = id => '/requests/' + id + '/contributions';
    const submitFunding = async (id, amount) => {
      await button('Fund request #' + id).click();
      await page.getByLabel('Your contribution',{exact:true}).fill(amount);
      const [response] = await Promise.all([page.waitForResponse(r => r.url() === origin + contributionPath(id)),
        button('Submit contribution').click()]);
      const receipt = await response.json();
      assert.equal(response.status(),201,JSON.stringify(receipt));
      await status('Contribution confirmed.');
      return {receipt,reference:response.request().headers()['idempotency-key']};
    };

    assert.equal((await page.request.get(origin + marketplace)).status(),401);
    await signIn('/borrower','market-borrower');
    await page.getByLabel('Monthly income',{exact:true}).fill('10000');
    await page.getByLabel('Monthly obligations outside this platform',{exact:true}).fill('0');
    await button('Save profile').click();
    await status('Profile saved.');
    const target = await submission('Fictional equipment', '600', '3');
    const id = target.RequestID;
    const extra = [];
    for (let index = 0; index < 21; index++) {
      extra.push(await submission('Sample listing ' + index,'100','6'));
    }
    const unapproved = await submission('Still awaiting review','600','3');
    await signOut();

    await signIn('/review-queue','market-admin');
    await button('Review request #' + id).click();
    await page.getByLabel('Decision reason',{exact:true}).fill('Eligible for the lender marketplace.');
    await button('Approve request').click();
    await status(/Funding closes/);
    for (const request of extra) {
      const approved = await direct('/requests/' + request.RequestID + '/review',
        {decision:'Approve',reason:'Marketplace paging fixture',expectedVersion:request.RowVersion});
      assert.equal(approved.status,200);
    }
    await signOut();

    await signIn('/marketplace','market-other','Your account does not have access to lender funding.');
    assert.equal((await direct('/lender/contributions')).status,403);
    await signOut();
    await signIn('/marketplace','market-borrower');
    assert.equal((await direct(marketplace)).body.items.length,0);
    assert.equal((await direct(contributionPath(id),{amount:'20'},'self-attempt')).status,403);
    await signOut();

    await signIn('/marketplace','lender1');
    const first = (await direct(marketplace)).body;
    assert.equal(first.items.length,20);
    assert.equal(first.items[0].RequestID,id);
    const [secondResponse] = await Promise.all([page.waitForResponse(r => new URL(r.url()).searchParams.has('after')),
      button('Next page').click()]);
    const second = await secondResponse.json();
    assert.equal(second.items.length,2);
    assert.equal(new Set([...first.items,...second.items].map(row => row.RequestID)).size,22);
    assert.equal((await direct(marketplace + '?minPrincipal=600&after=' + first.nextAfter)).status,400);
    const focused = await filter('600','600','3');
    assert.deepEqual(focused.items.map(row => row.RequestID),[id]);
    assert.deepEqual(Object.keys(focused.items[0]).sort(),['ApprovedAt','Deadline','InstallmentCount','LargestInstallment',
      'PendingTotal','Principal','PublicAlias','Purpose','RemainingAmount','RequestID','TermLabel'].sort());
    assert.equal(focused.items[0].TermLabel,'3 monthly installments');
    assert.equal(focused.items[0].LargestInstallment,'200.00');
    assert.equal(focused.items[0].PublicAlias,'fictional-70');
    assert(![...first.items,...second.items].some(row => row.RequestID === unapproved.RequestID || row.RequestID === '201'));

    await button('Fund request #' + id).click();
    await page.getByLabel('Your contribution',{exact:true}).fill('0');
    await button('Submit contribution').click();
    await status(/Enter a positive amount/);
    assert.equal((await direct(contributionPath(id),{amount:'600.01'},'over-capacity')).status,409);
    await page.getByLabel('Your contribution',{exact:true}).fill('350');
    let lost;
    await page.route(origin + contributionPath(id), async route => {
      const response = await route.fetch();
      assert.equal(response.status(),201);
      lost = {body:await response.json(),reference:route.request().headers()['idempotency-key']};
      await route.abort();
    }, {times:1});
    await button('Submit contribution').click();
    await status(/result is unconfirmed/);
    await page.reload();
    await button('Retry same contribution').waitFor();
    assert.equal(await page.getByLabel('Your contribution',{exact:true}).inputValue(),'350.00');
    const [replay] = await Promise.all([page.waitForResponse(r => r.url() === origin + contributionPath(id)),
      button('Retry same contribution').click()]);
    assert.deepEqual(await replay.json(),lost.body);
    assert.equal(replay.request().headers()['idempotency-key'],lost.reference);
    await status('Contribution confirmed.');
    const stillListed = await filter('600','600','3');
    assert.equal(stillListed.items[0].RemainingAmount,'250.00');
    // Hold the listing refresh after the receipt and history are already visible.
    const listing = url => url.pathname === marketplace;
    let resumeListing;
    const holdListing = new Promise(resolve => { resumeListing = resolve; });
    await page.route(listing, async route => { await holdListing; await route.continue(); }, {times:1});
    try {
      const [additional] = await Promise.all([
        submitFunding(id,'100'), page.waitForRequest(request => listing(new URL(request.url())))
      ]);
      assert.notEqual(additional.reference,lost.reference);
      assert.equal(additional.receipt.remainingAmount,'150.00');
      await page.locator('#history').getByText('$350.00',{exact:true}).waitFor();
      await page.locator('#history').getByText('$100.00',{exact:true}).waitFor();
      for (const name of ['Sign out','Apply filters','Fund request #' + id]) {
        assert.equal(await button(name).isDisabled(),true,name + ' enabled during refresh');
      }
    } finally {
      resumeListing();
    }
    await signOut();

    assert.equal((await page.request.get(origin + '/session')).status(),401);
    await signIn('/marketplace','lender2');
    const closingPage = await filter('600','600','3');
    assert.equal(closingPage.items[0].PendingTotal,'450.00');
    const ownForRequest = async () => (await direct('/lender/contributions')).body.items.filter(item => item.RequestID === id);
    assert.deepEqual(await ownForRequest(),[]);
    const closing = await submitFunding(id,'150');
    assert.equal(closing.receipt.commitmentState,'Applied');
    assert.match(closing.receipt.loanID,/^[0-9]+$/);
    await page.locator('#receipt').getByText(new RegExp('Loan #' + closing.receipt.loanID + ' activated')).waitFor();
    assert.equal((await direct(marketplace + '?minPrincipal=600')).body.items.length,0);
    assert.equal((await ownForRequest()).length,1);
    await signOut();

    await signIn('/marketplace','lender1');
    const history = await ownForRequest();
    assert.deepEqual(history.map(item => item.Amount),['100.00','350.00']);
    assert(history.every(item => item.LoanID === closing.receipt.loanID && item.CommitmentState === 'Applied'));
    assert.equal((await direct(contributionPath(id),{amount:'1'},'new-after-activation')).status,409);
    const sameReceipt = await direct(contributionPath(id),{amount:'350.00'},lost.reference);
    assert.equal(sameReceipt.status,201);
    assert.deepEqual(sameReceipt.body,lost.body);
    await page.getByRole('link',{name:'Loans I funded',exact:true}).click();
    const funded = page.getByRole('table',{name:'Loans I funded',exact:true});
    await funded.getByRole('link',{name:closing.receipt.loanID,exact:true}).click();
    const schedule = page.getByRole('table',{name:'Complete schedule',exact:true});
    await schedule.waitFor();
    assert.equal(await schedule.locator('tbody tr').count(),3);
    console.log(JSON.stringify({id,loan:closing.receipt.loanID}));
  } finally {
    await browser.close();
  }
}
main().catch(error => {console.error(error);process.exit(1);});
