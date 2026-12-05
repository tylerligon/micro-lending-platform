const assert = require('node:assert/strict');
const readline = require('node:readline');
const { chromium } = require('playwright');

async function main() {
  const input = readline.createInterface({input:process.stdin});
  const {value} = await input[Symbol.asyncIterator]().next();
  input.close();
  const fixture = JSON.parse(value);
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const endpoint = '/reports/financing-history';
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  const verified = {};

  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    const button = name => page.getByRole('button', {name, exact:true});
    const label = name => page.getByLabel(name, {exact:true});
    const table = name => page.getByRole('table', {name, exact:true});
    const cell = (where, name) => where.getByRole('cell', {name, exact:true});

    async function signIn(name, url) {
      await page.goto(origin + url);
      await label('Login').fill(name);
      await label('Password').fill(fixture.password);
      await button('Sign in').click();
      await button('Sign out').waitFor();
    }
    async function signOut() {
      await button('Sign out').click();
      await label('Login').waitFor();
    }
    async function search(action = 'Search financing history', status = 200) {
      const [response] = await Promise.all([
        page.waitForResponse(response => new URL(response.url()).pathname === endpoint),
        button(action).click()
      ]);
      assert.equal(response.status(), status, await response.text());
      return response.json();
    }
    async function blockedWrites() {
      const session = await (await page.request.get(origin + '/session')).json();
      const url = origin + endpoint + '?loanID=' + fixture.loanId;
      const result = {};
      for (const method of ['POST','PUT','DELETE']) {
        const response = await page.request.fetch(url, {
          method, data:{outcome:'Failed'}, headers:{'X-CSRF-Token':session.csrf}
        });
        result[method] = response.status();
      }
      assert.deepEqual(result, {POST:404, PUT:501, DELETE:501});
      return result;
    }
    async function eventRow(name, field) {
      const row = table('Financing events').getByRole('row').filter({
        has:page.getByRole('cell', {name, exact:true})
      }).first();
      await cell(row, field).waitFor();
      return row;
    }

    await signIn('audit-admin', '/audit-trail');
    await page.getByRole('link', {name:'Financing history', exact:true}).click();
    await label('Request or loan ID').fill(fixture.requestId);
    const first = await search();
    await eventRow('RequestSubmitted', '70 · Borrower · borrower_gateway@localhost');
    await eventRow('ReviewApproved', '74 · Administrator · credit_gateway@localhost');
    const paid = await eventRow('RepaymentPosted', 'audit-repayment');
    await paid.getByText('Installment 2: $50.00', {exact:true}).waitFor();
    const activation = await eventRow('LoanActivated', 'Loan ' + fixture.loanId);
    await activation.getByText('RequestState: OpenFunding → Funded', {exact:true}).waitFor();
    await cell(activation, fixture.activationAt).waitFor();
    assert.equal(first.items.length, 20);
    const second = await search('Next page');
    assert(second.items.length > 0);
    assert(!second.items.some(item => first.items.some(x => x.AuditEventID === item.AuditEventID)));

    await label('Search by').selectOption('loanID');
    await label('Request or loan ID').fill(fixture.loanId);
    assert.deepEqual((await search()).items, first.items);
    await label('Outcome').selectOption('Denied');
    await label('Event type').fill('AttemptRejected');
    const denied = await search();
    assert.equal(denied.items.length, 1);
    const declined = await eventRow('AttemptRejected', 'Denied');
    await cell(declined, fixture.attemptId).waitFor();
    await declined.getByText('OVERPAYMENT', {exact:true}).waitFor();
    verified.administrator = {requestAndLoanMatched:true, firstPage:first.items.length,
      secondPage:second.items.length, activationEventID:first.items.find(row => row.EventType === 'LoanActivated').AuditEventID,
      deniedContext:fixture.attemptId, blockedWrites:await blockedWrites()};

    await signOut();
    await signIn('auditor', '/operational-reports?view=history');
    await label('History role').selectOption('Auditor');
    await label('Search by').selectOption('loanID');
    await label('Request or loan ID').fill(fixture.loanId);
    const auditor = await search();
    assert.equal(auditor.RoleClass, 'Auditor');
    assert.deepEqual(auditor.items.map(row => row.AuditEventID), first.items.map(row => row.AuditEventID));
    const auditorPaid = table('Financing events').getByRole('row')
      .filter({has:page.getByRole('cell', {name:'RepaymentPosted', exact:true})}).first();
    await auditorPaid.getByText(/^Redacted · operation /).waitFor();
    assert(!((await table('Financing events').innerText()).includes('audit-repayment')));
    assert(!((await table('Financing events').innerText()).includes('1500.00')));
    await label('From (UTC)').fill(fixture.activationAt);
    await label('To (UTC)').fill(fixture.activationAt);
    await label('Event type').fill('LoanActivated');
    assert.equal((await search()).items.length, 1);
    await eventRow('LoanActivated', fixture.activationAt);
    verified.auditor = {sameEventIDs:true, operationReferenceRedacted:true, privateInputsAbsent:true,
      exactUtcFilter:true, blockedWrites:await blockedWrites()};

    await signOut();
    await signIn('lender1', '/marketplace');
    await page.getByRole('link', {name:'Loans I funded', exact:true}).click();
    const funded = table('Loans I funded');
    await funded.getByRole('link', {name:fixture.loanId, exact:true}).click();
    await page.getByRole('heading', {name:'Loan ' + fixture.loanId, exact:true}).waitFor();
    assert.equal(await table('Complete schedule').locator('tbody tr').count(), 3);
    await cell(table('Repayments'), '250.00').waitFor();
    await page.getByRole('link', {name:'Installment worklist', exact:true}).click();
    await label('Loan ID').fill(fixture.loanId);
    await button('Apply filters').click();
    const worklist = table('Installment worklist');
    await worklist.getByRole('link', {name:fixture.loanId, exact:true}).first().waitFor();
    assert.equal(await worklist.locator('tbody tr').count(), 2);
    await page.getByRole('link', {name:'Delinquency exceptions', exact:true}).click();
    await label('Loan ID').fill(fixture.loanId);
    await button('Apply filters').click();
    await cell(table('Delinquency exceptions'), 'No matching records.').waitFor();

    await page.goto(origin + '/operational-reports?view=history');
    await label('Request or loan ID').fill(fixture.requestId);
    await search('Search financing history', 403);
    assert.equal(await table('Financing events').count(), 0);
    verified.lender = {marketplaceToFundedLoansToSchedule:true, installments:2,
      numberedRepaymentVisible:true, delinquencyPageScoped:true, unauthorizedHistoryStatus:403};
  } finally {
    await browser.close();
  }
  process.stdout.write(JSON.stringify(verified));
}
main().catch(error => { console.error(error); process.exitCode = 1; });
