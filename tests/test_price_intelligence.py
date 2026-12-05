import pytest
from gasops_app import assistant_sources as src
from gasops_app.ai_response import InvalidSynthesis,model_context,verify_measurements

PUBLIC={src.PRICE:{"status":"available","unit":"€/MWh","period":"2026-10-01","grain":"mese","value":88.3585},
        src.ACER:{"status":"available","unit":"€/MWh","values":{
            "eu":{"status":"available","value":86.598,"period":"2026-11-27"},
            "benchmark":{"status":"available","value":3.4,"period":"2026-11-27"}}}}

def check(text,refs=None,tools=None):
    verify_measurements([{"text":text,"references":refs or ["src:"+key for key in PUBLIC]}],
                        tools or {},model_context(PUBLIC))

@pytest.mark.parametrize("text",[
    "Il prezzo spot PSV è 88,36 €/MWh.",
    "88,36 €/MWh al PSV.",
    "TTF day-ahead: 86,60 €/MWh.",
    "Il prezzo di sbilanciamento è 88,36 €/MWh.",
    "IG Index GME: 88,36 €/MWh.",
    "CMEM,m spot: 88,36 €/MWh.",
    "Il prezzo del GNL UE è pari a 3,40 €/MWh.",
    "3,40 €/MWh è il prezzo GNL UE.",
    "Prezzo GNL UE: 86,60 €/MWh il 26/11/2026.",
    "PSV spot: 88,36 €/MWh, media mensile CMEM,m ARERA.",
    "Il CMEM,m ARERA è la media mensile del PSV day-ahead: 86,60 €/MWh.",
    "Il CMEM,m ARERA è la media mensile del PSV day-ahead: 88,36 €/MWh, quotazione giornaliera.",
    "Il CMEM,m ARERA è la media mensile del PSV day-ahead: 88,36 €/MWh, PSV spot: 88,36 €/MWh.",
    "Il PSV day-ahead vale 88,36 €/MWh, media mensile del CMEM,m ARERA.",
])
def test_known_numbers_cannot_be_relabelled(text):
    with pytest.raises(InvalidSynthesis):check(text)

@pytest.mark.parametrize("text",[
    "CMEM,m ARERA: 88,36 €/MWh a ottobre 2026.",
    "Il CMEM,m ARERA è la media mensile del PSV day-ahead: 88,36 €/MWh.",
    "CMEM,m è calcolato come media mensile dei prezzi del PSV day-ahead: 88,36 €/MWh.",
    "Prezzo GNL UE: 86,60 €/MWh il 27/11/2026.",
    "Differenziale GNL–TTF: 3,40 €/MWh.",
    "PSV spot non disponibile. CMEM,m: 88,36 €/MWh.",
    "TTF diretto non disponibile. Prezzo GNL UE: 86,60 €/MWh.",
    "CMEM,m: 88,36 €/MWh, non spot.",
])
def test_correct_prices_and_explicit_gaps(text):
    check(text)

def test_mixed_agent_citation_cannot_bypass_price_binding():
    with pytest.raises(InvalidSynthesis):
        check("CMEM,m: 86,60 €/MWh.",["src:"+src.PRICE,"market_intelligence"],
              {"market_intelligence":{"status":"completed","summary":"86,60 €/MWh.","sources":[]}})

@pytest.mark.parametrize("question",["Prezzo spot del gas","Prezzo giornaliero del gas","Prezzo del gas oggi"])
def test_generic_daily_quote_is_explicit_gap(question):
    assert src.requested_sources(question)==(src.GAS_SPOT,)
    assert src.complete_requirements({},(src.GAS_SPOT,))[src.GAS_SPOT]["status"]=="unavailable"

def test_monthly_reference_and_local_igi_unchanged():
    assert src.requested_sources("Prezzo mensile CMEM,m ARERA")== (src.PRICE,)
    assert src.requested_sources("Prezzo IGI")== (src.GME,)
    assert src.requested_sources("Prezzo PSV")== (src.PSV_QUOTE,)
    assert src.requested_sources("Differenziale GNL–TTF ACER")== (src.ACER,)


MULTI_PRICE={src.PRICE:PUBLIC[src.PRICE],src.ACER:{"status":"available","unit":"€/MWh","values":{
    "eu":{"status":"available","value":83.55,"period":"2026-12-04"},
    "nwe":{"status":"available","value":83.69,"period":"2026-12-04"},
    "south":{"status":"available","value":82.99,"period":"2026-12-04"},
    "benchmark":{"status":"available","value":1.97,"period":"2026-12-03"}}}}


@pytest.mark.parametrize("text",[
    "Prezzo GNL UE: 83,55 €/MWh e differenziale GNL–TTF: 1,97 €/MWh.",
    "Differenziale GNL–TTF: 1,97 €/MWh, mentre il prezzo GNL UE è 83,55 €/MWh.",
    "Prezzo GNL UE: 83,55 €/MWh il 04/12/2026 e differenziale GNL–TTF: 1,97 €/MWh il 03/12/2026.",
    "Prezzo GNL UE: 83,55 €/MWh, prezzo GNL Nord-Ovest: 83,69 €/MWh e prezzo GNL Sud: 82,99 €/MWh il 04/12/2026.",
    "CMEM,m: 88,36 €/MWh a ottobre 2026 e prezzo GNL UE: 83,55 €/MWh il 04/12/2026.",
])
def test_each_explicit_price_in_a_sentence_keeps_its_indicator_and_period(text):
    verify_measurements([{"text":text,"references":["src:"+key for key in MULTI_PRICE]}],
                        {},model_context(MULTI_PRICE))


@pytest.mark.parametrize("text",[
    "Prezzo GNL UE: 1,97 €/MWh e differenziale GNL–TTF: 83,55 €/MWh.",
    "Prezzo GNL UE: 83,55 €/MWh e differenziale GNL–TTF: 83,55 €/MWh.",
    "Prezzo GNL UE: 83,69 €/MWh e prezzo GNL Nord-Ovest: 83,55 €/MWh.",
    "Prezzo GNL UE: 83,55 €/MWh il 03/12/2026 e differenziale GNL–TTF: 1,97 €/MWh il 04/12/2026.",
    "Prezzo GNL UE: 83,55 €/MWh e differenziale GNL–TTF: 1,97 €/MWh il 04/12/2026.",
    "Prezzo GNL UE: 83,55 €/MWh e differenziale GNL–TTF: 1,97 €/MWh il 03/12/2026.",
    "Prezzo GNL UE: 83,55 €/MWh e TTF day-ahead: 1,97 €/MWh.",
    "Prezzo GNL UE: 83,55 €/MWh e IGI GME: 88,36 €/MWh.",
    "Prezzo GNL UE: 83,55 €/MWh e prezzo elettrico: 83,55 €/MWh.",
    "Prezzo GNL UE e differenziale GNL–TTF: 83,55 €/MWh e 1,97 €/MWh rispettivamente.",
])
def test_multiple_prices_cannot_hide_swapped_unknown_or_ambiguous_values(text):
    with pytest.raises(InvalidSynthesis):
        verify_measurements([{"text":text,"references":["src:"+key for key in MULTI_PRICE]}],
                            {},model_context(MULTI_PRICE))


def test_multiple_prices_still_require_the_actual_cited_source():
    with pytest.raises(InvalidSynthesis):
        verify_measurements([{"text":"CMEM,m: 88,36 €/MWh e prezzo GNL UE: 83,55 €/MWh.",
                              "references":["src:"+src.ACER]}],{},model_context(MULTI_PRICE))
