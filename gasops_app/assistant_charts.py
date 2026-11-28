"""Read-only chat charts from report evidence, never from model text."""
from datetime import date
import math

import plotly.graph_objects as go

from .visuals import chart_style, TEAL, BLUE

MAX_POINTS=90


def _number(value):
    return type(value) in (int,float) and math.isfinite(value)


def _day(value):
    try:
        return isinstance(value,str) and date.fromisoformat(value).isoformat()==value
    except ValueError:
        return False


def _points(series):
    points=series.get("points",[])
    if not 2<=len(points)<=MAX_POINTS:return None
    if not all(_day(p.get("period")) and _number(p.get("value")) for p in points):return None
    dates=[p["period"] for p in points]
    if dates!=sorted(set(dates)):return None
    return dates,[p["value"] for p in points]


def _layout(fig,x,y,*,time=False):
    fig.update_layout(height=280,margin=dict(l=12,r=12,t=12,b=20),
        showlegend=False,hovermode="closest",
        xaxis=dict(title=x,type="date" if time else "linear",nticks=7,automargin=True),
        yaxis=dict(title=y,nticks=6,automargin=True))
    return chart_style(fig)


def series_figure(series,grain,*,alerts=()):
    data=_points(series)
    if data is None or grain not in ("month","gas_day"):return None
    dates,values=data
    fig=go.Figure(go.Scatter(x=dates,y=values,mode="lines+markers",connectgaps=False,
        line=dict(color=TEAL,width=2),marker=dict(size=5),
        hovertemplate="%{x|%m/%Y} · %{y:,.2f}<extra></extra>" if grain=="month" else "%{x|%d/%m/%Y} · %{y:,.2f}<extra></extra>"))
    by_date=dict(zip(dates,values))
    marked=[a for a in alerts if a.get("period") in by_date and a.get("value")==by_date[a["period"]]]
    if marked:
        fig.add_scatter(x=[a["period"] for a in marked],y=[a["value"] for a in marked],mode="markers",
            name="Scostamento statistico",marker=dict(color="#e6a23c",size=10,symbol="diamond"),
            hovertemplate="%{x} · %{y:,.2f}<extra>Scostamento statistico</extra>")
    return _layout(fig,"Mese" if grain=="month" else "Giorno gas",series["unit"],time=True)


def correlation_figure(payload):
    correlations=payload.get("correlations",[])
    if len(correlations)!=1:return None
    pair=correlations[0]
    keys=pair.get("series",[])
    if len(keys)!=2 or not _number(pair.get("pearson")) or abs(pair["pearson"])>1.0000001:return None
    series={item["id"]:item for item in payload.get("chart_series",[])}
    if any(key not in series for key in keys):return None
    a,b=(series[key] for key in keys)
    x,y=_points(a),_points(b)
    if not x or not y or x[0]!=y[0] or len(x[0])!=pair["n"] or len(x[0])<14:return None
    fig=go.Figure(go.Scatter(x=x[1],y=y[1],text=x[0],mode="markers",
        marker=dict(color=BLUE,size=7,opacity=.8),
        hovertemplate="%{text}<br>X: %{x:,.2f}<br>Y: %{y:,.2f}<extra></extra>"))
    return _layout(fig,a["metric"]+" ("+a["unit"]+")",b["metric"]+" ("+b["unit"]+")")


def comparison_figure(row,*,monthly=False):
    if not all(_number(row.get(k)) for k in ("before","after")):return None
    a,b=row.get("before_day"),row.get("after_day")
    if not _day(a) or not _day(b) or a>=b:return None
    labels=[a[:7],b[:7]] if monthly else [a,b]
    fig=go.Figure(go.Bar(x=labels,y=[row["before"],row["after"]],
        marker_color=[BLUE,TEAL],hovertemplate="%{x} · %{y:,.2f}<extra></extra>"))
    fig.update_layout(height=250,margin=dict(l=12,r=12,t=12,b=20),showlegend=False,
        xaxis=dict(type="category",automargin=True),yaxis=dict(title=row["unit"],rangemode="tozero"))
    return chart_style(fig)


def render_query(payload,report_id):
    import streamlit as st
    from .visuals import plot
    if payload["plan"]["operation"]=="correlation":
        fig=correlation_figure(payload)
        if fig is not None:plot(fig,key="assistant_scatter_"+report_id)
        return
    series=payload.get("chart_series",[])
    if not series:return
    # Different indicators retain separate axes and units; one visible chart.
    index=0
    if len(series)>1:
        index=st.selectbox("Indicatore del grafico",range(len(series)),
            format_func=lambda i:series[i]["metric"]+" · "+series[i]["unit"],
            key="assistant_chart_select_"+report_id)
    item=series[index]
    anomalies=next((a for a in payload.get("anomalies",[]) if a["id"]==item["id"]),{})
    fig=series_figure(item,payload["plan"]["grain"],alerts=anomalies.get("alerts",[]))
    if fig is not None:
        st.caption(item["metric"]+" · "+item["scope"]+" · "+item["source"])
        plot(fig,key="assistant_series_"+report_id)
        st.caption(item["status"])


def render_comparison(rows,report_id,*,monthly=False):
    import streamlit as st
    from .visuals import plot
    if not rows:return
    index=0
    if len(rows)>1:
        index=st.selectbox("Indicatore del grafico",range(len(rows)),
            format_func=lambda i:rows[i]["metric"]+" · "+rows[i]["unit"],
            key="assistant_compare_select_"+report_id)
    row=rows[index]
    fig=comparison_figure(row,monthly=monthly)
    if fig is not None:
        st.caption(row["metric"]+" · "+row["scope"]+" · "+row["source"])
        plot(fig,key="assistant_compare_"+report_id)
