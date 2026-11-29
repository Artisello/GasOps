from datetime import date,timedelta
from dataclasses import replace
from decimal import Decimal
from gasops_app.gas_calendar import gas_day_bounds
from gasops_app.italian_network import Observation,load_network_assets,verified_bindings
from gasops_app.italian_network_sources import Snapshot,encode_snapshot,decode_snapshot,coalesce_records,point_partial_reasons
from gasops_app.temporal_provenance import edition_end,srg_acquired,fresh_sequence_valid
from gasops_app.indicator_qualification import scope_blockers,covering_copies
from gasops_app.revision_history import retain,previous
from gasops_app.store import Store
from gasops_app.entsog import Month,combine,FIELDS

DAY=date(2026,11,26)
START,STOP=gas_day_bounds(DAY)
NOW=STOP+timedelta(hours=5)

def fixture():
    network=load_network_assets();b=verified_bindings(network)[0]
    a=STOP+timedelta(hours=1);z=a+timedelta(seconds=10)
    o=Observation(b.infrastructure_id,b.point_direction,"Physical Flow",Decimal(100),"GWh/d",
                  START,STOP,DAY,z,(a-timedelta(minutes=1)).isoformat(),
                  "ENTSOG","https://transparency.entsog.eu/","fixture","valid","Confirmed")
    manifest=({"offset":0,"acquired_at":a.isoformat(),"sha256":"a"*64,"count":200,"total":201},
              {"offset":200,"acquired_at":z.isoformat(),"sha256":"b"*64,"count":1,"total":201})
    s=Snapshot(b.point_direction,(o,),DAY,DAY,a,partial=True,partial_reasons=("page_vintage_unverified",),
               page_manifest=manifest,acquisition_mode="fresh_sequence")
    return network,b,s

def test_multipage_retained_but_not_qualified_and_not_future(tmp_path):
    n,b,s=fixture();store=Store(tmp_path/"s.db")
    assert fresh_sequence_valid(s) and retain(store,s)
    assert edition_end(s)==s.records[0].retrieved_at
    assert decode_snapshot(encode_snapshot(s))==s
    assert scope_blockers((s,),DAY,("Physical Flow",))==("page_vintage_unverified",)
    assert not covering_copies((s,),b.point_direction,DAY,s.acquired)
    assert covering_copies((s,),b.point_direction,DAY,NOW)==(s,)
    z=replace(s,acquired=NOW,page_manifest=(),acquisition_mode="legacy",partial=False,partial_reasons=(),
              records=(replace(s.records[0],retrieved_at=NOW),))
    assert previous(store,n,(z,),DAY,NOW)[0]==(s,)

def test_bad_or_cached_manifest_not_retained(tmp_path):
    _,_,s=fixture();store=Store(tmp_path/"s.db")
    assert not retain(store,replace(s,cached=True))
    assert not retain(store,replace(s,page_manifest=({**s.page_manifest[0],"sha256":None},s.page_manifest[1])))
    assert not retain(store,replace(s,records=(replace(s.records[0],retrieved_at=NOW),)))

def test_cached_multipage_not_atomic():
    _,_,s=fixture()
    pages={p["offset"]:{"count":p["count"],"total":p["total"],"count_verified":True,"failed":False}
           for p in s.page_manifest}
    assert point_partial_reasons(pages,s.records)==("page_vintage_unverified",)

def test_srg_selected_older_publication_keeps_original_acquisition():
    old=NOW-timedelta(days=2); newer=NOW-timedelta(minutes=1)
    keys={(DAY,k):100 for k in FIELDS}
    first=Month(keys,{DAY:set()},old,True,False,revisions={k:old for k in keys},
                publications={k:"confirmed" for k in keys})
    second=Month({k:90 for k in keys},{DAY:set()},newer,True,False,
                 revisions={k:old-timedelta(hours=1) for k in keys},publications={k:"confirmed" for k in keys})
    bundle=combine([first,second],DAY,DAY)
    assert bundle.rows.iloc[0].demand_gwh==300
    assert srg_acquired(bundle.rows.iloc[0].source_flag,bundle.origin.retrieved_at,NOW)==old
    assert srg_acquired("acquisition_oldest="+(NOW+timedelta(seconds=1)).isoformat(),old,NOW) is None
