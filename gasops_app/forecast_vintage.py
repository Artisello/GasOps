"""Provenance qualification of recorded public-series actuals, not provider attestation."""
from datetime import datetime, timezone

from .entsog_publication import srg_class,srg_chronology_verified


def instant(value):
    try:
        dt=value if isinstance(value,datetime) else datetime.fromisoformat(value)
        return dt.astimezone(timezone.utc) if dt.utcoffset() is not None else None
    except (ValueError,TypeError,AttributeError):
        return None


def actual_evidence(scope,flags,acquired,published,closed):
    """SRG oldest constituent acquisition versus dataset-level acquisition.

    Eurostat's updated timestamp and flags refer to the dataset and all row
    fields respectively; never invent a demand-cell publication timestamp.
    """
    tokens=set(flags.split())
    reasons=[]
    if tokens.intersection({"aggregati_incompleti","versioni_in_conflitto"}):
        reasons.append("incomplete_or_conflicting_source")
    acquired=instant(acquired)
    published_at=instant(published)
    closed=instant(closed)
    if acquired is None or closed is None or acquired<closed:
        reasons.append("acquisition_before_close_or_invalid")
    if published is not None and (published_at is None or acquired is None or published_at>acquired):
        reasons.append("dataset_chronology_invalid")
    oldest=None
    publication="unknown"
    if scope=="SRG":
        stamps=[t.split("=",1)[1] for t in tokens if t.startswith("acquisition_oldest=")]
        oldest=instant(stamps[0]) if len(stamps)==1 else None
        publication=srg_class(flags)
        if oldest is None:
            reasons.append("constituent_acquisition_unverified")
        elif closed is None or acquired is None or not closed<=oldest<=acquired:
            reasons.append("constituent_chronology_invalid")
        if publication!="confirmed":reasons.append("publication_"+publication)
        elif not srg_chronology_verified(flags):reasons.append("constituent_publication_chronology_unverified")
    elif scope=="IT":
        publication="dataset_only"
        if published_at is None:reasons.append("dataset_update_unverified")
        elif closed is None or published_at<closed:reasons.append("dataset_update_before_close")
        if tokens:reasons.append("row_flags_present")
    else:
        reasons.append("unknown_scope")
    invalid=any(r in reasons for r in ("acquisition_before_close_or_invalid","dataset_chronology_invalid",
        "constituent_chronology_invalid","dataset_update_before_close","unknown_scope","incomplete_or_conflicting_source"))
    return {"version":1,"state":"invalid" if invalid else "review" if reasons else "qualified",
            "reasons":reasons,"publication_status":publication,
            "constituent_oldest_acquired":oldest.isoformat() if oldest else None,
            "dataset_updated_at":published_at.isoformat() if published_at else None,
            "target_closed_at":closed.isoformat() if closed else None,
            "target_publication_at":None,
            "timestamp_scope":"constituent_oldest_and_bundle" if scope=="SRG" else "dataset",
            "finality_certified":False}
