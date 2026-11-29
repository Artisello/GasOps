from copy import deepcopy
import pytest
from scripts import evaluate_assistant as e
from gasops_app import provider_resilience as resilience

@pytest.mark.parametrize("name,candidate",e.MATRIX_PROVIDERS)
def test_same_five_tasks_for_each_provider(name,candidate,monkeypatch):
    monkeypatch.setattr(resilience,"_state",resilience.OrderedDict())
    tasks=list(e.matrix_tasks())
    assert len(tasks)==5
    for task in tasks:
        checks,usage=e.provider_matrix_case(e.MATRIX_PRIMARY,candidate,task)
        assert all(checks.values()),(name,task[0],checks)
        assert usage["calls"]<=2 and "total_tokens" not in usage
        assert "provider_elapsed_ms" not in usage

def test_matrix_summary_never_ranks_scripted_models(monkeypatch):
    monkeypatch.setattr(e,"cases",lambda config=None:e.matrix_cases(e.MATRIX_PRIMARY,e.MATRIX_PROVIDERS))
    report=e.evaluate()
    assert report["mode"]=="offline_fixture"
    assert report["total"]==report["passed"]==15
    assert report["provider_quality_ranking"] is False
    assert set(report["provider_matrix"])=={"groq","gemini","openrouter"}
    for row in report["provider_matrix"].values():
        assert row["passed"]==row["total"]==5
        assert row["reported_total_tokens"] is None and row["provider_elapsed_ms"] is None
        assert not row["tokens_complete"]

def test_live_matrix_requires_free_only_and_blocks_paid(monkeypatch):
    monkeypatch.delenv("GASOPS_LLM_FREE_ONLY",raising=False)
    with pytest.raises(ValueError,match="FREE_ONLY"):e.live_matrix_configuration()
    monkeypatch.setenv("GASOPS_LLM_FREE_ONLY","true")
    monkeypatch.setenv("GASOPS_ALLOW_PAID_LLM","true")
    with pytest.raises(ValueError,match="paid"):e.live_matrix_configuration()

def test_live_matrix_only_eligible_configurations(monkeypatch):
    monkeypatch.setenv("GASOPS_LLM_FREE_ONLY","true")
    monkeypatch.setenv("GASOPS_ALLOW_PAID_LLM","false")
    monkeypatch.setattr(e,"configuration",lambda:e.MATRIX_PRIMARY)
    monkeypatch.setattr(e,"free_only_configuration",lambda _: (e.MATRIX_PROVIDERS[-1][1],))
    primary,configs=e.live_matrix_configuration()
    assert primary==e.MATRIX_PRIMARY
    assert [name for name,_ in configs]==["groq","openrouter"]
    assert len(list(e.matrix_cases(primary,configs,live=True)))==4

def test_live_failure_does_not_contact_other_provider(monkeypatch):
    monkeypatch.setattr(resilience,"_state",resilience.OrderedDict())
    primary=e.MATRIX_PRIMARY
    alternate=e.MATRIX_PROVIDERS[-1][1]
    calls=[]
    class Denied(e.Response):
        status_code=403
    monkeypatch.setattr("gasops_app.llm.requests.post",lambda url,**kw:calls.append(url) or Denied({}))
    checks,usage=e.provider_matrix_case(primary,alternate,next(e.matrix_tasks(live=True)),live=True)
    assert not checks["expected_mode"]
    assert calls==[alternate.endpoint]
    assert usage["calls"]==1
