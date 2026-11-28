from datetime import datetime,timezone,timedelta
import json

import pytest
import requests

from gasops_app import public_data as p
from gasops_app.operational_sources import load_agsi,load_alsi,parse_agsi
from gasops_app.source_health import acquisition_diagnostic,session_health
from gasops_app.store import Store

NOW=datetime(2026,11,28,12,tzinfo=timezone.utc)
DAY=NOW.date()-timedelta(days=1)
ROW={"code":"IT","gasDayStart":DAY.isoformat(),"status":"C","gasInStorage":30,
     "workingGasVolume":60,"full":50,"inventory":{"gwh":15,"lng":5},"sendOut":7}
VALID={"last_page":1,"total":1,"data":[ROW]}


class Response:
    def __init__(self,body,status=200):
        self.body=body
        self.status_code=status
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def raise_for_status(self):
        if self.status_code>=400:
            raise requests.HTTPError("SECRET raw exception",response=self)
    def iter_content(self,**kwargs):yield self.body


@pytest.mark.parametrize("body,code",[
    ({"data":[ROW]},"pagination_metadata_missing"),
    ({"last_page":"unexpected","data":[ROW]},"pagination_invalid"),
    ({"last_page":2,"data":[ROW]},"pagination_incomplete"),
    ({**VALID,"total":2},"record_count_mismatch"),
    ({**VALID,"data":[{**ROW,"code":"DE"}]},"scope_mismatch"),
    ({**VALID,"data":[{**ROW,"gasDayStart":"bad"}]},"invalid_date"),
    ({**VALID,"data":[{**ROW,"gasDayStart":"2026-11-25"}]},"period_mismatch"),
    ({**VALID,"data":[{**ROW,"status":"UNKNOWN"}]},"invalid_status"),
    ({**VALID,"data":[{**ROW,"gasInStorage":"bad"}]},"invalid_number"),
    ({**VALID,"data":[{"code":"IT"}]},"schema_missing_field"),
    ({"error":"unauthorized SECRET"},"access_denied"),
    ({"error":"unexpected SECRET"},"provider_error"),
])
def test_parser_failure_has_specific_allowlisted_code(body,code):
    with pytest.raises(p.SourceSchemaError) as err:
        parse_agsi(json.dumps(body),NOW,scope="IT",first=DAY,last=DAY)
    assert p.acquisition_error_code(err.value)==code
    assert "SECRET" not in str(err.value)


@pytest.mark.parametrize("loader",[load_agsi,load_alsi])
@pytest.mark.parametrize("status,body,code",[
    (403,b"SECRET","access_denied"),
    (429,b"SECRET","rate_limit"),
    (503,b"SECRET","http_error"),
    (200,b"<html>SECRET</html>","invalid_json"),
    (200,b"\xff","invalid_encoding"),
    (200,json.dumps({"data":[ROW]}).encode(),"pagination_metadata_missing"),
])
def test_transport_diagnosis_preserves_exact_cache(tmp_path,monkeypatch,loader,status,body,code):
    store=Store(tmp_path/"data.sqlite3")
    monkeypatch.setattr(p,"utc_now",lambda:NOW)
    monkeypatch.setattr(p.requests,"get",lambda *a,**k:Response(json.dumps(VALID).encode()))
    initial=loader(store,"SECRET",first=DAY,last=DAY,now=NOW)
    assert initial["acquired"]==NOW and not initial["failed"]
    monkeypatch.setattr(p,"utc_now",lambda:NOW+timedelta(minutes=1))
    monkeypatch.setattr(p.requests,"get",lambda *a,**k:Response(body,status))
    result=loader(store,"SECRET",first=DAY,last=DAY,now=NOW+timedelta(minutes=1),refresh=True)
    assert result["failed"] and result["cached"] and result["acquired"]==NOW
    assert result["refresh_reason_code"]==code
    assert result["refresh_http_status"]==(status if status>=400 else None)
    assert "SECRET" not in result["refresh_error"]


def test_no_cache_typed_error_and_monitor_sanitization(tmp_path,monkeypatch):
    store=Store(tmp_path/"data.sqlite3")
    monkeypatch.setattr(p,"utc_now",lambda:NOW)
    monkeypatch.setattr(p.requests,"get",lambda *a,**k:Response(b"SECRET",401))
    with pytest.raises(p.SourceUnavailable) as err:
        load_agsi(store,"SECRET",first=DAY,last=DAY,now=NOW)
    fields=p.acquisition_diagnostic_fields(err.value)
    assert fields=={"reason_code":"access_denied","http_status":401}
    assert "SECRET" not in str(err.value)
    row=acquisition_diagnostic(NOW,("test",{"at":NOW.isoformat(),"outcome":"failed",**fields}))
    assert row["attempt_reason_code"]=="access_denied" and row["attempt_http_status"]==401
    unsafe=acquisition_diagnostic(NOW,("test",{"at":NOW.isoformat(),"reason_code":"SECRET","http_status":"SECRET"}))
    assert unsafe["attempt_reason_code"] is None and unsafe["attempt_http_status"] is None


def test_italian_scope_not_overridden_by_other_country_batch():
    from gasops_app.live_sources import STATUS
    state={STATUS:{"sources":{"agsi":{"at":NOW.isoformat(),"outcome":"failed",
                                       "reason_code":"access_denied","http_status":403}}},
           "AGSI+_IT":{"attempted":NOW-timedelta(seconds=10),"error":"Aggiornamento non disponibile",
                      "outcome":"failed","attempt_diagnostic":{"at":(NOW-timedelta(seconds=5)).isoformat(),
                                                             "reason_code":"pagination_invalid","http_status":None}}}
    row=next(r for r in session_health(state,NOW) if r["source"]=="GIE · AGSI+")
    assert row["attempt_reason_code"]=="pagination_invalid"
    assert row["attempt_http_status"] is None
    assert row["attempt_basis"]=="national_inventory_request"
