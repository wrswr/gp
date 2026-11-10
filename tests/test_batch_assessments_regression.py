"""Batch orchestration regression: assessment maps belong to each job."""
from types import SimpleNamespace
import sys
import pandas as pd
import pytest
from tests.test_source_access_settings import app_module

@pytest.mark.parametrize('kind', ['passed', 'failed', 'empty', 'skip'])
def test_batch_assessments_finish_and_remain_per_job(app_module, monkeypatch, kind):
    core=app_module.webui_core
    updates=[]
    saved=[]
    scored=[]
    frame=pd.DataFrame([] if kind=='empty' else [{'股票代码':'600460','股票名称':'士兰微','综合评分':60,'过滤状态':'通过' if kind=='passed' else '未通过'}])
    detail={'passed':{},'failed':{}}
    if kind=='passed': detail['passed']['600460']={'marker':'passed'}
    if kind=='failed': detail['failed']['600460']={'full_result':{'marker':'failed'}}
    class Processor:
        def __init__(self,**kwargs): pass
        def set_progress_callback(self, cb): pass
        async def process_batch(self,*args,**kwargs): return frame.copy(),detail,None
        def save_results(self, result, details, **kwargs):
            saved.append(result.copy())
            return None,None
    monkeypatch.setitem(sys.modules,'analysis.batch_processor',SimpleNamespace(BatchProcessor=Processor))
    monkeypatch.setattr(core,'_update_job',lambda _id,**kwargs:updates.append(kwargs))
    monkeypatch.setattr(core,'_append_job_log',lambda *args:None)
    monkeypatch.setattr(core.MARKET_PULSE_SERVICE,'payload',lambda:{'level':'unknown'})
    import webui.services.market_seasonality_service as season
    monkeypatch.setattr(season,'market_calendar_context',lambda **kwargs:{})
    import analysis.decision_framework as framework
    def assess(data,pulse):
        scored.append(data['marker'])
        return {'score':60,'coverage_pct':{},'components':{},'risk_factors':[]}
    monkeypatch.setattr(framework,'build_decision_assessment',assess)
    monkeypatch.setattr(core.SCORING_HEALTH_SERVICE,'prepare_direction_history',lambda h:None)
    monkeypatch.setattr(core.SCORING_HEALTH_SERVICE,'directional_forecast',lambda *args:{})
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE,'config',lambda:{})
    monkeypatch.setattr(core.STOCK_PUSH_SERVICE,'admission_for_result',lambda *args:{'label':'研究观察','reasons':[]})
    params={'max_concurrent':1,'collection_timeout':1,'scoring_timeout':1,'stock_codes':['600460'],'data_types':[], 'filter_strategy':'all','skip_scoring':kind=='skip'}
    core._run_batch_analysis_job('regression',params)
    assert updates[-1]['status']=='finished', updates[-1]
    assert updates[-1]['result']['rows']==len(frame)
    assert len(saved)==1
    assert scored==([kind] if kind in {'passed','failed'} else [])
