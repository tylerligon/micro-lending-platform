const assert = require('node:assert/strict');
const readline = require('node:readline');
const { chromium } = require('playwright');

async function main() {
  const reader = readline.createInterface({input: process.stdin});
  const input = reader[Symbol.asyncIterator]();
  const password = (await input.next()).value;
  const barrier = async (label, id, response) => {
    console.log(label + ' ' + id);
    assert.equal((await input.next()).value, response);
  };
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    await page.goto(origin + '/borrower');
    const signIn = async login => {
      await page.getByLabel('Login', {exact:true}).fill(login);
      await page.getByLabel('Password', {exact:true}).fill(password);
      await page.getByRole('button', {name:'Sign in',exact:true}).click();
      await page.getByText('Signed in.', {exact:true}).waitFor();
    };
    const signOut = async () => {
      await page.getByRole('button', {name:'Sign out'}).click();
      await page.getByText('Signed out.', {exact:true}).waitFor();
    };
    const posted = async (path, control, status) => {
      const [result] = await Promise.all([
        page.waitForResponse(r => r.url() === origin + path && r.request().method() === 'POST'),
        control.click()
      ]);
      const body = await result.json();
      assert.equal(result.status(), status, JSON.stringify(body));
      return body;
    };
    const profile = async income => {
      await page.getByLabel('Monthly income', {exact:true}).fill(income);
      await page.getByLabel('Monthly obligations outside this platform').fill('0');
      await posted('/borrower/profile', page.getByRole('button', {name:'Save profile'}), 200);
      await page.getByText('Profile saved.', {exact:true}).waitFor();
    };
    const draft = async (purpose, principal) => {
      await page.getByLabel('Purpose', {exact:true}).fill(purpose);
      await page.getByLabel('Requested principal').fill(principal);
      await page.getByLabel('Installment count').selectOption('3');
      const saved = await posted('/borrower/requests', page.getByRole('button', {name:'Create draft'}), 201);
      await page.getByText('Draft #' + saved.RequestID + ' saved.', {exact:true}).waitFor();
      return saved;
    };
    const row = id => page.getByRole('row').filter({
      has:page.getByRole('cell',{name:'#' + id,exact:true})
    });
    const direct = (path, data, csrf = true) => page.evaluate(async ({path,data,csrf}) => {
      const auth = await (await fetch('/session')).json();
      const response = await fetch(path, {method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':csrf ? auth.csrf : ''},
        body:JSON.stringify(data)});
      return {status:response.status,body:await response.json()};
    }, {path,data,csrf});
    const submit = async (id, status, retry = false) => {
      return posted('/borrower/requests/' + id + '/submit',
        row(id).getByRole('button', {name:retry ? 'Retry assessment' : 'Submit',exact:true}), status);
    };

    await signIn('intake-owner');
    await profile('200.00');
    await page.reload();
    await page.getByRole('button',{name:'Save profile'}).waitFor();
    assert.equal(await page.getByLabel('Monthly income', {exact:true}).inputValue(), '200.00');
    const first = await draft('First draft', '550');
    await row(first.RequestID).getByRole('button',{name:'Edit',exact:true}).click();
    await page.getByLabel('Purpose', {exact:true}).fill('Fictional repairs');
    await page.getByLabel('Requested principal').fill('600');
    const edit = await posted('/borrower/requests/' + first.RequestID + '/edit',
      page.getByRole('button',{name:'Save draft changes'}), 200);
    assert.equal(edit.RowVersion,'1');
    await row(first.RequestID).getByText('Fictional repairs').waitFor();
    const pass = await submit(first.RequestID, 200);
    assert.equal(pass.Result, 'Pass');
    assert.equal(pass.RequestState, 'PendingReview');
    assert.equal(pass.Principal, '600.00');
    await row(first.RequestID).getByText('Awaiting review').waitFor();
    assert.equal((await direct('/borrower/requests/' + first.RequestID + '/submit',
      {expectedVersion:'1'})).status, 409);
    assert.equal((await direct('/borrower/profile', {}, false)).status, 403);
    await signOut();

    await signIn('intake-retry');
    await profile('200');
    assert.equal(await page.getByRole('option',{name:'6 monthly installments'}).count(), 1);
    await barrier('passed', first.RequestID, 'metadata-updated');
    const invalid = {purpose:'Thirteen long', principal:'600', installmentCount:'3'};
    let denied = await direct('/borrower/requests', invalid);
    assert.deepEqual([denied.status,denied.body.field],[422,'purpose']);
    denied = await direct('/borrower/requests', {purpose:'Repairs',principal:'600',installmentCount:'6'});
    assert.deepEqual([denied.status,denied.body.field],[422,'installmentCount']);
    await page.getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByText('Requests refreshed.',{exact:true}).waitFor();
    assert.equal(await page.getByLabel('Purpose',{exact:true}).getAttribute('maxlength'), '12');
    assert.equal(await page.getByRole('option',{name:'6 monthly installments'}).count(), 0);
    const second = await draft('Tool repair', '600');
    await barrier('draft', second.RequestID, 'disabled');
    assert.equal((await direct('/borrower/requests/' + second.RequestID + '/submit',
      {expectedVersion:second.RowVersion})).status, 409);
    await page.getByRole('button',{name:'Refresh',exact:true}).click();
    await page.getByText('Requests refreshed.',{exact:true}).waitFor();
    assert.equal(await row(second.RequestID).getByRole('button',{name:'Submit',exact:true}).count(), 0);
    await barrier('stale', second.RequestID, 'enabled');
    await page.getByRole('button',{name:'Refresh',exact:true}).click();
    const pending = await submit(second.RequestID, 202);
    assert.equal(pending.RequestState,'Submitted');
    assert.equal(pending.Result,null);
    await page.getByText(/Request submitted. Assessment is pending/).waitFor();
    await barrier('pending', second.RequestID, 'cleared');

    await profile('199.99');
    const retry = await submit(second.RequestID, 200, true);
    assert.equal(retry.Result,'Pass');
    assert.equal(retry.EvaluationID,pending.EvaluationID);
    await row(second.RequestID).getByText('Awaiting review').waitFor();
    await signOut();

    await signIn('intake-fail');
    await profile('199.99');
    const third = await draft('Course books','600');
    const fail = await submit(third.RequestID,200);
    assert.equal(fail.RequestState,'Rejected');
    assert.equal(fail.AffordabilityPass,0);
    await row(third.RequestID).getByText(/insufficient monthly capacity/).waitFor();
    console.log('rejected ' + third.RequestID);
    await signOut();

    await signIn('intake-other');
    assert.equal(await row(first.RequestID).count(), 0);
    await page.getByText('Re-enter your income and obligations to update the saved profile.').waitFor();
    await profile('500');
    assert.equal(await page.locator('#requests tr').count(), 20);
    await page.getByRole('button',{name:'Older requests'}).click();
    await page.getByRole('button',{name:'Newest requests'}).waitFor();
    assert.equal(await page.locator('#requests tr').count(), 1);
    assert.equal(await page.locator('#requests tr').getByText('Paging draft 0',{exact:true}).count(), 1);
    assert.equal((await direct('/borrower/requests/' + first.RequestID + '/edit',
      {expectedVersion:'1',purpose:'Other',principal:'600',installmentCount:'3'})).status, 404);
    await signOut();
    console.log('done ok');
  } finally {
    await browser.close();
    reader.close();
  }
}
main().catch(error => { console.error(error); process.exit(1); });
