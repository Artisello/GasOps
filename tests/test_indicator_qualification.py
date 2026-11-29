from datetime import date,timedelta
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import Observation,load_network_assets,verified_bindings
from gasops_app.indicator_qualification import scope_blockers
from gasops_app.system_status import _network_measure,StatusPolicy

DAY=date(2026,11,26)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=3)

def fixture():
    b=verified_bindings(load_network_assets())[0]
    o=Observation(b.infrastructure_id,b.point_direction,"Physical Flow",Decimal(100),"GWh/d",
                  START,STOP,DAY,NOW,(STOP+timedelta(hours=1)).isoformat(),
                  "ENTSOG","https://transparency.entsog.eu/","fixture","valid","Confirmed")
    bad=replace(o,indicator="Firm Technical",quality_status="unaligned")
    s=SimpleNamespace(point_direction=b.point_direction,records=(o,bad),first=DAY,last=DAY,acquired=NOW,
                      partial=True,failed=False,partial_reasons=("unaligned_record",))
    return b,o,s

def test_aggregate_qualification_local_defect_and_global_block():
    b,o,s=fixture()
    def measure(copy):return _network_measure((b,),(o,),(copy,),DAY,NOW,StatusPolicy(),"fixture","fixture")
    assert measure(s).freshness=="fresh"
    s.partial_reasons=("unaligned_record","pagination_unverified")
    assert measure(s).freshness=="partial"
    s.partial_reasons=("unaligned_record",)
    provisional=replace(o,publication_status="Provisional")
    s.records=(provisional,s.records[1])
    assert _network_measure((b,),(provisional,),(s,),DAY,NOW,StatusPolicy(),"fixture","fixture").freshness=="partial"

def test_other_day_defect_and_relevant_overlap():
    _,o,s=fixture()
    bad=replace(o,gas_day=DAY-timedelta(days=1),period_from=START-timedelta(days=1),period_to=START,quality_status="conflict")
    s.first=DAY-timedelta(days=1);s.records=(o,bad);s.partial_reasons=("conflicting_record",)
    assert not scope_blockers((s,),DAY,("Physical Flow",))
    assert scope_blockers((s,),DAY-timedelta(days=1),("Physical Flow",))

def test_unverifiable_target_chronology_never_exempted():
    _,o,s=fixture()
    s.records=(replace(o,observed_at=None),s.records[1])
    assert scope_blockers((s,),DAY,("Physical Flow",))==("indicator_cell_unverified",)
