from datetime import datetime,timedelta,timezone
import pandas as pd
from gasops_app.source_hydration import _weather_rank,_weather
from gasops_app.store import Store

NOW=datetime(2026,11,29,12,tzinfo=timezone.utc)

def item(first,days,at,failed=False):
    return {"frame":pd.DataFrame({"temperature_c":10.0,"hdd":8.0},
                                  index=pd.date_range(first,periods=days)),
            "acquired":at,"cached":True,"failed":failed}

def test_forecast_coverage_prefers_complete_fresh_edition():
    complete=item("2026-11-30",7,NOW-timedelta(hours=2))
    partial=item("2026-12-01",6,NOW-timedelta(hours=1))
    stale=item("2026-11-30",7,NOW-timedelta(hours=13))
    assert _weather_rank(complete,"forecast",NOW)>_weather_rank(partial,"forecast",NOW)
    assert _weather_rank(partial,"forecast",NOW)>_weather_rank(stale,"forecast",NOW)
    assert _weather_rank(item("2026-11-30",7,NOW+timedelta(seconds=1)),"forecast",NOW) is None
    assert _weather_rank(item("2026-11-20",2,NOW),"forecast",NOW) is None

def test_weather_cache_uses_best_covered_window_without_mixing(tmp_path,monkeypatch):
    from gasops_app import weather_gas
    store=Store(tmp_path/"weather.db")
    store.cache("weather-gas-v2-forecast-2026-11-30-2026-12-06",(NOW-timedelta(hours=2)).isoformat(),"complete")
    store.cache("weather-gas-v2-forecast-2026-12-01-2026-12-06",(NOW-timedelta(hours=1)).isoformat(),"partial")
    def parse(text,at,*,first,last,cached):
        d=item(first,(last-first).days+1,at)
        return d["frame"],at,cached,False
    monkeypatch.setattr(weather_gas,"hourly_weather",parse)
    chosen=_weather(store,"forecast",NOW)
    assert len(chosen["frame"])==7
    assert chosen["acquired"]==NOW-timedelta(hours=2)
    assert chosen["cached"]
