CREATE INDEX ix_scale_funding_deadline ON LoanRequest (RequestState, PolicyCode, FundingDeadlineAt, RequestID);
