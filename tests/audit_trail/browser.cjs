const assert = require('node:assert/strict');
const readline = require('node:readline');
const {chromium} = require('playwright');

async function main() {
  const reader = readline.createInterface({input:process.stdin});
  const {value} = await reader[Symbol.asyncIterator]().next();
  reader.close();
  const fixture = JSON.parse(value);
  const origin = 'http://127.0.0.1:' + process.argv[2];
  const searchPath = '/audit-trail/search';
  const browser = await chromium.launch({executablePath:process.env.CHROMIUM_BIN});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(10000);
    const text = (node, value) => page.locator(node).filter({hasText:value}).waitFor();
    const button = name => page.getByRole('button',{name,exact:true});
    const label = name => page.getByLabel(name,{exact:true});
    const signIn = async (login,outcome = 'Signed in.') => {
      await page.goto(origin + '/audit-trail');
      await label('Login').fill(login);
      await label('Password').fill(fixture.password);
      await button('Sign in').click();
      await text('#status',outcome);
    };
    const signOut = async () => {
      await button('Sign out').click();
      await text('#status','Signed out.');
      assert.equal(await page.locator('#rows tr').count(),0);
    };
    const direct = async (query, expected = 200) => {
      const response = await page.request.get(origin + searchPath + '?' + new URLSearchParams(query));
      assert.equal(response.status(),expected,await response.text());
      return response.json();
    };
    const history = async (params, expected = 200) => {
      const response = await page.request.get(origin + '/history?' + new URLSearchParams(params));
      assert.equal(response.status(), expected, await response.text());
      return response.json();
    };
    const allEvents = async params => {
      const events = [];
      let after;
      do {
        const result = await history(after ? {...params,after} : params);
        assert.ok(result.items.length <= 20);
        events.push(...result.items);
        after = result.nextAfter;
      } while (after);
      assert.equal(new Set(events.map(e => e.AuditEventID)).size,events.length);
      return events;
    };
    const search = async (click = 'Search history',expected = 200) => {
      const [response] = await Promise.all([
        page.waitForResponse(r => new URL(r.url()).pathname === searchPath),button(click).click()
      ]);
      assert.equal(response.status(),expected,await response.text());
      return response.json();
    };
    const keyFor = row => [row.ValidFrom,row.SourceTable,row.HistoryID,row.FieldName].join('/');
    const byField = (rows,name) => rows.find(row => row.FieldName === name);
    const auditRow = field => page.locator('#rows tr').filter({has:page.getByRole('cell',{name:field,exact:true})});

    assert.equal((await page.request.get(origin + searchPath)).status(),401);
    await signIn('audit-owner','Your account does not have Audit Trail access.');
    await direct({requestId:fixture.requestId,actorId:'74'},403);
    await history({requestID:fixture.requestId},403);
    await page.locator('#workspace').waitFor({state:'hidden'});
    await signOut();

    await signIn('audit-admin');
    await text('#coverage','Administrator access');
    const requestRoot = {requestID:fixture.requestId};
    const loanRoot = {loanID:fixture.loanId};
    const events = await allEvents(requestRoot);
    assert.deepEqual(await allEvents(loanRoot),events);
    const types = events.map(e => e.EventType);
    for (const type of ['RequestSubmitted','ReviewApproved','LoanActivated','RepaymentPosted','NoteAppended'])
      assert.ok(types.includes(type),type);
    const edit = events.find(e => e.Changes.Purpose?.old === 'Original equipment purpose');
    assert.equal(edit.Changes.Purpose.new,'<b>Fictional repairs</b>');
    assert.ok(events.find(e => e.EventType === 'LoanActivated').InitiatingUserID);
    const posting = events.find(e => e.EventType === 'RepaymentPosted');
    assert.equal(posting.OperationReference,'audit-repayment');
    assert.equal(posting.ActorUserID,'70');
    const expectedOrder = [...events].sort((a,b) =>
      a.OccurredAt.localeCompare(b.OccurredAt) || Number(BigInt(a.AuditEventID)-BigInt(b.AuditEventID)));
    assert.deepEqual(events,expectedOrder);
    const denials = await allEvents({...loanRoot,outcome:'Denied'});
    assert.ok(denials.some(e => e.ContextID === fixture.attemptId));
    assert.ok(denials.some(e => e.ContextID === fixture.staleId && e.SubjectKey === 'EditDraft/' + fixture.requestId));
    assert.ok(!JSON.stringify(events).includes('Stale edit'));
    const governed = await allEvents({...requestRoot,outcome:'Needs-review'});
    assert.equal(governed.length,1);
    assert.equal(governed[0].AuditEventID,fixture.outcomeId);
    assert.equal(governed[0].Outcome,'Needs-review');
    assert.deepEqual(await allEvents({...requestRoot,eventType:'Manual-review'}),governed);
    assert.deepEqual(await allEvents({...requestRoot,eventType:'manual-review'}),[]);
    assert.equal(governed[0].OutcomeLabel,'Needs manual review');
    const editAttempt = await page.request.get(origin + '/audit-trail/attempt?context=' + fixture.staleId);
    assert.equal(editAttempt.status(),200);
    assert.equal((await editAttempt.json()).items[0].ActionTarget,'EditDraft/' + fixture.requestId);
    assert.deepEqual(await allEvents({...loanRoot,eventType:'RepaymentPosted',from:posting.OccurredAt}),[posting]);
    assert.deepEqual(await allEvents({...loanRoot,eventType:'RepaymentPosted',until:posting.OccurredAt}),[]);
    await history({...requestRoot,...loanRoot},400);
    await history({},400);
    const continuation = (await history(requestRoot)).nextAfter;
    assert.ok(continuation);
    await history({requestID:fixture.rejectedId,after:continuation},400);
    const unrelated = await allEvents({requestID:fixture.rejectedId});
    assert.ok(unrelated.length && unrelated.every(e => !events.some(m => m.AuditEventID === e.AuditEventID)));
    await label('Event search · Loan ID').fill(fixture.loanId);
    await label('Event search · Event type').selectOption('RepaymentPosted');
    await button('Find events').click();
    await text('#cycle-rows','audit-repayment');
    await label('Event search · Event type').selectOption({label:'Manual review opened'});
    await label('Event search · Outcome').selectOption({label:'Needs manual review'});
    await button('Find events').click();
    await text('#cycle-rows','Needs manual review');
    assert.equal(await page.locator('#cycle-rows tr').count(),1);

    await label('Request ID').fill(fixture.requestId);
    const first = await search();
    assert.equal(first.items.length,20);
    await text('#range','Page 1 · 20 rows');
    assert.equal(await page.locator('#rows tr').count(),20);
    const second = await search('Next page');
    await text('#range','Page 2');
    assert(second.items.length > 0);
    assert.equal(new Set([...first.items,...second.items].map(keyFor)).size,20 + second.items.length);
    assert.deepEqual((await search('Previous page')).items,first.items);
    await text('#range','Page 1');
    await direct({requestId:fixture.rejectedId,after:first.nextAfter},400);
    await direct({requestId:fixture.requestId,role:'Administrator'},400);

    await label('Source table').selectOption('LoanRequest');
    await label('Record key').fill(fixture.requestId);
    await label('Verified user ID').fill('70');
    await label('Technical account').fill('borrower_gateway@localhost');
    await label('From (UTC, inclusive)').fill(fixture.editAt);
    const change = await search();
    const purpose = byField(change.items,'Purpose');
    assert.equal(purpose.OldValue,'Original equipment purpose');
    assert.equal(purpose.NewValue,'<b>Fictional repairs</b>');
    assert.equal(purpose.ValidFrom,fixture.editAt);
    assert.equal(change.items.find(row => row.FieldName === 'SubmittedAt').OldValue,null);
    await auditRow('Purpose').getByText('<b>Fictional repairs</b>',{exact:true}).waitFor();
    assert.equal(await page.locator('#rows b').count(),0);
    assert(change.items.every(row => row.VerifiedUserID === '70' && row.TechnicalAccount === 'borrower_gateway@localhost'));
    const beforeEdit = await direct({table:'LoanRequest',recordKey:fixture.requestId,until:fixture.editAt});
    assert(!beforeEdit.items.some(row => row.FieldName === 'Purpose' && row.NewValue === purpose.NewValue));

    const repayment = await direct({table:'Repayment',recordKey:fixture.loanId + '/1'});
    assert.equal(byField(repayment.items,'Amount').NewValue,'250.00');
    assert.equal(byField(repayment.items,'Amount').VerifiedUserID,'70');
    assert.equal(byField(repayment.items,'Amount').TechnicalAccount,'repay_gateway@localhost');
    const cleared = await direct({requestId:fixture.nullableId,table:'LoanRequest',recordKey:fixture.nullableId});
    assert.equal(byField(cleared.items,'Purpose').NewValue,'Fixture for nullable attribute\x01\ufffe');
    assert(cleared.items.some(row => row.FieldName === 'TerminalReason' && row.NewValue === null &&
      row.OldValue === 'Fictional marker'));
    const automated = await direct({requestId:fixture.requestId,table:'RequestEvaluation',technicalAccount:'assessment_worker@localhost'});
    assert(automated.items.some(row => row.FieldName === 'Result' && row.NewValue === 'Pass' && row.VerifiedUserID === null));
    const loan = await direct({requestId:fixture.requestId,table:'Loan',recordKey:fixture.loanId});
    assert.equal(byField(loan.items,'LoanState').NewValue,'Active');
    const allocation = await direct({requestId:fixture.requestId,table:'RepaymentAllocation',
      recordKey:fixture.loanId + '/1/2',at:fixture.allocationAt});
    const amount = byField(allocation.items,'AllocatedPrincipal');
    assert.equal(amount.RequestID,fixture.requestId);
    assert.equal(amount.NewValue,'50.00');

    await label('Request ID').fill(fixture.rejectedId);
    await label('Record key').fill(fixture.rejectedId);
    await label('Verified user ID').fill('');
    await label('Technical account').fill('');
    await label('View').selectOption('asof');
    await label('As-of time (UTC)').fill(fixture.rejectedAt);
    const adminState = await search();
    assert.equal(byField(adminState.items,'TerminalReason').NewValue,fixture.reason);
    assert(byField(adminState.items,'SubmittedIncomeCipher').Redacted);
    assert.equal(byField(adminState.items,'SubmittedIncomeCipher').NewValue,null);
    await page.getByRole('heading',{name:'As-of detail',exact:true}).waitFor();
    await auditRow('TerminalReason').getByText(fixture.reason,{exact:true}).waitFor();
    await direct({requestId:fixture.rejectedId,at:'2020-01-01T00:00:00Z'},400);
    await signOut();

    await signIn('auditor');
    const redacted = await allEvents({loanID:fixture.loanId,eventType:'RepaymentPosted'});
    assert.equal(redacted.length,1);
    assert.equal(redacted[0].ActorUserID,'70');
    assert.equal(redacted[0].OperationReference,null);
    assert.equal(redacted[0].AuditEventID,posting.AuditEventID);
    await history({...requestRoot,after:continuation},400);
    await text('#coverage','Auditor access');
    await label('Attempt correlation ID').fill(fixture.attemptId);
    await button('Find attempt').click();
    await text('#attempt-result','OVERPAYMENT');
    const attempt = await page.locator('#attempt-result').innerText();
    assert(attempt.includes('PostRepayment/' + fixture.loanId) && attempt.includes('repay_gateway@localhost'));
    assert(!attempt.includes('private-rejected-reference'));
    await label('Request ID').fill(fixture.rejectedId);
    await label('Source table').selectOption('LoanRequest');
    await label('Record key').fill(fixture.rejectedId);
    await label('View').selectOption('asof');
    await label('As-of time (UTC)').fill(fixture.rejectedAt);
    const auditorState = await search();
    const terminal = byField(auditorState.items,'TerminalReason');
    assert(terminal.Redacted);
    assert.equal(terminal.NewValue,null);
    await auditRow('TerminalReason').getByText('Redacted',{exact:true}).waitFor();
    assert.equal(await page.getByText(fixture.reason,{exact:true}).count(),0);
    const auditorChanges = await direct({requestId:fixture.rejectedId,table:'LoanRequest',recordKey:fixture.rejectedId,
      from:fixture.rejectedAt});
    assert.equal(byField(auditorChanges.items,'TerminalReason').OldValue,null);
    assert.equal(byField(auditorChanges.items,'TerminalReason').NewValue,null);
    assert.equal(byField(auditorChanges.items,'RequestState').NewValue,'Rejected');

    await label('Request ID').fill(fixture.requestId);
    await label('Source table').selectOption('');
    await label('Record key').fill('');
    await label('View').selectOption('changes');
    await search();
    await text('#range','Page 1');
    const operator = await browser.newContext();
    try {
      const admin = await operator.request.post(origin + '/login',
        {data:{login:'audit-admin',password:fixture.password}});
      assert.equal(admin.status(),200);
      const auth = await admin.json();
      const matrix = await (await operator.request.get(origin + '/matrix')).json();
      const auditor = matrix.find(row => row.RoleCode === 'Auditor');
      const revoked = await operator.request.post(origin + '/permission',{
        headers:{'X-CSRF-Token':auth.csrf},
        data:{role:'Auditor',permission:'loan.read',scope:null,version:Number(auditor.RowVersion)}
      });
      assert.equal(revoked.status(),200,await revoked.text());
      await history({loanID:fixture.loanId},403);
    } finally {
      await operator.close();
    }
    await search('Next page',403);
    await text('#status','Your account does not have Audit Trail access.');
    await page.locator('#workspace').waitFor({state:'hidden'});
    assert.equal(await page.locator('#rows tr').count(),0);
    assert.equal(await page.locator('#attempt-result').innerText(),'');
    await direct({requestId:fixture.rejectedId,at:fixture.rejectedAt},403);
  } finally {
    await browser.close();
  }
}
main().catch(error => {console.error(error);process.exit(1);});
