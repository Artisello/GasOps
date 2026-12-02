"""Offline regression for coalesced operational page refreshes."""
from concurrent.futures import Future
from types import SimpleNamespace
from gasops_app import operational_progress as progress


def test_partial_refresh_is_coalesced_but_completion_is_immediate(monkeypatch):
    now=[0]
    reruns=[]
    fragments=[]
    captions=[]
    completed=[]
    def fragment(**kwargs):
        assert kwargs["run_every"]==4
        def decorate(fn):
            fragments.append(fn)
            return fn
        return decorate
    monkeypatch.setattr(progress,"st",SimpleNamespace(fragment=fragment,
        rerun=lambda:reruns.append(now[0]),caption=captions.append))
    monkeypatch.setattr(progress,"monotonic",lambda:now[0])
    monkeypatch.setattr(progress,"journal",lambda _:{"connections":{"srg":{"at":"new"}}})
    job=Future()
    progress.watch(object(),job,{},on_done=completed.append)
    for t in (4,8,12,16):
        now[0]=t
        fragments[0]()
    assert not reruns
    now[0]=20
    fragments[0]()
    assert reruns==[20]
    # Completion bypasses the partial-refresh interval.
    job=Future()
    progress.watch(object(),job,{},on_done=completed.append)
    job.set_result({"result":True})
    now[0]=24
    fragments[-1]()
    assert reruns==[20,24] and completed==[{"result":True}]
