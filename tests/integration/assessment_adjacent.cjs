const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');

const [url, mode] = process.argv.slice(2);
const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
const pathIs = path => response => new URL(response.url()).pathname === path;

async function login(page, start, user) {
  await page.goto(url + start);
  await page.getByLabel('Login', {exact: true}).fill(user);
  await page.getByLabel('Password', {exact: true}).fill(fixture.password);
  const [response] = await Promise.all([
    page.waitForResponse(pathIs('/login')),
    page.getByRole('button', {name: 'Sign in', exact: true}).click(),
  ]);
  assert.equal(response.status(), 200);
  return (await response.json()).csrf;
}

function post(page, path, csrf, data, headers = {}) {
  return page.request.post(url + path, {headers: {'X-CSRF-Token': csrf, ...headers}, data});
}

async function lending(browser) {
  const administrator = await browser.newPage();
  await login(administrator, '/lending', fixture.users?.admin ?? 'admin');
  const lender = await browser.newPage();
  const lenderCsrf = await login(lender, '/lending', fixture.users?.lender1 ?? 'lender1');
  const otherLender = await browser.newPage();
  await login(otherLender, '/lending', fixture.users?.lender2 ?? 'lender2');
  const review = `/requests/${fixture.request}/review`;
  const contributions = `/requests/${fixture.request}/contributions`;
  const decision = {decision: 'Approve', expectedVersion: 2, reason: 'Integration fixture review'};
  const lenderRole = {'X-Acting-Role': 'Lender'};
  const administratorRole = {'X-Acting-Role': 'Administrator'};
  assert.equal((await post(lender, review, lenderCsrf, decision, administratorRole)).status(), 403);
  await administrator.getByLabel('Acting role').selectOption('Administrator');
  const reviewForm = administrator.locator('#review');
  await reviewForm.getByLabel('Request ID').fill(fixture.request);
  await reviewForm.getByLabel('Current version').fill(String(decision.expectedVersion));
  await reviewForm.getByLabel('Reason', {exact: true}).fill(decision.reason);
  const [approved] = await Promise.all([
    administrator.waitForResponse(pathIs(review)),
    administrator.getByRole('button', {name: 'Record decision'}).click(),
  ]);
  assert.equal(approved.status(), 200, await approved.text());
  assert.equal((await approved.json()).RequestState, 'OpenFunding');
  await administrator.locator('#result').getByText('OpenFunding', {exact: true}).waitFor();
  const [listing] = await Promise.all([
    lender.waitForResponse(pathIs('/fundable-requests')),
    lender.getByRole('button', {name: 'Find requests'}).click(),
  ]);
  assert.equal(listing.status(), 200, await listing.text());
  assert.ok((await listing.json()).items.some(row => String(row.RequestID) === fixture.request));
  const pledge = async (page, amount) => {
    const form = page.locator('#pledge');
    await form.getByLabel('Request ID').fill(fixture.request);
    await form.getByLabel('Amount ($)', {exact: true}).fill(amount);
    const [response] = await Promise.all([
      page.waitForResponse(pathIs(contributions)),
      form.getByRole('button', {name: 'Commit funding'}).click(),
    ]);
    assert.equal(response.status(), 201, await response.text());
    await page.locator('#result').getByRole('heading', {name: 'Contribution receipt'}).waitFor();
    return response;
  };
  const first = await pledge(lender, '350.00');
  const firstHeaders = {...lenderRole, 'Idempotency-Key': first.request().headers()['idempotency-key']};
  assert.equal(first.status(), 201, await first.text());
  const pending = await first.text();
  assert.equal(JSON.parse(pending).loanID, null);
  await pledge(lender, '100.00');
  const final = await pledge(otherLender, '150.00');
  const activated = await final.json();
  assert.match(activated.loanID, /^[1-9][0-9]*$/);
  const replay = await post(lender, contributions, lenderCsrf, {amount: '350.00'}, firstHeaders);
  assert.equal(replay.status(), 201, await replay.text());
  assert.equal(await replay.text(), pending);
  assert.equal((await post(lender, contributions, lenderCsrf, {amount: '349.99'}, firstHeaders)).status(), 409);
  return activated;
}

