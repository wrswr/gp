# C6 current-source container refresh — run-52 (2026-11-07)

- Fixed mobile layout constraints on the C6 research page: the main/header/cards and their flex/grid children now have explicit mobile width bounds; status and supporting text can wrap long tokens. The historical result table remains intentionally horizontally scrollable inside its own wrapper.
- Changed source: `webui/templates/c6_research.html`, SHA-256 `D2FC19F545CC5A5F6CD1C132D398EFA8B3562ABB31EBA9EC0E4A5D7DD37A8594`.
- Focused regression command: `E:\lumo-trade\.venv-intraday\Scripts\python.exe -m pytest -q tests/test_c6_f3_evidence_summary.py tests/test_c6_f5_research_summary.py`; **14 passed**, 0 failures, in 6.04s. Log SHA-256 `67B71EF0AE95AF0B05D43A3B81447BF5A38F7872CD9EC492BCE5CB19F19FA5E0`.
- Rebuilt and force-recreated only `lumo-trade` from the current Compose build context. Container ID `215c19f44e8bb900cf021712c854819083fc1e80ce61ec394d9c0e79255f1012`; image ID `sha256:33f40ab742d2393769c0c70a4b9a2fa4c1326852a784f0ad821a8a2316a7c001`; status `healthy`. Runtime data bind remains `E:\lumo-trade\runtime:/data/user`; loopback port remains `127.0.0.1:7070`.
- Live checks: `/research/c6` and `/api/c6/f3-evidence-summary` returned HTTP 200. API still correctly reports F3 `not_accepted`, F4 `not_confirmed`, summary SHA-256 `42bd4a2b2afa5e7ad5f6e2e9ad0f280c91deb29733609b0eefb1961e5c5ed09e`.
- Mobile post-fix visual verification remains **unconfirmed**: the local browser helper could not verify the current browser URL, and the headless screenshot attempt did not produce an artifact. CSS bounds and the focused test are verified; no visual pass is claimed. Desktop rendering evidence from run-51 remains valid for that source revision only.
- Unrelated `lumo-trade-natapp` was left running; the already-exited `lumo-trade-intraday-monitor` was left untouched.

This refresh deploys the latest development source and improves mobile overflow handling. It does not admit the exploratory R05 dataset as a trusted source, change F3/F4 acceptance, or claim forecast effectiveness.

- Post-build content check: docker exec lumo-trade sha256sum /app/webui/templates/c6_research.html exactly matched the development file SHA-256 D2FC19F545CC5A5F6CD1C132D398EFA8B3562ABB31EBA9EC0E4A5D7DD37A8594.
