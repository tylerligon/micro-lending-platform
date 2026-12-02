-- Fictional envelopes and trusted decrypted values ONLY. No encryption claim.
DELIMITER //
CREATE PROCEDURE test_assert(IN ok BOOLEAN, IN message VARCHAR(128))
BEGIN
 IF ok IS NULL OR NOT ok THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT=message; END IF;
 SET @passed=COALESCE(@passed,0)+1;
END //
CREATE PROCEDURE test_reject(IN statement_text TEXT)
BEGIN
 DECLARE failed BOOLEAN DEFAULT FALSE;
 SET @sql=statement_text;
 PREPARE stmt FROM @sql;
 BEGIN
  DECLARE CONTINUE HANDLER FOR SQLEXCEPTION SET failed=TRUE;
  EXECUTE stmt;
 END;
 DEALLOCATE PREPARE stmt;
 CALL test_assert(failed,'Expected failure');
END //
CREATE TRIGGER test_interrupt BEFORE INSERT ON AuditChange FOR EACH ROW
BEGIN
 IF @interrupt=1 THEN SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT='Injected interruption before commit'; END IF;
END //
CREATE PROCEDURE test_assess(IN rid BIGINT UNSIGNED, IN ic BLOB, IN oc BLOB, IN bc BLOB,
 IN inc TEXT, IN obl TEXT, IN burden TEXT)
BEGIN
 CALL sp_prepare_assessment(rid);
 CALL sp_assess_request(rid,ic,oc,bc,inc,obl,burden);
END //
CREATE PROCEDURE fixture(IN label VARCHAR(40), IN income TEXT, IN principal TEXT)
BEGIN
 CALL sp_create_user(1,label,label,label,X'01','test-only');
 SET @borrower=(SELECT UserID FROM `User` WHERE LoginName=label);
 CALL sp_set_role(1,@borrower,'Borrower',1);
 CALL sp_save_profile(@borrower,NULL,income,'100',X'01',X'02');
 IF label IN ('platform_burden','platform_short') THEN
  CALL sp_create_loan_request(@borrower,'Other live request','600',3);
  SET @other=(SELECT MAX(RequestID) FROM LoanRequest WHERE BorrowerID=@borrower);
  CALL sp_prepare_submission(@borrower,@other,0);
  CALL sp_submit_request(@borrower,@other,@ml_submit_context,income,'100',X'31',X'32',X'33');
 END IF;
 CALL sp_create_loan_request(@borrower,'Assessment fixture',principal,3);
 SET @request=(SELECT MAX(RequestID) FROM LoanRequest WHERE BorrowerID=@borrower);
 CALL sp_prepare_submission(@borrower,@request,0);
 IF label IN ('platform_burden','platform_short') THEN
  CALL test_assert(@ml_submit_burden=200,'Retained other live request burden');
 END IF;
 CALL sp_submit_request(@borrower,@request,@ml_submit_context,income,'100',X'11',X'12',X'13');
END //
DELIMITER ;
INSERT INTO `User` (UserID,LoginName,DisplayName,PublicAlias,PrivateEmailCipher,PasswordHash)
VALUES(1,'assessment_admin','Admin','assessment_admin',X'01','test-only');
INSERT INTO UserRole(UserID,RoleCode) VALUES(1,'Administrator');
SET @passed=0;
CALL fixture('exact_boundary','300','600');
SET @evaluation=(SELECT EvaluationID FROM RequestEvaluation WHERE RequestID=@request);
-- Current income now cannot afford the loan; only the submitted 300/100 matters.
CALL sp_save_profile(@borrower,0,'1','100',X'21',X'22');
CALL test_reject('CALL test_assess(@request,X''21'',X''22'',X''13'',''1'',''100'',''0'')');
CALL test_assert((SELECT CompletedAt IS NULL FROM RequestEvaluation WHERE EvaluationID=@evaluation),'Wrong envelopes leave incomplete');
CALL test_reject('CALL test_assess(@request,X''11'',X''12'',X''13'',''300.001'',''100'',''0'')');
SET @interrupt=1;
CALL test_reject('CALL test_assess(@request,X''11'',X''12'',X''13'',''300'',''100'',''0'')');
SET @interrupt=0;
CALL test_assert((SELECT RequestState='Submitted' AND RowVersion=1 FROM LoanRequest WHERE RequestID=@request),'Interrupted request stays Submitted');
CALL test_assert((SELECT CompletedAt IS NULL AND AffordabilityPass IS NULL AND Result IS NULL AND Reason IS NULL FROM RequestEvaluation WHERE EvaluationID=@evaluation),'Interrupted evaluation rolls back');
CALL test_assert((SELECT COUNT(*)=0 FROM AuditEvent WHERE EventType='AssessmentCompleted'),'Interrupted success audit rolls back');
CALL test_assert((SELECT COUNT(*)=3 AND COUNT(DISTINCT ContextID)=3
    FROM AuditEvent WHERE SubjectType='Attempt' AND SubjectKey=CONCAT('AssessRequest/',@request)
      AND ServiceActor='Assessment' AND OperationID IS NULL
      AND ((EventType='AttemptRejected' AND Outcome='Denied' AND ReasonCode IN ('CIPHER_INVALID','INVALID_INPUT'))
        OR (EventType='TransactionFailed' AND Outcome='Failed' AND ReasonCode='INTEGRITY_FAILURE'))),
    'Distinct durable denial and integrity failure events');
