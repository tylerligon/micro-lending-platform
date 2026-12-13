# Project visuals

The current release diagrams and seeded browser screenshots are based on the implementation at `e626ef5`. The editable originals, SVG exports, and explanations are maintained under [docs](../docs). This folder brings the visual files together for review.

## Current release

| Project area | Visuals | Editable source and explanation |
| --- | --- | --- |
| Deployment and quarterly reporting | [14 Service architecture](14-service-architecture.svg), [15 Quarterly reporting flow](15-quarterly-reporting-flow.svg) | [Draw.io](Release_Architecture.drawio), [Architecture and reporting guide](../docs/Release_Architecture_Visuals.md) |
| Request, loan, and delinquency lifecycle | [16 Financing lifecycle](16-financing-lifecycle.svg), [17 Workflow policy](17-workflow-policy.svg) | [Draw.io](Financing_Lifecycle.drawio), [Financing and workflow guide](../docs/Financing_Lifecycle_Visuals.md) |
| Identity and audit | [18 Delegated identity sequence](18-delegated-identity-audit.svg), [19 Audit outcomes and history reads](19-audit-history-failure.svg) | [Draw.io](Release_Audit_Flow.drawio), [Identity and audit guide](../docs/Release_Audit_Visuals.md) |
| ODS relationships and evaluator schema | [20 Financing ERD](20-ods-financing-relationships.svg), [21 Access and audit ERD](21-ods-controls-relationships.svg), [22 Typed history mirrors](22-ods-history-relationships.svg), [23 Build registry ERD](23-evaluator-build-registry.svg) | [Draw.io](Release_Relationships.drawio), [Relationship guide](../docs/Release_Relationships_Visuals.md) |
| Implemented application screens | [Current browser screenshots](screenshots/current) | [Screen inventory and fixture evidence](../docs/evidence/current-screenshots.md) |

## Original designs and physical model details

| Project area | Visuals | Editable source and explanation |
| --- | --- | --- |
| Conceptual ERD and original lending schema | [01 Conceptual ERD](01-conceptual.svg), [02 Accounts and funding](02-accounts-funding.svg), [03 Repayments and oversight](03-repayments-oversight.svg) | [Draw.io](Micro_Lending_ERD.drawio), [ERD guide](../docs/ERD.md) |
| Initial application design | [04 Original single-process proposal](04-application-flow.svg), [05 Initial wireframes](05-wireframes.svg) | [Draw.io](Application_Design.drawio), [Technical design](../docs/Technical_Design_Document.md#21-architecture-decision-and-editable-views) |
| Original entitlements extension | [06 Entitlement tables](06-entitlements.svg) | [Draw.io](Entitlements.drawio), [Entitlements guide](../docs/Entitlements.md) |
| Request workflow | [07 Original workflow policy](07-request-workflow.svg) | [Draw.io](Request_Workflow.drawio), [Workflow guide](../docs/Table_Driven_Workflows.md) |
| Installed MySQL operational data store (ODS) | [08 Accounts and funding](08-ods-accounts.svg), [09 Loans and oversight](09-ods-loans.svg), [10 Configuration and technical tables](10-ods-support.svg), [11 Typed history](11-ods-history.svg) | [Draw.io](Micro_Lending_ERD.drawio), [Executable data model](../docs/Executable_Data_Model.md) |
| Quarterly analytics and publication | [12 DuckDB warehouse](12-duckdb-warehouse.svg), [13 MySQL publication](13-mysql-publication.svg), [Reporting flow excerpt](quarterly-reporting-flow.txt) | [Draw.io](Micro_Lending_ERD.drawio), [Store-to-store row grains](../docs/Executable_Data_Model.md#row-grains-across-stores) |
| Earlier daily dashboard | [Refreshed results](screenshots/dashboard-refreshed.png), [Second page](screenshots/dashboard-page-two.png) | [December 1 browser evidence](../docs/evidence/dashboard-screen.md) |
| Repayment requirements traceability | [Repayment trace excerpt](repayment-requirement-trace.txt) | [Borrower repayment guide](../docs/Borrower_Repayment.md), [Testing index](../docs/Testing_Index.md) |

## Verification

The SVG copies match their originals. The current sheets regenerate byte-for-byte from draw.io and were inspected in Chromium. The [ERD guide](../docs/ERD.md#verify-the-executable-model) documents the installed model check. The [browser evidence](../docs/evidence/current-screenshots.md) records the exact revision and fixture used for the current screenshots. The two text excerpts come from the interview guide in the demo checkout at `3e2fba8`.
