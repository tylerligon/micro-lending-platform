# Service architecture and quarterly reporting

The [editable draw.io file](diagrams/Release_Architecture.drawio) contains two sheets for the release deployment. The earlier [application design drawing](diagrams/04-application-flow.svg) records the original single-service proposal.

## Service architecture

[Open the service architecture SVG](diagrams/14-service-architecture.svg)

The drawing follows the single-host classroom configuration. Lending, Dashboard, and Reporting bind to loopback and each has its own process and health endpoint. Use the same browser hostname for Lending and Dashboard to share the sign-in cookie. Lending owns sessions, authorization, protected routines, and ODS reads. Dashboard forwards only its allowlisted session and daily-metric calls to Lending. Reporting obtains its ODS data through the private snapshot API using a separate extract token. It uses its own publisher and BI logins in the MySQL reporting schema. [Service deployment](Service_Deployment.md)

Lending starts the assessment recovery loop and funding expiry thread when configured. The daily delinquency worker runs as a separate supervised process. These paths use scoped technical accounts. The Reporting API can continue to serve the last committed publication while Lending is down. A new refresh requires a reachable Lending extract unless it is resuming a verified pending batch. [Lending startup](../app/lending_service.py) · [Delinquency worker](Delinquency.md#daily-worker) · [Reporting loader](../reporting/load_quarterly.py)

## Quarterly reporting flow

[Open the quarterly reporting SVG](diagrams/15-quarterly-reporting-flow.svg)

The operator starts a load through `POST /v1/loads`. Lending reads the projected activation and repayment facts, visible change IDs, and independent quarter totals in one repeatable-read snapshot. The cutoff is a source time label. Snapshot membership determines which committed records it contains. Activation is at loan grain. Repayment is at loan and payment number grain. Keeping the grains separate prevents one-to-many joins from multiplying totals. [Snapshot query](../app/ods_snapshot.py) · [Grain definitions](Executable_Data_Model.md#row-grains-across-stores)

On the first load, Reporting copies the full facts. On later loads, it refreshes keys from visible change IDs absent from `seen_changes`. That set difference catches a lower change ID that commits later. Reporting compares full facts and UTC-quarter measures against the snapshot and saves the verified batch and its cutoff in DuckDB. Publishing locks the MySQL singleton and commits the replacement totals and batch metadata together. `GET /v1/quarters` reads the resulting `PublishedQuarterly` view using the BI login. [Reporting API](../reporting/service.py) · [Warehouse and publisher](../reporting/load_quarterly.py)

A failed warehouse load rolls back the warehouse transaction. A failed publication keeps the prior published rows visible, and the next attempt resumes the verified pending batch before extracting again. If MySQL committed before DuckDB acknowledged the result, the retry verifies that batch and restores the acknowledgement. Replaying an unchanged journal with the same selected quarters preserves the batch and cutoff. [Service test](../tests/services/live.py) · [Quarterly recovery evidence](evidence/quarterly-pipeline.md#ac-37-and-ac-39)
