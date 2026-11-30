from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from types import SimpleNamespace

import pytest

from gasops_app import terna_manager as manager, terna_power as power
from gasops_app.public_data import SourceUnavailable, cached_only


class Clock:
    def __init__(self):
        self.now=100.0
    def __call__(self):
        return self.now
    def pause(self,seconds):
        self.now+=seconds


@pytest.fixture
def shared(monkeypatch):
    clock=Clock()
    instance=manager.TernaManager(clock=clock,pause=clock.pause,limit=10)
    monkeypatch.setattr(manager,"MANAGER",instance)
    monkeypatch.setattr(manager,"enabled",lambda:True)
    return instance,clock


def test_spacing_concurrency_and_rolling_budget(shared):
    instance,clock=shared
    starts=[]
    def call():
        with instance.request():
            starts.append(clock())
    with ThreadPoolExecutor(max_workers=5) as pool:
        list(pool.map(lambda _:call(),range(10)))
    assert len(starts)==10
    assert all(b-a>=manager.MIN_SPACING-1e-8 for a,b in zip(starts,starts[1:]))
    with pytest.raises(SourceUnavailable):
        call()
    assert instance.status()["remaining"]==0
    clock.now+=86400
    call()
    assert instance.status()["used"]==1


def test_failure_counts_and_global_cooldown(shared):
    instance,clock=shared
    with pytest.raises(RuntimeError):
        with instance.request():
            raise RuntimeError("transport failure")
    with instance.request():
        instance.observe(429,retry_after="120")
    assert instance.status()["used"]==2
    assert instance.status()["cooldown_seconds"]==120
    with pytest.raises(SourceUnavailable):
        with instance.request():
            pytest.fail("quota cooldown bypassed")
    clock.now+=120
    with instance.request():
        pass
    assert instance.status()["used"]==3


def test_shared_oauth_coalesces_threads_and_refreshes_on_expiry(shared,monkeypatch):
    instance,clock=shared
    calls=[]
    @contextmanager
    def request(method,url,**kwargs):
        calls.append(url)
        body=json.dumps({"access_token":f"fixture-token-{len(calls)}","expires_in":300}).encode()
        yield SimpleNamespace(status_code=200,headers={},iter_content=lambda size:[body])
    monkeypatch.setattr(power.requests,"request",request)
    with ThreadPoolExecutor(max_workers=5) as pool:
        tokens=list(pool.map(lambda _:power.get_token("id","secret"),range(5)))
    assert len(set(tokens))==1 and calls==[power.TOKEN]
    assert instance.status()["used"]==1
    clock.now+=286
    assert power.get_token("id","secret")!=tokens[0]
    assert len(calls)==2
    assert power.get_token("other","secret")!=tokens[0]
    assert len(calls)==3
    with power.fresh_oauth():
        power.get_token("other","secret")
    assert len(calls)==4
    with cached_only():
        with pytest.raises(SourceUnavailable):
            power.get_token("other","secret")
    assert len(calls)==4


def test_http_401_invalidates_matching_token_and_429_blocks_other_service(shared,monkeypatch):
    instance,clock=shared
    calls=[]
    @contextmanager
    def request(method,url,**kwargs):
        calls.append(url)
        if url==power.TOKEN:
            body=json.dumps({"access_token":f"fixture-token-{len(calls)}","expires_in":300}).encode()
            yield SimpleNamespace(status_code=200,headers={},iter_content=lambda size:[body])
        elif url==power.GEN:
            yield SimpleNamespace(status_code=401,headers={})
        else:
            yield SimpleNamespace(status_code=429,headers={"Retry-After":"120"})
    monkeypatch.setattr(power.requests,"request",request)
    token=power.get_token("id","secret")
    with pytest.raises(power.TernaHTTPError):
        power._json_request("GET",power.GEN,headers={"Authorization":"Bearer "+token})
    assert power.get_token("id","secret")!=token
    with pytest.raises(power.TernaHTTPError):
        power._json_request("GET",power.LOAD)
    with pytest.raises(SourceUnavailable):
        power._json_request("GET",power.GEN)
    assert calls==[power.TOKEN,power.GEN,power.TOKEN,power.LOAD]
    assert instance.status()["used"]==4


def test_oauth_denial_is_not_repeated_or_misattributed(shared,monkeypatch):
    instance,clock=shared
    calls=[]
    @contextmanager
    def request(method,url,**kwargs):
        calls.append(url)
        yield SimpleNamespace(status_code=403,headers={})
    monkeypatch.setattr(power.requests,"request",request)
    with pytest.raises(power.TernaHTTPError):
        power.get_token("id","secret")
    with pytest.raises(SourceUnavailable) as error:
        power.get_token("id","secret")
    assert error.value.diagnostic_code=="deferred" and error.value.http_status is None
    assert calls==[power.TOKEN]


def test_manager_enabled_for_private_without_login(monkeypatch):
    monkeypatch.delenv("GASOPS_TERNA_MANAGER_ENABLED",raising=False)
    monkeypatch.setenv("GASOPS_PROFILE","private_demo")
    assert manager.enabled()
    monkeypatch.setenv("GASOPS_PROFILE","public_demo")
    assert not manager.enabled()
    monkeypatch.setenv("GASOPS_TERNA_MANAGER_ENABLED","1")
    assert manager.enabled()