CALL test_assess(@request,X'11',X'12',X'13','300','100','0');
CALL test_assert((SELECT RequestState='PendingReview' AND RowVersion=2 AND PolicyCode='D1' AND TerminalReason IS NULL FROM LoanRequest WHERE RequestID=@request),'200 available passes');
CALL test_assert((SELECT AffordabilityPass=1 AND NoDelinquencyPass=1 AND Result='Pass' AND CompletedAt>=EvaluatedAt AND Reason='AFFORDABILITY_PASS; NO_DELINQUENCY' AND PlatformBurdenCipher=X'13' FROM RequestEvaluation WHERE EvaluationID=@evaluation),'Completed retained evaluation');
CALL test_reject('UPDATE RequestEvaluation SET Reason=''rewritten'' WHERE EvaluationID=@evaluation');
CALL test_reject('DELETE FROM RequestEvaluation WHERE EvaluationID=@evaluation');
CALL test_reject('UPDATE RequestEvaluation SET NoDelinquencyPass=0 WHERE EvaluationID=@evaluation');
SET @completed=(SELECT CompletedAt FROM RequestEvaluation WHERE EvaluationID=@evaluation);
CALL test_assess(@request,NULL,NULL,NULL,NULL,NULL,NULL);
CALL test_assert((SELECT COUNT(*)=1 FROM AuditEvent WHERE EventType='AssessmentCompleted' AND SubjectType='RequestEvaluation' AND SubjectKey=CAST(@evaluation AS CHAR)),'Retry has one success event');
CALL test_assert((SELECT COUNT(*)=1 AND MAX(CompletedAt)=@completed FROM RequestEvaluation WHERE RequestID=@request),'Retry has one unchanged evaluation');
-- Review can progress independently; replay must never move it backwards.
UPDATE LoanRequest SET RequestState='OpenFunding',RowVersion=RowVersion+1 WHERE RequestID=@request;
CALL test_assess(@request,NULL,NULL,NULL,NULL,NULL,NULL);
CALL test_assert((SELECT RequestState='OpenFunding' AND RowVersion=3 FROM LoanRequest WHERE RequestID=@request),'Replay preserves downstream state');

CALL fixture('one_cent_short','299.99','600');
CALL test_assess(@request,X'11',X'12',X'13','299.99','100','0');
CALL test_assert((SELECT RequestState='Rejected' AND TerminalReason='AFFORDABILITY_FAIL; NO_DELINQUENCY' FROM LoanRequest WHERE RequestID=@request),'199.99 available rejects');
CALL test_assert((SELECT Result='Fail' AND AffordabilityPass=0 AND NoDelinquencyPass=1 FROM RequestEvaluation WHERE RequestID=@request),'Affordability failure retained');

-- Final installment is 33.34 for 100/3; 33.33 available must fail.
CALL fixture('rounding_remainder','133.33','100');
CALL test_assess(@request,X'11',X'12',X'13','133.33','100','0');
CALL test_assert((SELECT RequestState='Rejected' FROM LoanRequest WHERE RequestID=@request),'Final installment remainder included');

