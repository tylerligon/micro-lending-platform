const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const input = readline.createInterface({input:process.stdin});
  const lines = input[Symbol.asyncIterator]();
  const read = async () => JSON.parse((await lines.next()).value);
  const report = (phase, data) => console.log(phase + ' ' + JSON.stringify(data));
  const fixture = await read();
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(15000);
    const button = name => page.getByRole('button', {name, exact:true});
    const label = name => page.getByLabel(name, {exact:true});
    const status = message => page.getByRole('status').filter({hasText:message}).waitFor();
    const summary = message => page.locator('#cancel-summary').filter({hasText:message}).waitFor();

    async function signIn(name) {
      await page.goto(origin + '/review-queue');
      await label('Login').fill(name);
      await label('Password').fill('Fictional test password');
      await button('Sign in').click();
      await status('Signed in.');
    }
    async function lookup(id) {
      await label('Request ID').fill(id);
      await button('Look up request').click();
      await summary('Request #' + id);
    }
    async function post(expected) {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === '/requests/' + fixture.cancel + '/cancel'),
        button('Confirm cancellation').click()
      ]);
      assert.equal(response.status(), expected, await response.text());
      return response.json();
    }

    await signIn('credit-admin');
    await lookup(fixture.cancel);
    await summary('OpenFunding');
    await summary('2 pending commitments');
    const initialReason = label('Cancellation reason');
    assert.equal(await initialReason.getAttribute('maxlength'), '1000');
    await initialReason.fill(fixture.reason);
    report('opened', {pending:2, maxLength:1000});
    assert.equal(await read(), 'metadata-changed');
    const stale = await post(422);
    assert.equal(stale.field, 'reason');
    await status('The cancellation reason does not match the current form.');
    await lookup(fixture.cancel);
    assert.equal(await label('Short cancellation reason').getAttribute('maxlength'), '12');
    report('stale', {status:422, field:stale.field, refreshedMaxLength:12, context:stale.error.attempt_context_id});

    assert.equal(await read(), 'metadata-restored');
    await lookup(fixture.cancel);
    await label('Cancellation reason').fill(fixture.reason);
    const cancelled = await post(200);
    await status('Request #' + fixture.cancel + ' cancelled. Released commitments: 2.');
    await lookup(fixture.cancel);
    await summary('Cancelled');
    await button('Confirm cancellation').waitFor({state:'hidden'});
    report('cancelled', cancelled);

    assert.equal(await read(), 'expired');
    await lookup(fixture.expires);
    await summary('Expired');
    await summary('0 pending commitments');
    await button('Confirm cancellation').waitFor({state:'hidden'});
    await button('Sign out').click();
    await status('Signed out.');
    await signIn('auditor');
    await page.getByRole('heading', {name:'Requests', exact:true}).waitFor();
    await button('Look up request').waitFor({state:'hidden'});
    const forbidden = await page.request.get(origin + '/admin/review/cancellation?requestID=' + fixture.cancel);
    assert.equal(forbidden.status(), 403);
    report('verified', {administratorSawReleasedCommitments:2, administratorSawExpiredState:true,
      auditorLookupHidden:true, auditorDirectLookup:403});
  } finally {
    input.close();
    await browser.close();
  }
}

main().catch(error => {console.error(error); process.exitCode = 1;});
