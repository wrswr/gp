"""Route contract tests using an isolated user directory and a stub read service."""
import importlib


def test_chart_rank_route(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_USER_DIR", str(tmp_path))
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "isolated.sqlite"))
    from robyn.testing import TestClient
    app=importlib.import_module("webui.robyn_app")
    from webui.services import chart_rank_evidence as svc
    calls=[]
    def read(*args):
        calls.append(args)
        return {"status":"unavailable", "reason":"fixture"}
    monkeypatch.setattr(svc,"read_chart_m1_rank",read)
    with TestClient(app.app) as client:
        ok=client.get("/api/stock/chart-rank-evidence",query_params={
            "code":"600171", "day":"2020-12-14", "cutoff":"2020-12-14T18:00:00+08:00",
            "batch_id":"b", "sha256":"a"*64})
        bad=client.get("/api/stock/chart-rank-evidence",query_params={"code":"300001"})
    assert ok.status_code==200 and ok.json()["reason"]=="fixture"
    assert bad.status_code==400
    assert calls==[("600171","2020-12-14","2020-12-14T18:00:00+08:00","b","a"*64)]
