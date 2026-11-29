from datetime import timedelta, datetime, timezone
from decimal import Decimal
import pytest

from gasops_app.italian_network import load_network_assets, verified_bindings
from gasops_app.gas_calendar import closed_gas_day, gas_day_bounds
from gasops_app.system_status import build_status

NOW = datetime(2026, 11, 29, 12, tzinfo=timezone.utc)
DAY = closed_gas_day(NOW)


@pytest.fixture
def sample():
    n = load_network_assets()
    b = next(iter(verified_bindings(n)))
    start, stop = gas_day_bounds(DAY)
    acquired = NOW-timedelta(hours=1)
    event = dict(source="ENTSOG TP Interruptions", source_id="fixture",
                 infrastructure_id=b.infrastructure_id, point_direction=b.point_direction,
                 period_from=start, period_to=stop, observed_at=acquired-timedelta(minutes=1),
                 retrieved_at=acquired, value=Decimal("5"), unit="GWh/d",
                 status="Pubblicato", mapping_confidence="confirmed")
    copy = dict(point_direction=b.point_direction, first=DAY, last=DAY,
                acquired=acquired, records=(event,), partial=False, failed=False)
    return n, b, copy, event


def evaluate(sample, copies):
    n,b,_,_ = sample
    s = build_status(n, (), {}, NOW, gas_day=DAY, interruptions=copies)
    row = next(r for r in s.event_monitoring["entsog_points"] if r["point_direction"]==b.point_direction)
    return s,row


@pytest.mark.parametrize("defect,reason", [
    ("direction", "record_invalid"), ("asset", "record_invalid"),
    ("unit", "record_invalid"), ("negative", "record_invalid"),
    ("publication", "record_chronology"), ("retrieval", "record_chronology"),
    ("unknown", "quantity_missing"), ("invalid_interval", "record_invalid"),
])
def test_bad_event_neither_qualifies_direction_nor_creates_notice(sample, defect, reason):
    _,_,copy,event = sample
    changes = {"direction":{"point_direction":"wrong"},
               "asset":{"infrastructure_id":"wrong"},
               "unit":{"unit":"MW"}, "negative":{"value":Decimal("-1")},
               "publication":{"observed_at":copy["acquired"]+timedelta(seconds=1)},
               "retrieval":{"retrieved_at":copy["acquired"]-timedelta(seconds=1)},
               "unknown":{"value":None}, "invalid_interval":{"period_to":event["period_from"]}}
    s,row = evaluate(sample, ({**copy,"records":({**event,**changes[defect]},)},))
    assert s.event_coverage.valid==0 and not s.active_events
    assert row["state"]=="partial" and reason in row["reasons"]
    assert row["response_evidence"]=="unverified"
    assert s.event_monitoring["entsog_invalid_records"]==(0 if defect=="unknown" else 1)
    assert s.event_monitoring["entsog_conflicting_copies"]==0
    assert s.event_monitoring["entsog_no_positive_records_returned"]==0
    assert s.event_monitoring["active_event_count"] is None


def test_tied_conflict_withheld_independently_of_order(sample):
    _,_,copy,event = sample
    other = {**copy,"records":({**event,"value":Decimal("9")},)}
    for copies in ((copy,other),(other,copy),(copy,other,copy)):
        s,row = evaluate(sample,copies)
        assert not s.active_events and s.event_coverage.valid==0
        assert "copy_conflict" in row["reasons"]
        assert s.event_monitoring["entsog_conflicting_copies"]==1


@pytest.mark.parametrize("kind", ["zero","empty","positive"])
def test_complete_response_distinguishes_returned_evidence(sample,kind):
    _,_,copy,event = sample
    records = () if kind=="empty" else ({**event,"value":Decimal("0")},) if kind=="zero" else (event,)
    s,row = evaluate(sample,({**copy,"records":records},))
    assert s.event_coverage.valid==1 and row["state"]=="complete"
    assert row["response_evidence"]==("positive_records" if kind=="positive" else "no_positive_records_returned")
    assert s.event_monitoring["entsog_no_positive_records_returned"]==(0 if kind=="positive" else 1)
    assert s.event_monitoring["entsog_invalid_records"]==0
    assert s.event_monitoring["entsog_conflicting_copies"]==0
    assert len(s.active_events)==(1 if kind=="positive" else 0)
    assert s.event_monitoring["active_event_count"] is None


def test_future_iip_edition_cannot_suppress_past_copy():
    from gasops_app.italian_network_events import iip_events
    n=load_network_assets()
    b=next(b for b in n.bindings if b.provider=="ALSI")
    start,stop=gas_day_bounds(DAY)
    row=dict(messageId="fixture",assetCode=b.external_id,countryCode="IT",eventStatus="Active",
             publicationDateTime=(NOW-timedelta(days=1)).isoformat(),
             eventStart=start.isoformat(),eventStop=stop.isoformat())
    old=dict(messages=[row],acquired=NOW)
    future=dict(messages=[{**row,"eventStatus":"Revoked","publicationDateTime":(NOW+timedelta(minutes=1)).isoformat()}],
                acquired=NOW+timedelta(minutes=2))
    events,unresolved=iip_events(n,{"historical_editions":[old,future]},DAY,DAY,now=NOW)
    assert len(events)==1 and unresolved==1
