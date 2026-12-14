"""Arithmetic and timing invariants only; no rows are added to a research ledger."""
import numpy as np
import pandas as pd
import pytest

from scripts.research_portfolio_audit import simulate, tails, tail_mean


def test_ties_and_missing_label_do_not_reselect():
    frame = pd.DataFrame({'date':['d']*10,'y':[np.nan,*range(9)]})
    score = pd.Series([10,10,*range(8)])
    _,top,_,_ = tails(frame,score)
    assert top.index.tolist()==[0,1]
    assert tail_mean(top).isna().all()


def test_blocked_entry_and_delayed_exit():
    top = pd.DataFrame(dict(i=[0,0],code=['a','b'],blocked=[True,False],trend=[False,False]))
    prices = np.array([[100.,100.]]*7)
    prices[5:,1] = [90,95]
    result = simulate(top,{'a':prices,'b':prices},0,6)
    assert result[0]==pytest.approx(.1*(-.05-.002))
    assert result[4:]==(1,1,1,0,0)
    assert simulate(top,{'a':prices,'b':prices},0,6,True)[0]==pytest.approx(result[0]/2)
