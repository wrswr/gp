import numpy as np
import pandas as pd
from analysis.advanced_analysis import ChipAnalyzer
from analysis.financial_periods import calculate_ytd_ttm
from analysis.panel.engine import compute_consensus
from analysis.panel.rules import _nudge_metric

def test_no_ownership_or_profit_fabrication():
    df=pd.DataFrame({'close':np.linspace(10,11,80),'high':np.linspace(10,11,80)+1,'low':np.linspace(10,11,80)-1,'volume':[100]*80})
    r=ChipAnalyzer().analyze('600699',df)
    assert r['score'] is None
    assert r['details']['main_force_control'] is None
    assert r['details']['profit_ratio'] is None
    assert r['details']['price_volume_stability'] is None
    assert not r['details']['lock_pattern']['detected']
    assert abs(sum(r['details']['chip_distribution']['distribution'])-100)<1e-8

def test_duplicate_persona_does_not_change_consensus():
    a={'id':'a','rule_key':'value','school':'A','score':90,'signal':'bull','reasons':['roe']}
    b={'id':'b','rule_key':'tech','school':'D','score':20,'signal':'bear','reasons':['trend']}
    duplicate=dict(a,id='another')
    assert compute_consensus([a,b],'balanced')['score']==compute_consensus([a,b,duplicate],'balanced')['score']

def test_bollinger_position_not_volatility():
    assert _nudge_metric('volatility',{'boll_position':0.01})==(0.0,None)

def test_ytd_ttm_and_missing_periods():
    rows=[{'REPORTDATE':d,'TOTAL_OPERATE_INCOME':v*1e8,'PARENT_NETPROFIT':v*1e8} for d,v in [('2026-09-30',90),('2025-12-31',100),('2025-09-30',70),('2024-12-31',80),('2024-09-30',50)]]
    r=calculate_ytd_ttm(rows)
    assert r['revenue_ttm']==120
    assert r['revenue_yoy_calc']==20
    assert calculate_ytd_ttm(rows[:1])['revenue_ttm'] is None
