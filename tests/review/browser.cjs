const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const input = reader[Symbol.asyncIterator]();
  const {value:password} = await input.next();
  const barrier = async (stage, details) => {
    console.log(stage + ' ' + JSON.stringify(details));
    assert.equal((await input.next()).value, 'continue');
  };
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const context = await browser.newContext();
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    const roleButton = name => page.getByRole('button',{name,exact:true});
    const status = text => page.locator('#status').filter({hasText:text}).waitFor();
    const direct = (path, data, csrf = true) => page.evaluate(async ({path,data,csrf}) => {
      let config;
      if (data !== undefined) {
        const session = await (await fetch('/session')).json();
        config = {method:'POST', headers:{'Content-Type':'application/json','X-CSRF-Token':csrf ? session.csrf : ''},
                  body:JSON.stringify(data)};
      }
      const response = await fetch(path, config);
      return {status:response.status,body:await response.json()};
    }, {path,data,csrf});
    const signIn = async (path, login, expected) => {
      await page.goto(origin + path);
      await page.getByLabel('Login',{exact:true}).fill(login);
      await page.getByLabel('Password',{exact:true}).fill(password);
      await roleButton('Sign in').click();
      await status(expected ?? 'Signed in.');
    };
    const signOut = async () => { await roleButton('Sign out').click(); await status('Signed out.'); };
    const saveProfile = async income => {
      await page.getByLabel('Monthly income',{exact:true}).fill(income);
      await page.getByLabel('Monthly obligations outside this platform').fill('0');
      await roleButton('Save profile').click();
      await status('Profile saved.');
    };
    const borrowerDraft = async purpose => {
      await page.getByLabel('Purpose',{exact:true}).fill(purpose);
      await page.getByLabel('Requested principal').fill('600');
      await page.getByLabel('Installment count').selectOption('3');
      const [saved] = await Promise.all([page.waitForResponse(r => r.url() === origin + '/borrower/requests'),
        roleButton('Create draft').click()]);
      assert.equal(saved.status(),201);
      const {RequestID} = await saved.json();
      await status('Draft #' + RequestID + ' saved.');
      const row = page.getByRole('row').filter({has:page.getByRole('cell',{name:'#' + RequestID,exact:true})});
      await row.getByRole('button',{name:'Submit',exact:true}).click();
      await status(new RegExp('Request #' + RequestID + ' ·'));
      return RequestID;
    };
    const queue = '/admin/review/queue';
    const reviewPath = id => '/requests/' + id + '/review';
    const detailPath = id => '/admin/review/requests/' + id;
    const open = async id => {
      await roleButton('Review request #' + id).click();
      await page.getByRole('heading',{name:'Review request #' + id,exact:true}).waitFor();
    };
    const filter = async (category, from = '', to = '') => {
      await page.getByLabel('Category',{exact:true}).selectOption(category);
      await page.getByLabel('Submitted from (UTC)',{exact:true}).fill(from);
      await page.getByLabel('Submitted through (UTC)',{exact:true}).fill(to);
      const [response] = await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === queue),
        roleButton('Apply filters').click()]);
      assert.equal(response.status(),200);
      await page.locator('#filters button:enabled').waitFor();
      return response.json();
    };

    assert.equal((await page.request.get(origin + queue)).status(),401);
    await signIn('/borrower','review-borrower');
    await saveProfile('7000.00');
    const approve = await borrowerDraft('Fictional repairs');
    const reject = await borrowerDraft('Fictional training');
    const withdrawn = await borrowerDraft('Fictional withdrawal');
    const withdrawnRow = page.getByRole('row').filter({
      has:page.getByRole('cell',{name:'#' + withdrawn,exact:true})
    });
    await withdrawnRow.getByRole('button',{name:'Cancel request',exact:true}).click();
    await page.getByLabel('Cancellation reason',{exact:true}).fill('Withdraw the request');
    await roleButton('Confirm cancellation').click();
    await status('Request #' + withdrawn + ' cancelled.');
    assert.equal(await withdrawnRow.getByRole('button',{name:'Cancel request',exact:true}).count(),0);

    // Additional submitted requests exercise the queue page boundary.
    for (let index = 0; index < 19; index++) {
      const draft = await direct('/borrower/requests',{purpose:'Paging fixture ' + index,principal:'600',installmentCount:'3'});
      assert.equal(draft.status,201);
      const submission = await direct('/borrower/requests/' + draft.body.RequestID + '/submit',
        {expectedVersion:draft.body.RowVersion});
      assert.equal(submission.status,200);
      assert.equal(submission.body.RequestState,'PendingReview');
    }
    await saveProfile('199.99');
    const failed = await borrowerDraft('Automatic failure fixture');
    assert.match(await page.getByRole('status').textContent(),/Rejected/);
    assert.equal((await direct(queue)).status,403);
    assert.equal((await direct('/lending-form?form=review')).status,403);
    assert.equal((await direct(reviewPath(approve),{decision:'Approve',reason:'Forbidden',expectedVersion:2})).status,403);
    await signOut();

    await signIn('/review-queue','auditor');
    assert.equal((await direct(detailPath(approve))).status,403);
    assert.equal((await direct('/lending-form?form=review')).status,403);
    assert.equal((await direct(reviewPath(approve),{decision:'Approve',reason:'Read only',expectedVersion:2})).status,403);
    assert.equal(await page.getByRole('button',{name:/Review request #/}).count(),0);
    const first = await filter('PendingReview');
    assert.equal(first.items.length,20);
    assert.equal(first.items[0].RequestID,approve);
    assert.equal(first.items[0].BorrowerID,'70');
    const visibleKeys = Object.keys(first.items[0]);
    for (const field of ['Purpose','SubmittedIncomeCipher','ContextHex','inputs','RowVersion','PrivateEmailCipher']) {
      assert(!visibleKeys.includes(field), field + ' exposed to Auditor');
    }
    const [secondResponse] = await Promise.all([page.waitForResponse(r => new URL(r.url()).searchParams.has('after')),
      roleButton('Next page').click()]);
    const second = await secondResponse.json();
    assert.equal(second.items.length,1);
    assert.equal(new Set([...first.items,...second.items].map(row => row.RequestID)).size,21);
    await roleButton('First page').waitFor();
    assert.equal(await page.locator('#rows tr').count(),1);
    const day = first.items[0].SubmittedAt.slice(0,10);
    assert.equal((await filter('PendingReview',day,day)).items.length,20);
    assert.deepEqual((await filter('PendingReview','2020-01-01','2020-01-01')).items,[]);
    await page.getByText('No requests match these filters.').waitFor();
    assert.equal((await direct(queue + '?actor=74')).status,400);
    assert.equal((await direct(queue + '?category=OpenFunding&after=' + first.nextAfter)).status,400);
    await signOut();

    await signIn('/review-queue','review-admin');
    assert.equal((await direct(detailPath(failed))).status,404);
    assert.equal((await direct(reviewPath(failed),{decision:'Approve',reason:'Override',expectedVersion:2})).status,409);
    await open(approve);
    await page.getByText('$7000.00',{exact:true}).waitFor();
    await page.getByText('Fictional repairs',{exact:true}).waitFor();
    await page.getByRole('link',{name:'Oversight notes for this request'}).click();
    await page.getByRole('heading',{name:'Notes for Request #' + approve,exact:true}).waitFor();
    await page.getByLabel('Note and reason').fill('Reviewed the submitted documents.');
    await roleButton('Append note').click();
    await status(/Note #[0-9]+ saved/);
    await page.goBack();
    await page.locator('#filters button:enabled').waitFor();
    let enterLookup, finishLookup;
    const lookupStarted = new Promise(resolve => { enterLookup = resolve; });
    const finishRefresh = new Promise(resolve => { finishLookup = resolve; });
    await page.route(origin + '/admin/review/cancellation', async route => {
      enterLookup();
      await finishRefresh;
      await route.continue();
    }, {times:1});
    const refresh = filter('PendingReview');
    try {
      await Promise.race([lookupStarted, refresh]);
      assert(await roleButton('Review request #' + approve).isDisabled(),
        'The previous queue rows must wait for the refresh before opening a request');
    } finally {
      finishLookup();
      const withNote = await refresh;
      assert(withNote.items.find(row => row.RequestID === approve).LatestNoteAt);
    }
    await open(approve);
    const info = (await direct(detailPath(approve))).body;
    assert.equal(info.inputs.monthlyIncome,'7000.00');
    assert.equal(info.inputs.platformBurden,'0.00');
    assert.equal((await direct(reviewPath(approve),{decision:'Approve',reason:'No token',expectedVersion:'2'},false)).status,403);
    const reason = page.getByLabel('Decision reason',{exact:true});
    assert.equal(await reason.getAttribute('maxlength'),'1000');
    await reason.fill('This was valid when opened.');
    await barrier('opened', {request:approve, version:info.request.RowVersion});
    const [stale] = await Promise.all([page.waitForResponse(r => new URL(r.url()).pathname === reviewPath(approve)),
      roleButton('Approve request').click()]);
    assert.equal(stale.status(),422);
    const denied = await stale.json();
    assert.equal(denied.error.code,'INVALID_FIELD');
    assert.equal(denied.field,'reason');
    const bypass = await direct(reviewPath(approve),{decision:'Approve',reason:'Direct long reason',
      expectedVersion:info.request.RowVersion});
    assert.equal(bypass.status,422);
    assert.equal(bypass.body.field,'reason');

    await page.reload();
    await open(approve);
    const refreshed = page.getByLabel('Short review reason',{exact:true});
    assert.equal(await refreshed.getAttribute('maxlength'),'12');
    await refreshed.pressSequentially('This reason is too long');
    assert.equal((await refreshed.inputValue()).length,12);
    await barrier('refreshed', {contexts:[denied.error.context_id,bypass.body.error.context_id]});
    await page.reload();
    await open(approve);
    assert.equal((await direct('/workflow',{action:'ApproveRequest',state:'PendingReview',enabled:false,version:0})).status,200);
    await page.getByLabel('Decision reason',{exact:true}).fill('Tried from a stale screen.');
    await roleButton('Approve request').click();
    await status(/no longer available/);
    await open(approve);
    assert.equal(await roleButton('Approve request').count(),0);
    await roleButton('Reject request').waitFor();
    assert.equal((await direct('/workflow',{action:'ApproveRequest',state:'PendingReview',enabled:true,version:1})).status,200);
    await roleButton('Close details').click();

    await open(approve);
    await page.getByLabel('Decision reason',{exact:true}).fill('Verified the frozen inputs.');
    await roleButton('Approve request').click();
    await status(/Funding closes/);
    let stalled = await filter('OpenFunding');
    assert.deepEqual(stalled.items.map(row => row.RequestID),[approve]);
    assert.equal(Date.parse(stalled.items[0].FundingDeadlineAt)-Date.parse(stalled.items[0].ApprovedAt),14*86400000);
    assert.equal((await direct(reviewPath(approve),{decision:'Approve',reason:'Duplicate',expectedVersion:info.request.RowVersion})).status,409);

    await filter('PendingReview');
    await open(reject);
    await page.getByLabel('Decision reason',{exact:true}).fill('Application evidence was incomplete.');
    await roleButton('Reject request').click();
    await status(new RegExp('Request #' + reject + ' · Rejected request'));
    await signOut();

    await signIn('/review-queue','lender1','Your account does not have access to this action.');
    const funding = await page.evaluate(async id => {
      const session = await (await fetch('/session')).json();
      const response = await fetch('/requests/' + id + '/contributions',{method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':session.csrf,'Idempotency-Key':'review-browser-test'},
        body:JSON.stringify({amount:'50.00'})});
      return {status:response.status,body:await response.json()};
    }, approve);
    assert.equal(funding.status,201,JSON.stringify(funding.body));
    await signOut();

    await signIn('/review-queue','review-admin');
    stalled = await filter('OpenFunding');
    assert.deepEqual(stalled.items,[]);
    const admin = await page.context().newPage();
    try {
      await admin.goto(origin + '/');
      const classes = admin.getByLabel('Role class',{exact:true});
      await classes.getByRole('option',{name:'Auditor',exact:true}).waitFor({state:'attached'});
      assert.deepEqual(await classes.locator('option').allTextContents(), ['Borrower','Lender','Administrator','Auditor']);
      const permissions = admin.getByLabel('Permission from matrix',{exact:true});
      await permissions.getByRole('option',{name:'request.review',exact:true}).waitFor({state:'attached'});
    } finally {
      await admin.close();
    }
    const matrix = (await direct('/matrix')).body;
    const adminRole = matrix.find(row => row.RoleCode === 'Administrator');
    assert.equal((await direct('/permission',{role:'Administrator',permission:'request.review',scope:null,
      version:Number(adminRole.RowVersion)})).status,200);
    await filter('PendingReview');
    assert.equal(await page.getByRole('button',{name:/Review request #/}).count(),0);
    assert.equal((await direct(detailPath(first.items[2].RequestID))).status,403);
    console.log(JSON.stringify({Approve:approve,Reject:reject,FailedAssessment:failed}));
  } finally {
    reader.close();
    await browser.close();
  }
}
main().catch(error => {console.error(error); process.exit(1);});
