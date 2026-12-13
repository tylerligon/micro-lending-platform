# Release data relationships

Open [Release_Relationships.drawio](diagrams/Release_Relationships.drawio) in draw.io to edit or present these four sheets. Open the SVGs for a quick walkthrough.

| Sheet | Scope | Detailed reference |
| --- | --- | --- |
| [Financing relationships](diagrams/20-ods-financing-relationships.svg) | Selected foreign keys from borrower through request, funding, schedule, repayment, and allocation | [ODS accounts and funding](Executable_Data_Model.md#ods--accounts-and-funding), [ODS loans and oversight](Executable_Data_Model.md#ods--loans-and-oversight) |
| [Access and audit relationships](diagrams/21-ods-controls-relationships.svg) | Role membership, permissions, delegated assets, and audit changes | [ODS configuration and technical tables](Executable_Data_Model.md#ods--configuration-and-technical-tables), [Audit Trail](Audit_Trail.md) |
| [Typed history mirrors](diagrams/22-ods-history-relationships.svg) | The eight typed history mirrors and their capture paths | [Typed history schema](Executable_Data_Model.md#ods--typed-history), [Temporal verification](evidence/temporal-history.md) |
| [Evaluator build registry](diagrams/23-evaluator-build-registry.svg) | Build runs, their steps, store verification records, and recorded object definitions in `build_admin` | [Registry DDL](../build/release_registry.sql), [Object-version DDL](../build/object_version_registry.sql) |

Read each end label as the number of rows at that end for one row at the opposite end. For example, `LoanRequest 1 — 0..1 Loan` means a loan must reference one request and a request can have at most one loan. The ODS overview generator derives these labels from foreign-key nullability and uniqueness in the [installed catalogue](diagrams/executable-model.json). The workflow applies additional rules. For example, the credit transaction establishes the complete installment schedule, while the foreign key defines the association from each installment to its loan.

History links are logical capture relationships. The history row carries copied business-key columns and an independent `HistoryID`. Typed rows can outlive their corresponding live records. The validity interval is half-open, and the unique open-marker keys limit each business key to one open history row.

For the build registry, each child row belongs to one `BuildRun`. `BuildObjectVersion` records an observed object definition or transition and carries its own store name. Its declared foreign key references `BuildRun`. The application stores and their cross-store reporting lineage appear in the [quarterly reporting flow](diagrams/15-quarterly-reporting-flow.svg).

To rebuild the overview layouts from the installed catalogue and checked-in layout definitions, run `python3 docs/diagrams/tools/build_release_relationships.py` from the repository root. To export a manually edited draw.io file, run `python3 docs/diagrams/tools/export_svg.py docs/diagrams/Release_Relationships.drawio`.
