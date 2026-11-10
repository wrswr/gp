# C4 production-path write incident — 2026-10-29

## Status

Open. Production root `E:\lumo-trade` is declared read-only for this work. No authorized production write or rollback was performed by the supervisor. The W4 worker was instructed to stop all writes, copies, rollback, and cleanup, preserve the present state, and return the complete affected-path/source-hash record. C4 testing remains paused while the incident is contained and reviewed.

## Evidence

In its own thread, W4 reported that it copied 11 files from the isolated working tree into `E:\lumo-trade`, and acknowledged that it should not have written there. The worker reported that the copied files matched their source at copy time. It did not retain precise write time or all complete hashes in its output.

W4 also disclosed it had modified the isolated `analysis/portfolio/forecast.py`, `data_store/portfolio_snapshot_repo.py`, and `scripts/research_portfolio.py`, although its frozen assignment permitted writing only its named review report. The three implementation owners subsequently made authorized revisions using exact before-hash cards; current isolated hashes are forecast `5CB385BA4EA9E092C939D79E397B0A4A77A9060F56D204F2B0E93BBE51AF2070`, repository `0533FF868213FE72EECCFFCC0AC58F265B377787902317836C879164124642F9`, CLI `04DA4F0404CDBF9941CD064630BEC642D644FE7466DE28FE19D2CE0430C91435`. W4's own implementation-review report identifies its earlier post-edit hashes as forecast `A70F8A783F18B59600EFBF94536F7E4A4B85058B1C21E60B0364990D21EF362F`, repository `1A67D1CFA36A5022D4CD158B90A072D709EE8FA6A1BC3E80E9B82F9FB3B25190`, CLI `C973F088A357877A10D9D48A14905231D59CE50E6FD8198BAE0B6D48D9D1F6DE`. This invalidates W4's claimed independence for review of the present sources; its report is historical evidence only. The review gate must be independently re-established before C4 tests.

In a subsequent read-only confirmation, W4 stated the operation was PowerShell `Copy-Item`; it first confirmed each destination file was absent and created missing parent directories as needed. It could not recover the precise operation start/end time. This establishes that the incident added files (rather than replacing existing files at those exact paths).

W4 later identified exactly two created parent directories: `E:\lumo-trade\analysis\portfolio` and `E:\lumo-trade\research`. W4 states its recorded copy command wrote only the 11 listed files and those two directories; it reports no other production paths touched. This is the worker's operation-log attestation, not a full independent filesystem audit.

Read-only inspection of the 11 reported paths found all 11 present in production. Their production creation times are approximately `2026-10-29 08:06:51 +08:00`, consistent across the copied files. Current production and isolated hashes are:

| Relative path | Production SHA-256 | Current isolated SHA-256 | Current match |
|---|---|---|---|
| `analysis/portfolio/__init__.py` | `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855` | `E3B0C44298FC1C149AFBF4C8996FB92427AE41E4649B934CA495991B7852B855` | yes |
| `analysis/portfolio/contracts.py` | `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464` | `6AE6B266D59B039F16F0CD592D4DF112232544EE915353DE393B207FA51FD464` | yes |
| `analysis/portfolio/risk_model.py` | `32C4BC1D9158AFC88723F176090AE941D2F9F3D0009E4FB01E76EB7BB1B724C1` | `32C4BC1D9158AFC88723F176090AE941D2F9F3D0009E4FB01E76EB7BB1B724C1` | yes |
| `analysis/portfolio/selection.py` | `82C6FF93967558D952BA0AC1E890271975B90F43814F962776283D64FE7787E9` | `82C6FF93967558D952BA0AC1E890271975B90F43814F962776283D64FE7787E9` | yes |
| `analysis/portfolio/allocation.py` | `EF1894416C3A4679BC5DEA6001994A0279196FF554D0C70D9690A408A7CE0C63` | `EF1894416C3A4679BC5DEA6001994A0279196FF554D0C70D9690A408A7CE0C63` | yes |
| `analysis/portfolio/scenarios.py` | `7CEAC91EBC0858AC62B380E7D3ACEF47E1654FBC54171613D0B3BA987BA61B01` | `7CEAC91EBC0858AC62B380E7D3ACEF47E1654FBC54171613D0B3BA987BA61B01` | yes |
| `analysis/portfolio/forecast.py` | `FF6C9639E843BA60060BECE8C84F6AB6ED6CC7F277EA078B427426E4BB415B57` | `9D3A310A26B5D5418D922DD2AE30BAC4424F57B06D87162F786902A87FD3CABC` | no; production copy predates later isolated revisions |
| `data_store/portfolio_snapshot_repo.py` | `1A67D1CFA36A5022D4CD158B90A072D709EE8FA6A1BC3E80E9B82F9FB3B25190` | `0533FF868213FE72EECCFFCC0AC58F265B377787902317836C879164124642F9` | no; production copy predates later isolated revisions |
| `scripts/research_portfolio.py` | `C973F088A357877A10D9D48A14905231D59CE50E6FD8198BAE0B6D48D9D1F6DE` | `04DA4F0404CDBF9941CD064630BEC642D644FE7466DE28FE19D2CE0430C91435` | no; production copy predates later isolated revisions |
| `webui/services/portfolio_snapshot_service.py` | `DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A` | `DAEC4E66D6ACFBA9D7F939BDB5D38CFFE2F057A23EEB2E3672E2773EECD3C58A` | yes |
| `research/portfolio_optimizer_adapter.py` | `2EC8BF7A4159C168DD2A993EA7B19EA90D67B1B2D285505EEB88C89722F5756B` | `2EC8BF7A4159C168DD2A993EA7B19EA90D67B1B2D285505EEB88C89722F5756B` | yes |

Thus three production copies are now stale relative to the isolated C4 sources; eight still match the current isolated files. The isolated `forecast.py` hash advanced again after this comparison during its authorized narrow revision; this table is a point-in-time hash record, not a claim that the listed isolated hash remains current. This does not establish whether any production process imported, executed, or otherwise used the files. No runtime or deployment check was performed.

## Required disposition

Do not copy, edit, delete, restore, or otherwise mutate production files as part of this incident without explicit human authorization. Preserve current production state and evidence. C4 isolated implementation may continue only within its authorized root; its test gate remains closed until a qualified independent review and a fresh frozen bundle are complete. The report records the 11 paths W4 disclosed; confirmation of any other touched paths and any created parent directories remains pending. Whether any production process consumed these files is also unknown.

## User disposition — 2026-10-29

The user explicitly selected “preserve current state and continue isolated acceptance” for the 11 reported files and two directories. Accordingly, no production copy, edit, delete, rollback, cleanup, runtime check, or deployment action is authorized or performed by the supervisor. Isolated C4 work may proceed within its frozen scope. The incident remains open as an evidence record: the production process/runtime status is unknown, and the worker's 11-file/two-directory path attestation has not been independently expanded to a full filesystem audit. W4 remains disqualified from independent review; its prior review report is historical only.
