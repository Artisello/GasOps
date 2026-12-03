"""Offline-only extraction of reviewed GEM routes; no network or new GIS dependency."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

VERSION = "7c8c40496950bdb05e9a7c8625452f1d6fb713c7"
SOURCE = "https://github.com/GlobalEnergyMonitor/goit-ggit-pipeline-routes"
# Route geometry is independently versioned from the formal GGIT release.
# P0724 is the existing main line, not the proposed TAP expansion.
REVIEWED = {
    "P0439": ("Greenstream · offshore", "Sicilia", "514c58e127a00b3edb8b96752f8b059a7d9da64ca1372734d1381921b8bace34",
              "https://www.gem.wiki/Greenstream_Pipeline"),
    "P0724": ("TAP · offshore", "Puglia", "350c00cca262941943799385ba6847cd1ba2c537e18f103324731dab5e514f92", "https://www.gem.wiki/Trans-Adriatic_Gas_Pipeline"),
    "P6649": ("TransMed · TMPC offshore", "Sicilia", "dba75926161c514b7985c7e7ec6d74db1a9f5543ac83773d3aaedcad4ade62e3",
              "https://www.gem.wiki/Trans-Mediterranean_Gas_Pipeline"),
}


def line_key(line):
    points = tuple(tuple(round(v, 5) for v in point) for point in line)
    return min(points, points[::-1])


def build(directory, existing, *, retrieved_at):
    used = set()
    for feature in existing["features"]:
        if feature["properties"]["category"] != "pipeline":
            continue
        geometry = feature["geometry"]
        for line in geometry["coordinates"] if geometry["type"] == "MultiLineString" else [geometry["coordinates"]]:
            used.add(line_key(line))
    features = []
    for identifier, (name, region, expected, status_url) in REVIEWED.items():
        raw = (Path(directory) / (identifier + ".geojson")).read_bytes()
        if sha256(raw).hexdigest() != expected:
            raise ValueError("La geometria GEM differisce dalla versione verificata")
        source = json.loads(raw)
        lines = []
        for feature in source["features"]:
            props, geometry = feature["properties"], feature["geometry"]
            if identifier == "P0724" and props.get("location") != "underwater":
                continue
            if identifier == "P0439" and props.get("status") != "Operating":
                raise ValueError("Stato GEM non ammesso")
            if geometry["type"] != "LineString" or len(geometry["coordinates"]) < 2:
                raise ValueError("Tracciato GEM non valido")
            line = (geometry["coordinates"] if identifier == "P6649" else
                    [[round(lon, 5), round(lat, 5)] for lon, lat in geometry["coordinates"]])
            # No interpolation, coast snapping, completion or imported capacities.
            key = line_key(line)
            if key not in used:
                lines.append(line)
                used.add(key)
        if not lines:
            continue
        documentary = {}
        if identifier == "P6649":
            documentary = {"original_properties":source["features"][0]["properties"],
                "original_generator":source.get("generator"),
                "classification_override":{"field":"location", "original_value":"underground",
                    "display_class":"offshore", "verified_on":"2026-12-03",
                    "evidence_urls":[status_url, "https://www.transmed-spa.it/about-us.php?lg=2"],
                    "reason":"Estremi coerenti con Cap Bon–Mazara del Vallo; GEM Main Line operating e Transmed descrivono il sistema sottomarino TMPC. Correzione documentale della classe, non della geometria."},
                "modifications":"Tre vertici GEM originali invariati; solo riclassificazione documentale offshore; non rappresenta separatamente le cinque condotte TMPC"}
        features.append({"type":"Feature", "id":"GEM_GGIT_" + identifier,
            "geometry":{"type":"MultiLineString", "coordinates":lines}, "properties":{
                "name":name, "category":"pipeline", "country_code":"IT", "operator":None,
                "regions":[region], "status":"Sola geografia · stato GEM operating verificato il 03/12/2026, non disponibilità attuale",
                "source":"Global Energy Monitor · GGIT", "source_url":SOURCE + "/blob/" + VERSION + "/data/individual-routes/gas-pipelines/" + identifier + ".geojson",
                "source_id":identifier, "retrieved_at":retrieved_at, "observed_at":"2026-11-19",
                "geometry_accuracy":("Schema approssimativo GEM a tre vertici; approdi indicativi, non tracciato di posa né cinque condotte distinte" if identifier == "P6649" else
                    "Tracciato approssimativo GEM; accuratezza metrica non dichiarata, non certificato"),
                "license":"CC-BY-4.0", "dataset_version":"GEM routes " + VERSION,
                "quality_status":"approximate_geometry", "metadata":{"offshore":True,
                    "schematic":True, "source_sha256":expected, "status_source_url":status_url,
                    "status_verified_on":"2026-12-03", "modifications":"Solo tratto marino TAP; arrotondamento a 5 decimali; deduplica segmenti SciGRID",
                    "license_url":"https://globalenergymonitor.org/creative-commons-license", **documentary}}})
    return {"type":"FeatureCollection", "version":VERSION, "features":features}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="File GEM originali scaricati e verificati offline")
    parser.add_argument("--existing", type=Path, default=Path("data/italian-network/infrastructure.geojson"))
    parser.add_argument("--output", type=Path, default=Path("data/italian-network/offshore-gem.geojson"))
    parser.add_argument("--retrieved-at", required=True)
    args = parser.parse_args()
    result = build(args.directory, json.loads(args.existing.read_text()), retrieved_at=args.retrieved_at)
    args.output.write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")) + "\n")


if __name__ == "__main__":
    main()
