"""Offline map and provenance regression for the reviewed GEM subset."""
from hashlib import sha256
import json
import shutil

import pytest

from gasops_app.italian_network import ASSETS, load_network_assets, selected_id, validate_geometry
from gasops_app.italian_network_map import deck, legend_symbol, OFFSHORE_COLOR
from scripts import build_gem_offshore as builder


def test_offshore_asset_scope_provenance_and_no_operational_mapping():
    network=load_network_assets()
    marine=[i for i in network.infrastructure if i.metadata.get("offshore")]
    assert {i.source_id for i in marine}=={"P0439","P0724","P6649"}
    assert all(not network.bindings_for(i.id) for i in marine)
    assert all(not {"capacity","length_km","flow","diameter_mm"}&i.metadata.keys() for i in marine)
    geography={g.infrastructure_id:g for g in network.geography}
    for item in marine:
        g=geography[item.id]
        validate_geometry(g.geometry,offshore=True)
        assert ("approssimativo" in g.geometry_accuracy or "tre vertici" in g.geometry_accuracy) and g.quality_status=="approximate_geometry"
        assert builder.VERSION in g.dataset_version and g.license=="CC-BY-4.0"
        assert builder.VERSION in g.source_url
    assert (ASSETS/"offshore-gem.geojson").stat().st_size<6_000


def test_old_asset_directory_without_supplement_remains_compatible(tmp_path):
    shutil.copytree(ASSETS,tmp_path,dirs_exist_ok=True)
    (tmp_path/"offshore-gem.geojson").unlink()
    assert len(load_network_assets(tmp_path).infrastructure)==456


def test_separate_static_offshore_stroke_and_same_picking_path():
    network=load_network_assets()
    boundary=json.loads((ASSETS/"italy.geojson").read_text())
    spec=json.loads(deck(network,boundary,network.infrastructure,"GEM_GGIT_P0724",reading_mode="SYSTEM",intelligence={}).to_json())
    layers={l["id"]:l for l in spec["layers"]}
    marine=layers["offshore-links"]
    assert marine["getLineColor"]==[*OFFSHORE_COLOR,255]
    assert len(marine["data"]["features"])==3 and not marine["pickable"]
    hit=layers["pipeline-hit-targets"]
    feature=next(f for f in hit["data"]["features"] if f["properties"]["infra_id"]=="GEM_GGIT_P0724")
    assert hit["pickable"] and hit["lineWidthMinPixels"]==18
    assert "Nessuna misura" in feature["properties"]["safe_summary"]
    assert selected_id({"selection":{"objects":{"pipeline-hit-targets":[feature]}}},{"GEM_GGIT_P0724"})=="GEM_GGIT_P0724"
    assert all(not isinstance(l.get("data"),str) for l in spec["layers"])
    assert not any(l["@@type"]=="TripsLayer" for l in spec["layers"])
    assert legend_symbol("pipeline")!=legend_symbol("offshore")


def synthetic_route(identifier):
    features=[{"type":"Feature","geometry":{"type":"LineString","coordinates":[[12,36],[13,37]]},
               "properties":{"status":"Operating","location":"underwater"}}]
    if identifier=="P0724":
        features.append({**features[0],"properties":{"location":"underground"}})
    return {"type":"FeatureCollection","features":features}


def test_offline_builder_pins_sources_filters_terrestrial_and_deduplicates(tmp_path,monkeypatch):
    reviewed={}
    for identifier,(name,region,_,url) in builder.REVIEWED.items():
        text=json.dumps(synthetic_route(identifier))
        (tmp_path/(identifier+".geojson")).write_text(text)
        reviewed[identifier]=(name,region,sha256(text.encode()).hexdigest(),url)
    monkeypatch.setattr(builder,"REVIEWED",reviewed)
    empty={"type":"FeatureCollection","features":[]}
    result=builder.build(tmp_path,empty,retrieved_at="2026-12-03T12:00:00Z")
    # Identical/reversed routes are shared once, including across providers.
    assert len(result["features"])==1
    prior={"type":"FeatureCollection","features":[{"properties":{"category":"pipeline"},
        "geometry":{"type":"LineString","coordinates":[[13,37],[12,36]]}}]}
    assert builder.build(tmp_path,prior,retrieved_at="2026-12-03T12:00:00Z")["features"]==[]
    with (tmp_path/"P0439.geojson").open("a") as f:f.write(" ")
    with pytest.raises(ValueError,match="versione verificata"):
        builder.build(tmp_path,empty,retrieved_at="2026-12-03T12:00:00Z")


def test_no_unreviewed_marine_scope_or_extra_point_category():
    with pytest.raises(ValueError):
        validate_geometry({"type":"LineString","coordinates":[[10,30],[12,37]]},offshore=True)
    with pytest.raises(ValueError):
        validate_geometry({"type":"Point","coordinates":[12,33]},offshore=True)


def test_tmpc_documentary_override_preserves_original_route_and_metadata():
    payload=json.loads((ASSETS/"offshore-gem.geojson").read_text())
    feature=next(f for f in payload["features"] if f["id"]=="GEM_GGIT_P6649")
    assert feature["geometry"]["coordinates"]==[[[11.0557619,37.0176978],
        [12.5327313,37.6583907],[12.5407833979,37.66749579624]]]
    metadata=feature["properties"]["metadata"]
    assert metadata["original_properties"]=={"layer":"-5","location":"underground",
        "man_made":"pipeline","substance":"gas","name":"Trans Mediterranean Pipeline"}
    assert metadata["original_generator"]=="JOSM"
    override=metadata["classification_override"]
    assert override["original_value"]=="underground" and override["display_class"]=="offshore"
    assert override["evidence_urls"]==["https://www.gem.wiki/Trans-Mediterranean_Gas_Pipeline",
        "https://www.transmed-spa.it/about-us.php?lg=2"]
    assert "tre vertici" in feature["properties"]["geometry_accuracy"]
    assert not load_network_assets().bindings_for(feature["id"])