async function repayment(browser) {
  const borrower = await browser.newPage();
  const csrf = await login(borrower, '/borrower/repayments', fixture.borrower);
  const amount = borrower.locator('input[name=amount]');
  await amount.waitFor();
  if (await borrower.locator('#loan').inputValue() !== fixture.loan) {
    await borrower.locator('#loan').selectOption(fixture.loan);
  }
  const path = `/api/v1/loans/${fixture.loan}/repayments`;
  await amount.fill(fixture.amount);
  const [original] = await Promise.all([
    borrower.waitForResponse(pathIs(path)),
    borrower.getByRole('button', {name: 'Post repayment', exact: true}).click(),
  ]);
  const snapshot = await original.text();
  assert.equal(original.status(), 201, snapshot);
  await borrower.getByRole('heading', {name: 'Repayment posted', exact: true}).waitFor();
  const receipt = JSON.parse(snapshot);
  assert.equal(receipt.loanID, fixture.loan);
  assert.equal(receipt.amount, fixture.amount);

  const args = original.request().postDataJSON();
  const headers = {'Idempotency-Key': original.request().headers()['idempotency-key']};
  const replay = await post(borrower, path, csrf, args, headers);
  assert.equal(replay.status(), 201);
  assert.equal(await replay.text(), snapshot);
  const conflict = await post(borrower, path, csrf, {...args, amount: '1.00'}, headers);
  assert.equal(conflict.status(), 409, await conflict.text());
  assert.equal((await post(borrower, path, '', args, headers)).status(), 403);

  const other = await browser.newPage();
  const wrongCsrf = await login(other, '/borrower/repayments', 'other-borrower');
  assert.equal((await post(other, path, wrongCsrf, args, headers)).status(), 403);
  assert.equal((await post(other, '/audit/changes', wrongCsrf, {request_id: fixture.request})).status(), 403);

  const auditor = await browser.newPage();
  const readCsrf = await login(auditor, '/audit', 'auditor');
  await auditor.getByLabel('Request ID').fill(fixture.request);
  await auditor.getByLabel('Verified user ID').fill(String(fixture.borrowerId));
  const [search] = await Promise.all([
    auditor.waitForResponse(pathIs('/audit/changes')),
    auditor.getByRole('button', {name: 'Search history', exact: true}).click(),
  ]);
  assert.equal(search.status(), 200, await search.text());
  const {rows, truncated} = await search.json();
  assert.equal(truncated, false);
  const key = `${fixture.loan}/${receipt.repaymentNumber}`;
  const posted = rows.find(row => row.SourceTable === 'Repayment' && row.RecordKey === key && row.FieldName === 'Amount');
  assert.equal(posted?.NewValue, fixture.amount);
  assert.equal(posted.TechnicalAccount, 'identity_gateway@localhost');
  assert.equal(posted.VerifiedUserID, String(fixture.borrowerId));
  assert.ok(rows.some(row => row.SourceTable === 'RepaymentAllocation' && row.CorrelationID === posted.CorrelationID));
  await auditor.locator('#rows').getByText(key, {exact: true}).first().waitFor();
  const asOf = await post(auditor, '/audit/as-of', readCsrf,
    {request_id: fixture.request, table: 'Repayment', key, at: posted.ValidFrom});
  assert.equal(asOf.status(), 200, await asOf.text());
  assert.ok((await asOf.json()).rows.some(row => row.FieldName === 'Amount' && row.FieldValue === fixture.amount));

  const admin = await browser.newPage();
  const adminCsrf = await login(admin, '/audit', 'admin');
  const assets = await post(admin, '/api/v1/role-assets', adminCsrf, {role: 'Borrower'});
  assert.equal(assets.status(), 200, await assets.text());
  assert.ok((await assets.json()).some(row => row.PermissionCode === 'repayment.post' && row.ScopeCode === 'OWN'));
  assert.equal((await post(auditor, '/api/v1/role-assets', readCsrf, {role: 'Borrower'})).status(), 403);
  return receipt;
}

async function submitted(page, path, button, method = 'GET', expected = 200) {
  const [response] = await Promise.all([
    page.waitForResponse(response => pathIs(path)(response) && response.request().method() === method),
    button.click(),
  ]);
  assert.equal(response.status(), expected, await response.text());
  return response.json();
}

async function notes(page, target, id) {
  await page.goto(url);
  await page.getByRole('link', {name: 'Oversight notes'}).click();
  await page.getByLabel('Target').selectOption(target);
  await page.getByLabel('ID', {exact: true}).fill(id);
  await submitted(page, '/notes', page.getByRole('button', {name: 'Load notes'}));
}

async function append(page, reason, corrects) {
  await page.getByLabel('Reason', {exact: true}).fill(reason);
  if (corrects) await page.getByLabel('Prior note ID to correct (optional)').fill(corrects);
  const receipt = await submitted(page, '/notes', page.getByRole('button', {name: 'Append note'}), 'POST', 201);
  await page.getByText(reason, {exact: true}).waitFor();
  return receipt;
}

async function operationalRequest(browser) {
  const admin = await browser.newPage();
  await login(admin, '/operational-reports', fixture.users.admin);
  await notes(admin, 'requestID', fixture.request);
  const note = await append(admin, 'Prepare documents for a review.');
  await admin.goto(url);
  await admin.getByRole('link', {name: 'Operational reports'}).click();
  const queue = await submitted(admin, '/review-queue', admin.getByRole('button', {name: 'View queue'}));
  const request = queue.items.find(row => row.RequestID === fixture.request);
  assert.equal(request.Category, 'PendingReview');
  assert.equal(request.LatestNoteAt, note.createdAt);
  const review = await submitted(admin, '/review-queue/' + fixture.request,
    admin.getByRole('button', {name: 'View ' + fixture.request}));
  assert.equal(review.data.AssessmentOutcome, 'Pass');
  await admin.getByRole('heading', {name: 'Review inputs'}).waitFor();
  return note;
}

