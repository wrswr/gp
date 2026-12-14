from copy import deepcopy
import pytest

from analysis.formal_factor_mapping import apply_released_factor, validate_score_mapping
from research.knowledge_graph.trial_protocol import validate_preregistration
from tests.test_knowledge_graph_t6_trial_protocol import _preregistration, FROZEN_AT, FIT_CUTOFF


def _inputs():
    rule = {"rule_id":"bounded_logit_delta_v1", "version":"synthetic-v1",
            "baseline_score_contract":"synthetic-score-v1", "slope":2.0,
            "center":0.0, "max_abs_delta":3.0}
    release = {"status":"ready", "revision":4, "model_snapshot_id":"model-a",
               "model_payload_sha256":"a" * 64, "score_mapping":rule}
    assessment = {"score":60.0, "score_status":"full", "score_contract_version":"synthetic-score-v1"}
    archive = {"code":"600000", "status":"saved", "output_status":"up", "snapshot_id":"b" * 64,
               "payload_sha256":"c" * 64, "factor_model_score":{
                   "status":"candidate_score_only", "model_snapshot_id":"model-a",
                   "model_ledger_payload_sha256":"a" * 64, "raw_score":10.0,
                   "direction_rule":{"threshold":0.0}}}
    return assessment,archive,release


def test_approved_mapping_applies_exact_model_delta_and_keeps_baseline_immutable():
    baseline, archive, release = _inputs()
    result=apply_released_factor(baseline,archive,release,code="600000")
    assert result['score']==63.0 and baseline['score']==60.0
    context=result['formal_factor_release']
    assert context['formal_scoring_applied'] is True
    assert context['applied_delta']==3.0 and context['revision']==4
    assert context['forecast_snapshot_id']==archive['snapshot_id']
    assert result['score_contract_version'] != baseline['score_contract_version']
    assert result['comparable_cohort_id']


def test_downward_mapping_and_rollback_restore_fresh_baseline():
    baseline, archive, release = _inputs()
    archive['factor_model_score']['raw_score']=-10
    archive['output_status']='down'
    result=apply_released_factor(baseline,archive,release,code="600000")
    assert result['score']==57
    rolled=apply_released_factor(baseline,archive,{'status':'baseline','revision':5},code='600000')
    assert rolled['score']==60 and rolled['formal_factor_release']['formal_scoring_applied'] is False


@pytest.mark.parametrize('change', ['hash','model','contract','archive','nonfinite','partial'])
def test_mapping_refuses_unverified_inputs_without_changing_score(change):
    baseline, archive, release = _inputs()
    if change=='hash': archive['factor_model_score']['model_ledger_payload_sha256']='d'*64
    if change=='model': archive['factor_model_score']['model_snapshot_id']='other-model'
    if change=='contract': baseline['score_contract_version']='other-contract'
    if change=='archive': archive['status']='failed'
    if change=='nonfinite': archive['factor_model_score']['raw_score']=float('nan')
    if change=='partial': baseline['score_status']='partial'
    result=apply_released_factor(baseline,archive,release,code="600000")
    assert result['score']==baseline['score']
    assert result['formal_factor_release']['status']=='blocked'
    assert result['formal_factor_release']['formal_scoring_applied'] is False


def test_mapping_has_no_default_coefficients_and_must_match_frozen_direction_center():
    _,_,release=_inputs()
    with pytest.raises(ValueError): validate_score_mapping(None)
    registration=_preregistration()
    registration['formal_score_mapping']=release['score_mapping']
    validated=validate_preregistration({'preregistration':registration},frozen_at=FROZEN_AT,fit_data_cutoff=FIT_CUTOFF)
    assert validated['formal_score_mapping']==release['score_mapping']
    registration['formal_score_mapping']['center']=1
    with pytest.raises(ValueError,match='center_mismatch'):
        validate_preregistration({'preregistration':registration},frozen_at=FROZEN_AT,fit_data_cutoff=FIT_CUTOFF)
