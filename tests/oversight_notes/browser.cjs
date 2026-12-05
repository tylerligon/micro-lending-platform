const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const {value:password} = await reader[Symbol.asyncIterator]().next();
  reader.close();
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const pagePath = '/admin/oversight-notes';
  const list = pagePath + '/list';
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const button = name => page.getByRole('button',{name,exact:true});
    const status = value => page.getByRole('status').filter({hasText:value}).waitFor();
    const heading = value => page.getByRole('heading',{name:value,exact:true});
    const signIn = async (path,login,expected) => {
      await page.goto(origin + path);
      await page.getByLabel('Login',{exact:true}).fill(login);
      await page.getByLabel('Password',{exact:true}).fill(password);
      await button('Sign in').click();
      await status(expected);
    };
    const direct = async (data,headers = {}) => {
      const session = await (await page.request.get(origin + '/session')).json();
      return page.request.post(origin + '/notes',{data,headers:{'X-CSRF-Token':session.csrf,...headers}});
    };
    const append = async value => {
      await page.getByLabel('Note and reason').fill(value);
      const responsePromise = page.waitForResponse(response => response.url() === origin + '/notes');
      await button('Append note').click();
      const response = await responsePromise;
      assert.equal(response.status(),201,await response.text());
      const note = await response.json();
      assert.match(note.createdAt,/Z$/);
      await status('Note #' + note.noteID + ' saved.');
      await heading('Note #' + note.noteID).waitFor();
      return note;
    };

    assert.equal((await page.request.get(origin + list)).status(),401);
    await signIn(pagePath,'borrower','Your account does not have permission for this action.');
    assert.equal((await page.request.get(origin + list + '?loanID=401')).status(),403);
    assert.equal((await direct({loanID:'401',noteText:'Denied borrower note'})).status(),403);
    await button('Sign out').click();
    await status('Signed out.');

    await signIn(pagePath + '?requestID=201','notes-admin','Signed in.');
    await heading('Notes for Request #201').waitFor();
    const note = page.getByLabel('Note and reason',{exact:true});
    await note.fill('😀'.repeat(4000));
    assert.equal(await note.evaluate(control => control.validity.valid),true);
    await note.fill('😀'.repeat(4001));
    assert.equal(await note.evaluate(control => control.validity.customError),true);
    const first = await append('Verified request documentation.');
    const valid = {loanID:'401',noteText:'Fictional note'};
    assert.equal((await direct(valid,{'X-CSRF-Token':''})).status(),403);
    assert.equal((await direct(valid,{Origin:'https://example.test'})).status(),403);
    assert.equal((await direct({...valid,actorID:74,createdAt:'2000-01-01'})).status(),400);
    assert.equal((await direct({...valid,requestID:'201'})).status(),400);
    assert.equal((await direct({noteText:'Missing target'})).status(),400);
    assert.equal((await direct({...valid,noteText:'  \n\t '})).status(),400);
    assert.equal((await direct({...valid,noteText:'x'.repeat(4001)})).status(),400);
    assert.equal((await direct({...valid,loanID:'99999'})).status(),404);
    assert.equal((await page.request.get(origin + list + '?loanID=99999')).status(),404);
    assert.equal((await page.request.get(origin + list + '?loanID=401&requestID=201')).status(),400);
    assert.equal((await direct({...valid,correctsNoteID:first.noteID})).status(),400);
    assert.equal((await direct({...valid,correctsNoteID:'99999'})).status(),400);

    for (let i = 1; i <= 20; i++) {
      const text = i === 20 ? '😀'.repeat(4000) : 'Fictional request note ' + i;
      const response = await direct({requestID:'201',noteText:text});
      assert.equal(response.status(),201,await response.text());
    }
    await button('Load notes').click();
    await button('Older notes').waitFor();
    assert.equal(await page.locator('#notes article').count(),20);
    assert.equal(await page.locator('.note-text').first().textContent(),'😀'.repeat(4000));
    assert.equal(await heading('Note #' + first.noteID).count(),0);
    await button('Older notes').click();
    await heading('Note #' + first.noteID).waitFor();
    assert.equal(await page.locator('#notes article').count(),1);
    await button('Newest notes').click();
    await button('Older notes').waitFor();

    const lostResponse = async route => {
      const response = await route.fetch();
      assert.equal(response.status(),201);
      await route.abort();
    };
    await page.route(origin + '/notes',lostResponse);
    await page.getByLabel('Note and reason').fill('Verified again after receiving updated records.');
    await button('Append note').click();
    await status('The save result is unconfirmed.');
    assert(await button('Append note').isDisabled());
    await page.unroute(origin + '/notes',lostResponse);
    await button('Load notes').click();
    await page.getByText('Verified again after receiving updated records.',{exact:true}).waitFor();
    assert.equal(await page.getByText('Verified again after receiving updated records.',{exact:true}).count(),1);

    await page.getByLabel('Record type').selectOption('loanID');
    await page.getByLabel('Record ID').fill('401');
    await button('Load notes').click();
    await heading('Notes for Loan #401').waitFor();
    const original = await append('<b>Verified the wrong month</b>');
    await button('Correct note #' + original.noteID).click();
    assert.equal(await page.getByLabel('Corrects note ID').inputValue(),original.noteID);
    const correction = await append('February is correct. The prior note used the wrong month.');
    await page.getByText('Corrects note #' + original.noteID,{exact:true}).waitFor();
    await page.getByText('<b>Verified the wrong month</b>',{exact:true}).waitFor();
    assert.equal(await page.locator('#notes b').count(),0);
    const entries = page.locator('#notes article');
    assert.equal(await entries.count(),2);
    assert.equal(await entries.first().locator('.note-meta').first().textContent(),
      correction.createdAt + ' · Administrator #74');
    assert.equal(await button('Edit note').count(),0);
    assert.equal(await button('Delete note').count(),0);

    await button('Sign out').click();
    await status('Signed out.');
    assert.equal(await entries.count(),0);
    await signIn(pagePath + '?loanID=401','auditor','Signed in.');
    await heading('Note #' + correction.noteID).waitFor();
    assert.equal(await entries.count(),2);
    assert.equal(await button('Append note').count(),0);
    assert.equal(await button('Correct note #' + original.noteID).count(),0);
    assert.equal((await direct(valid)).status(),403);
  } finally {
    await browser.close();
  }
}

main().catch(error => {console.error(error);process.exitCode = 1;});
