"""Test-owner fixtures at the assessment handoff. Never installed by the manifest."""
import secrets


def seed_pending(conn, money, request, borrower, *, principal='600.00', term=3, income='15000.00', external='0.00',
                 state='PendingReview', affordable=True):
    context = secrets.token_bytes(16)
    with conn.cursor() as c:
        c.execute("""INSERT INTO LoanRequest(RequestID,BorrowerID,Purpose,Principal,InstallmentCount,PolicyCode,
                     RequestState,SubmittedAt,SubmittedIncomeCipher,SubmittedObligationsCipher,RowVersion)
                     VALUES(%s,%s,'Class supplies',%s,%s,'D1',%s,UTC_TIMESTAMP(6),%s,%s,2)""",
                  (request, borrower, principal, term, state,
                   money.encrypt(income,'LoanRequest',request,'SubmittedIncomeCipher'),
                   money.encrypt(external,'LoanRequest',request,'SubmittedObligationsCipher')))
        c.execute("""INSERT INTO RequestEvaluation(RequestID,EvaluationKind,AttemptNumber,EvaluatedAt,PlatformBurdenCipher,
                     NoDelinquencyPass,AffordabilityPass,CompletedAt,Reason,ContextID)
                     VALUES(%s,'Submission',0,UTC_TIMESTAMP(6),%s,1,%s,IF(%s,UTC_TIMESTAMP(6),NULL),%s,%s)""",
                  (request, money.encrypt('0.00','RequestEvaluation',f'{request}/Submission/{context.hex()}','PlatformBurdenCipher'),
                   affordable if state!='Submitted' else None,state!='Submitted','Seeded submission result',context))


def seed_users(conn):
    members = {1: ('Borrower','Lender'), 2: ('Borrower',), 3: ('Lender',),
               4: ('Lender',), 5: ('Administrator',), 6: ('Auditor',), 7: ('Borrower',), 8: ('Borrower',)}
    with conn.cursor() as c:
        for user, roles in members.items():
            c.execute("""INSERT INTO `User`(UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
                         VALUES(%s,%s,%s,%s,X'01','fiction-no-login')""",
                      (user,f'lending{user}',f'Fiction {user}',f'alias{user}'))
            c.executemany('INSERT INTO UserRole(UserID,RoleCode) VALUES(%s,%s)', [(user, r) for r in roles])
