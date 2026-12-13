"""The report page: streamlit run app/report.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))  # so 'pipeline' is found

import altair as alt
import pandas as pd
import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

from pipeline import report_data as data
from pipeline.config import ConfigError, load_settings
from pipeline.db import get_engine

INK, MUTED, GRID = "#191919", "#666666", "#e8e8e8"
BLUE, GRAY, RED = "#257de0", "#c9c9c9", "#ec4647"
SENTIMENTS = ["negative", "neutral", "positive"]
SOURCES = {
    "llm": "AI",
    "safety_net": "Keyword safety net",
    "failsafe": "Not classified",
    "rule": "Earlier version",
}

st.set_page_config(page_title="Campaign Comment Insights", page_icon="💬", layout="wide")


@st.cache_resource
def engine():
    # The report never calls the AI, so it needs no API key.
    return get_engine(load_settings(provider_override="mock").database_url)


def styled(chart: alt.Chart) -> alt.Chart:
    return (chart.configure_view(stroke=None)
            .configure_axis(labelColor=MUTED, titleColor=MUTED, gridColor=GRID, domain=False, ticks=False,
                            labelFontSize=12, labelLimit=260)
            .configure_legend(labelColor=INK, title=None, orient="top", labelFontSize=12)
            .configure_header(labelColor=INK, labelFontSize=13, labelFontWeight="bold", title=None))


def sentiment_chart(df: pd.DataFrame) -> alt.Chart:
    df = df.assign(order=df["sentiment"].map(SENTIMENTS.index))
    return styled(
        alt.Chart(df).mark_bar(size=18, stroke="#ffffff", strokeWidth=2).encode(
            x=alt.X("share:Q", stack="zero", title=None, scale=alt.Scale(domain=[0, 1]),
                    axis=alt.Axis(format="%", tickCount=5)),
            y=alt.Y("campaign:N", title=None),
            color=alt.Color("sentiment:N", scale=alt.Scale(domain=SENTIMENTS, range=[RED, GRAY, BLUE])),
            order=alt.Order("order:Q"),
            tooltip=["product", "campaign", "sentiment", "comments", alt.Tooltip("share:Q", format=".0%")],
        ).properties(width=620, height=alt.Step(30))
        .facet(row=alt.Row("product:N", header=alt.Header(labelAngle=0, labelAlign="left", labelAnchor="start",
                                                           labelOrient="top")), spacing=14)
        .resolve_scale(y="independent")
    )


def bar_chart(df: pd.DataFrame, label: str, value: str, tooltip: list) -> alt.Chart:
    """Horizontal bars, one hue; rows that match the other list are filled, the rest is gray."""
    base = alt.Chart(df).encode(
        y=alt.Y(f"{label}:N", sort=None, title=None),
        x=alt.X(f"{value}:Q", title=None, axis=None, scale=alt.Scale(domainMax=float(df[value].max()) * 1.18)),
        tooltip=tooltip,
    )
    bars = base.mark_bar(size=16, cornerRadiusEnd=4).encode(
        color=alt.Color("match:N", legend=None, scale=alt.Scale(domain=[True, False], range=[BLUE, GRAY])))
    numbers = base.mark_text(align="left", dx=5, color=INK).encode(text=alt.Text(f"{value}:Q", format=","))
    return styled((bars + numbers).properties(height=alt.Step(26)))


def show_products(eng) -> None:
    products = data.side_effects_per_product(eng)
    symptoms, fda = data.reported_symptoms(eng), data.fda_reactions(eng)
    for p in products[products["product_id"].notna()].itertuples():
        with st.container(border=True):
            st.markdown(f"**{p.product}** · {p.ingredient}")
            number, ours_col, fda_col = st.columns([1, 2, 2], gap="large")
            number.metric("Side-effect comments", p.flagged, help=f"of {p.comments:,} comments on this product")
            if p.net_only:
                number.caption(f"{p.net_only} of them only by the keyword net (the AI saw no side effect)")
            ours = symptoms[symptoms["product_id"] == p.product_id].head(10).copy()
            theirs = fda[fda["product_id"] == p.product_id].copy()
            # Match on the whole list, not only on the ten symptoms shown.
            all_ours = set(symptoms[symptoms["product_id"] == p.product_id]["symptom"])
            ours["match"] = ours["symptom"].isin(set(theirs["group"].dropna()))
            theirs["match"] = theirs["group"].isin(all_ours)
            ours_col.caption("What customers describe (comments)")
            if ours.empty:
                ours_col.write("No side effects reported.")
            else:
                ours_col.altair_chart(bar_chart(ours, "symptom", "comments", ["symptom", "comments"]),
                                      width="stretch")
            fda_col.caption("Most reported to the FDA for this ingredient (reports)")
            if theirs.empty:
                fda_col.write("No openFDA data yet.")
            else:
                fda_col.altair_chart(bar_chart(theirs, "reaction", "reports", ["reaction", "reports"]),
                                     width="stretch")
                fda_col.markdown(f"[Check these numbers at openFDA]({theirs['query_url'].iloc[0]})")
    unknown = products[products["product_id"].isna()]
    if not unknown.empty:
        st.write(f"**{data.UNKNOWN}:** {unknown['flagged'].sum()} side-effect comments. Their post is not in "
                 "any delivery, so they can't be assigned to a product. They are in the review list above.")
    st.caption("Blue bars appear in both lists. openFDA counts reports that *mention* the ingredient. Many patients "
               "take several medicines, so the numbers are background, not proof that the ingredient is the cause.")


def show_review_list(eng) -> None:
    df = data.review_list(eng)
    df["flagged_by"] = df["flag_source"].map(SOURCES)
    one, two, three, four = st.columns(4)
    chosen = {
        "product": one.multiselect("Product", sorted(df["product"].unique())),
        "campaign": two.multiselect("Campaign", sorted(df["campaign"].unique())),
        "flagged_by": three.multiselect("Flagged by", sorted(df["flagged_by"].unique())),
    }
    search = four.text_input("Search in text")
    for column, values in chosen.items():
        if values:
            df = df[df[column].isin(values)]
    if search:
        df = df[df["text"].fillna("").str.contains(search, case=False, regex=False)
                | df["earlier_text"].fillna("").str.contains(search, case=False, regex=False)]
    df["post"] = df["post"].where(~df["post_missing"], df["post"].fillna("?") + " (missing)")
    columns = {
        "comment_id": "Comment", "text": "Current text", "reason": "Why it was flagged", "product": "Product",
        "campaign": "Campaign", "post": "Post", "flagged_by": "Flagged by", "earlier_text": "Earlier text",
        "symptoms": "Symptoms", "platform": "Platform", "created_at": "Posted",
    }
    table = df[list(columns)].rename(columns=columns)
    st.write(f"{len(table)} comments")
    st.dataframe(
        table, hide_index=True, width="stretch", height=460, row_height=70,
        column_config={
            "Posted": st.column_config.DatetimeColumn(format="YYYY-MM-DD", width="small"),
            "Current text": st.column_config.TextColumn(width=330),
            "Product": st.column_config.TextColumn(width=110),
            "Campaign": st.column_config.TextColumn(width=150),
            "Post": st.column_config.TextColumn(width=90),
            "Flagged by": st.column_config.TextColumn(width=130),
            "Earlier text": st.column_config.TextColumn(width="medium", help="Text before the comment was edited"),
            "Why it was flagged": st.column_config.TextColumn(width=330),
        },
    )
    st.download_button("Download this list (CSV)", table.to_csv(index=False).encode("utf-8-sig"),
                       "needs_human_review.csv", "text/csv")
    edited = table[table["Earlier text"] != ""]
    if not edited.empty:
        with st.expander(f"Edited comments: text before and after ({len(edited)})"):
            st.table(edited[["Comment", "Earlier text", "Current text"]].set_index("Comment"))


def main() -> None:
    st.title("Campaign Comment Insights")
    try:
        eng = engine()
        numbers = data.kpis(eng)
    except ConfigError as err:
        st.error(f"Config error: {err}")
        return
    except SQLAlchemyError:
        st.error("Can't read the database. Start it, then process a delivery: `python main.py data/delivery_1`")
        return
    if not numbers["classified"]:
        st.info("No results yet. Process a delivery first: `python main.py data/delivery_1`")
        return
    if any("mock" in m for m in numbers["models"]):
        st.warning("These results come from the built-in keyword mock, not from a real AI. "
                   "Set LLM_PROVIDER=gemini and run with --reclassify for real results.")

    a, b, c_, d = st.columns(4)
    a.metric("Comments", f"{numbers['comments']:,}")
    b.metric("Need human review", f"{numbers['flagged']:,}", help="Possible side effects")
    c_.metric("Post missing", f"{numbers['orphans']:,}", help="Comments that point to a post in no delivery")
    d.metric("Last delivery", numbers["last_delivery"] or "-")
    waiting = numbers["comments"] - numbers["classified"]
    if waiting:
        st.warning(f"{waiting:,} comments are not classified yet. Run the pipeline again to continue.")

    st.header("Needs human review")
    show_review_list(eng)

    st.header("Side effects per product")
    show_products(eng)

    st.header("Sentiment per campaign")
    spam = st.toggle("Include spam (always neutral)", value=False)
    sentiment = data.sentiment_per_campaign(eng, include_spam=spam)
    st.altair_chart(sentiment_chart(sentiment))
    with st.expander("Show as table"):
        st.dataframe(sentiment.pivot_table(index=["product", "campaign"], columns="sentiment", values="comments",
                                           fill_value=0).astype(int).reset_index(), hide_index=True)

    st.header("Data problems found and handled")
    with st.expander("Show the cleaning log per delivery"):
        st.dataframe(data.data_issues(eng), hide_index=True)


main()