-- Create a real overdue unpaid installment, then submit a second request.
CALL fixture('delinquent','500','600');
UPDATE LoanRequest SET RequestState='Funded' WHERE RequestID=@request;
INSERT INTO Loan(RequestID,ActivatedAt,LastEvaluatedAt) VALUES(@request,'2020-01-01','2020-01-01');
SET @loan=LAST_INSERT_ID();
INSERT INTO Installment(LoanID,InstallmentNumber,DueDate,ScheduledPrincipal) VALUES
 (@loan,1,'2020-02-01',200),(@loan,2,'2020-03-01',200),(@loan,3,'2020-04-01',200);
CALL sp_create_loan_request(@borrower,'Overdue but affordable','600',3);
SET @request=(SELECT MAX(RequestID) FROM LoanRequest WHERE BorrowerID=@borrower);
CALL sp_prepare_submission(@borrower,@request,0);
CALL test_assert(@ml_submit_burden=200 AND @ml_submit_no_delinquency=0,'Submission derives overdue snapshot');
CALL sp_submit_request(@borrower,@request,@ml_submit_context,'500','100',X'11',X'12',X'14');
CALL test_assess(@request,X'11',X'12',X'14','500','100','200');
CALL test_assert((SELECT Result='Fail' AND AffordabilityPass=1 AND NoDelinquencyPass=0 AND Reason='AFFORDABILITY_PASS; DELINQUENCY_PRESENT' FROM RequestEvaluation WHERE RequestID=@request),'Overdue fails despite affordability');
CALL test_assert((SELECT RequestState='Rejected' FROM LoanRequest WHERE RequestID=@request),'Overdue request rejected');

-- Nonzero retained platform burden participates in the cents boundary.
CALL fixture('platform_burden','500','600');
-- Frozen fixture envelope represents the 200 burden calculated at submission.
CALL test_assess(@request,X'11',X'12',X'13','500','100','200');
CALL test_assert((SELECT RequestState='PendingReview' FROM LoanRequest WHERE RequestID=@request),'Other platform burden included at equality');
CALL fixture('platform_short','499.99','600');
CALL test_assess(@request,X'11',X'12',X'13','499.99','100','200');
CALL test_assert((SELECT RequestState='Rejected' FROM LoanRequest WHERE RequestID=@request),'Other platform burden included below equality');
-- A metadata-only change can stop assessment, but cannot redirect a failed result.
CALL fixture('metadata_guard','299.99','600');
SET @evaluation=(SELECT EvaluationID FROM RequestEvaluation WHERE RequestID=@request);
CALL sp_set_request_transition(1,'AssessFail','Submitted',0,0);
CALL test_reject('CALL test_assess(@request,X''11'',X''12'',X''13'',''299.99'',''100'',''0'')');
CALL sp_set_request_transition(1,'AssessFail','Submitted',1,1);
-- Only a privileged migration can introduce this inconsistent definition.
UPDATE RequestWorkflowTransition SET ToState='PendingReview'
    WHERE ActionCode='AssessFail' AND FromState='Submitted';
CALL test_reject('CALL test_assess(@request,X''11'',X''12'',X''13'',''299.99'',''100'',''0'')');
CALL test_assert((SELECT COUNT(*)=2 FROM AuditEvent WHERE SubjectType='Attempt'
    AND SubjectKey=CONCAT('AssessRequest/',@request) AND Outcome='Denied' AND ReasonCode='INVALID_STATE'),
    'Disabled and illegal transitions are both audited as denied');
CALL test_assert((SELECT r.RequestState='Submitted' AND e.CompletedAt IS NULL
    FROM LoanRequest r JOIN RequestEvaluation e USING(RequestID) WHERE e.EvaluationID=@evaluation),
    'Denied metadata transitions leave the original request and evaluation untouched');
UPDATE RequestWorkflowTransition SET ToState='Rejected' WHERE ActionCode='AssessFail' AND FromState='Submitted';
CALL test_assess(@request,X'11',X'12',X'13','299.99','100','0');
CALL test_assert((SELECT RequestState='Rejected' FROM LoanRequest WHERE RequestID=@request),
    'Restoring valid workflow metadata permits the retry');
CALL test_reject('CALL test_assess(999999,NULL,NULL,NULL,NULL,NULL,NULL)');
SELECT @passed AS passed_checks;
SELECT r.RequestID,r.RequestState,e.EvaluationID,e.Result,e.Reason FROM LoanRequest r
 JOIN RequestEvaluation e USING(RequestID) ORDER BY r.RequestID;