async function operationalLoan(browser) {
  const loanPath = '/api/v1/loans/' + fixture.loan;
  const admin = await browser.newPage();
  await login(admin, '/loan-delinquency', fixture.users.admin);
  await admin.getByLabel('Loan ID').fill(fixture.loan);
  const worklist = await submitted(admin, '/api/v1/installments', admin.getByRole('button', {name: 'Load report'}));
  assert.equal(worklist.items.length, 3);
  assert.equal(worklist.totals.totalRemaining, '600.00');
  const detail = await submitted(admin, loanPath, admin.getByRole('button', {name: 'View loan ' + fixture.loan}).first());
  assert.equal(detail.data.schedule.length, 3);
  const evaluation = await submitted(admin, '/api/v1/admin/loans/' + fixture.loan + '/evaluate',
    admin.getByRole('button', {name: 'Evaluate now'}), 'POST');
  assert.equal(evaluation.condition, 'Current');
  await admin.getByRole('status').getByText('Evaluation saved: Current.', {exact: true}).waitFor();

  await notes(admin, 'loanID', fixture.loan);
  const original = await append(admin, 'Check repayment progress.');
  await append(admin, 'Correction: borrower contacted.', original.noteID);
  await admin.getByText('Check repayment progress.', {exact: true}).waitFor();
  const afterNotes = await admin.request.get(url + loanPath, {headers: {'X-Acting-Role': 'Administrator'}});
  assert.equal(afterNotes.status(), 200);
  assert.equal((await afterNotes.json()).data.loan.outstandingPrincipal, '600.00');

  const lender = await browser.newPage();
  const lenderCsrf = await login(lender, '/loan-delinquency', fixture.users.lender1);
  await lender.getByLabel('Acting role').selectOption('Lender');
  await lender.getByLabel('Loan ID').fill(fixture.loan);
  const lendingView = await submitted(lender, '/api/v1/installments', lender.getByRole('button', {name: 'Load report'}));
  assert.equal(lendingView.items.length, 3);
  await submitted(lender, loanPath, lender.getByRole('button', {name: 'View loan ' + fixture.loan}).first());
  await lender.getByRole('heading', {name: 'Loan ' + fixture.loan}).waitFor();
  assert.equal(await lender.getByRole('button', {name: 'Evaluate now'}).isVisible(), false);
  assert.equal((await post(lender, '/api/v1/admin/loans/' + fixture.loan + '/evaluate',
    lenderCsrf, {}, {'X-Acting-Role': 'Lender'})).status(), 403);
  const outsider = await browser.newPage();
  await login(outsider, '/loan-delinquency', fixture.users.outsider);
  const hidden = await outsider.request.get(url + loanPath, {headers: {'X-Acting-Role': 'Lender'}});
  assert.equal(hidden.status(), 404);

  const borrower = await browser.newPage();
  await login(borrower, '/borrower/repayments', fixture.users.borrower);
  const amount = borrower.locator('input[name=amount]');
  await amount.fill('600.00');
  const receipt = await submitted(borrower, loanPath + '/repayments',
    borrower.getByRole('button', {name: 'Post repayment'}), 'POST', 201);
  await borrower.getByRole('heading', {name: 'Repayment posted', exact: true}).waitFor();

  const auditor = await browser.newPage();
  await login(auditor, '/operational-reports', fixture.users.auditor);
  await auditor.getByLabel('Acting role').selectOption('Auditor');
  await auditor.getByLabel('From month (UTC)').fill(fixture.month);
  await auditor.getByLabel('Through month (UTC)').fill(fixture.month);
  const report = await submitted(auditor, '/reports/monthly', auditor.getByRole('button', {name: 'View repayments'}));
  assert.equal(report.totals.GrandTotalPrincipal, fixture.monthlyTotal);
  await auditor.getByRole('heading', {name: 'Repayments by UTC month'}).waitFor();
  const denied = await auditor.request.get(url + '/review-queue/' + fixture.request,
    {headers: {'X-Acting-Role': 'Auditor'}});
  assert.equal(denied.status(), 403);
  return {...receipt, originalNote: original.noteID};
}

async function main() {
  const actions = {lending, repayment, 'operational-request': operationalRequest, 'operational-loan': operationalLoan};
  assert.ok(Object.hasOwn(actions, mode));
  const browser = await chromium.launch({executablePath: process.env.CHROMIUM_BIN});
  try {
    console.log(JSON.stringify(await actions[mode](browser)));
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
