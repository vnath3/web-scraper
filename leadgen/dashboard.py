"""Streamlit dashboard for browsing and triaging scraped leads.

Mostly read-only against the leads table, with a few explicit write paths:
editing `status`, `notes`, and `follow_up_date` from the grid (minimal
outcome tracking, not a CRM — see DECISIONS.md), and the "+ New Scrape
Config" tab, which can write new config YAML files and trigger a run via
main.py's run_stream.

Run with: streamlit run leadgen/dashboard.py
"""

from __future__ import annotations

import re
import sqlite3
import sys
from datetime import date
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd
import streamlit as st
import yaml
from pydantic import ValidationError

# `streamlit run` puts this file's own directory on sys.path, not the repo
# root, so the `leadgen` package isn't importable without this.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from leadgen.config_loader import SourceConfig, load_config  # noqa: E402
from leadgen.messaging import build_message, build_whatsapp_url, load_labels, load_templates  # noqa: E402
from leadgen.storage import get_subarea_last_scraped  # noqa: E402
from main import run_and_publish  # noqa: E402

_REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = _REPO_ROOT / "data" / "leads.db"
DEFAULT_CONFIG_PATH = _REPO_ROOT / "config" / "sources.yaml"
CONFIG_DIR = _REPO_ROOT / "config"
MESSAGE_TEMPLATES_PATH = _REPO_ROOT / "config" / "message_templates.yaml"

STATUS_OPTIONS = ["new", "contacted", "no_answer", "converted", "rejected"]
SEGMENT_TAGS = [
    "no_digital_presence",
    "reputation_angle",
    "visibility_angle",
    "general_outreach",
]

GRID_COLUMNS = [
    "name",
    "category",
    "phone",
    "address",
    "sub_area",
    "website",
    "rating",
    "segment_tag",
    "niche_tag",
    "status",
    "notes",
    "follow_up_date",
    "date_found",
    "enrichment_source",
    "enrichment_phone",
    "enrichment_website_found",
    "enrichment_checked_at",
]


def _read_only_connection() -> sqlite3.Connection:
    uri = f"file:{DB_PATH.as_posix()}?mode=ro"
    return sqlite3.connect(uri, uri=True)


def _load_leads() -> pd.DataFrame:
    with _read_only_connection() as conn:
        return pd.read_sql_query("SELECT * FROM leads", conn)


def _load_calls_this_month() -> int:
    month_prefix = pd.Timestamp.today().strftime("%Y-%m")
    with _read_only_connection() as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(count), 0) FROM api_call_log WHERE date LIKE ?",
            (f"{month_prefix}%",),
        ).fetchone()
        return int(row[0])


def _load_monthly_budget() -> int:
    try:
        config = load_config(DEFAULT_CONFIG_PATH)
    except SystemExit:
        return 8000
    if config.api_budget is None:
        return 8000
    return config.api_budget.max_calls_per_month


def _load_message_templates() -> Dict[str, str]:
    if not MESSAGE_TEMPLATES_PATH.exists():
        return {}
    return load_templates(MESSAGE_TEMPLATES_PATH)


def _load_business_labels() -> Dict[str, str]:
    if not MESSAGE_TEMPLATES_PATH.exists():
        return {}
    return load_labels(MESSAGE_TEMPLATES_PATH)


def _save_changes(changes: Dict[str, Dict[str, Optional[str]]]) -> None:
    """Write status/notes/follow_up_date for the given place_ids. No other column."""
    conn = sqlite3.connect(DB_PATH)
    try:
        conn.executemany(
            "UPDATE leads SET status = ?, notes = ?, follow_up_date = ? WHERE place_id = ?",
            [
                (v["status"], v["notes"], v["follow_up_date"], place_id)
                for place_id, v in changes.items()
            ],
        )
        conn.commit()
    finally:
        conn.close()


def _to_iso_date_or_none(value: Any) -> Optional[str]:
    """Normalize a data_editor date cell (Timestamp/date/str/NaT/None) to ISO or None."""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if hasattr(value, "strftime"):
        return value.strftime("%Y-%m-%d")
    return str(value)


def _to_text_or_none(value: Any) -> Optional[str]:
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return str(value)


def _count_due_for_followup(df: pd.DataFrame) -> int:
    if df.empty or "follow_up_date" not in df.columns:
        return 0
    today_str = date.today().isoformat()
    mask = (
        df["follow_up_date"].notna()
        & (df["follow_up_date"] <= today_str)
        & (~df["status"].isin(["converted", "rejected"]))
    )
    return int(mask.sum())


def _apply_filters(
    df: pd.DataFrame,
    sub_areas: List[str],
    segment_tags: List[str],
    niche_tags: List[str],
    statuses: List[str],
    has_website: str,
    due_for_followup_only: bool = False,
) -> pd.DataFrame:
    filtered = df
    if sub_areas:
        filtered = filtered[filtered["sub_area"].isin(sub_areas)]
    if segment_tags:
        filtered = filtered[filtered["segment_tag"].isin(segment_tags)]
    if niche_tags:
        filtered = filtered[filtered["niche_tag"].isin(niche_tags)]
    if statuses:
        filtered = filtered[filtered["status"].isin(statuses)]
    if due_for_followup_only:
        today_str = date.today().isoformat()
        filtered = filtered[
            filtered["follow_up_date"].notna()
            & (filtered["follow_up_date"] <= today_str)
            & (~filtered["status"].isin(["converted", "rejected"]))
        ]
    if has_website == "Yes":
        filtered = filtered[filtered["website"].notna() & (filtered["website"] != "")]
    elif has_website == "No":
        filtered = filtered[filtered["website"].isna() | (filtered["website"] == "")]
    return filtered


def _render_summary(df: pd.DataFrame) -> None:
    cols = st.columns(1 + len(SEGMENT_TAGS))
    cols[0].metric("Total leads", len(df))
    for col, tag in zip(cols[1:], SEGMENT_TAGS):
        col.metric(tag, int((df["segment_tag"] == tag).sum()))

    status_counts = df["status"].fillna("new").value_counts()
    status_cols = st.columns(max(len(status_counts), 1))
    for col, (status_value, count) in zip(status_cols, status_counts.items()):
        col.metric(f"status: {status_value}", int(count))


def _render_category_tab(category: str, category_df: pd.DataFrame) -> None:
    _render_summary(category_df)

    due_count = _count_due_for_followup(category_df)
    if due_count:
        st.warning(f"{due_count} lead(s) due for follow-up today")
    else:
        st.caption("No leads due for follow-up today.")

    display_df = category_df[["place_id", *GRID_COLUMNS]].set_index("place_id").copy()
    display_df["follow_up_date"] = pd.to_datetime(display_df["follow_up_date"], errors="coerce")

    templates = _load_message_templates()
    labels = _load_business_labels()
    lead_records = category_df.set_index("place_id").to_dict(orient="index")
    whatsapp_urls = [build_whatsapp_url(lead_records[pid], templates, labels) for pid in display_df.index]
    display_df["whatsapp_message"] = [
        build_message(lead_records[pid], templates, labels) if url else "(no mobile number)"
        for pid, url in zip(display_df.index, whatsapp_urls)
    ]
    display_df["whatsapp_url"] = whatsapp_urls

    st.caption(
        "**Send WhatsApp** opens WhatsApp with the message pre-filled in a new tab — "
        "it does not send automatically. Review the message, then send it yourself. "
        "Edit wording in `config/message_templates.yaml`."
    )

    edited_df = st.data_editor(
        display_df,
        key=f"editor_{category}",
        hide_index=True,
        width="stretch",
        row_height=32,
        column_config={
            "name": st.column_config.TextColumn("Name", width="medium", disabled=True),
            "category": st.column_config.TextColumn("Category", width="small", disabled=True),
            "phone": st.column_config.TextColumn("Phone", width="medium", disabled=True),
            "address": st.column_config.TextColumn("Address", width="large", disabled=True),
            "sub_area": st.column_config.TextColumn("Sub-area", width="small", disabled=True),
            "website": st.column_config.LinkColumn("Website", width="large", disabled=True),
            "rating": st.column_config.NumberColumn("Rating", width="small", disabled=True),
            "segment_tag": st.column_config.TextColumn("Segment", width="medium", disabled=True),
            "niche_tag": st.column_config.TextColumn("Niche", width="medium", disabled=True),
            "status": st.column_config.SelectboxColumn(
                "Status", width="small", options=STATUS_OPTIONS, required=True
            ),
            "notes": st.column_config.TextColumn("Notes", width="large"),
            "follow_up_date": st.column_config.DateColumn(
                "Follow-up date", width="small", format="YYYY-MM-DD"
            ),
            "date_found": st.column_config.TextColumn("Date found", width="small", disabled=True),
            "enrichment_source": st.column_config.TextColumn(
                "Enrichment source", width="small", disabled=True
            ),
            "enrichment_phone": st.column_config.TextColumn(
                "Enrichment phone", width="medium", disabled=True
            ),
            "enrichment_website_found": st.column_config.LinkColumn(
                "Enrichment website", width="large", disabled=True
            ),
            "enrichment_checked_at": st.column_config.TextColumn(
                "Enrichment checked at", width="medium", disabled=True
            ),
            "whatsapp_message": st.column_config.TextColumn(
                "Message preview", width="large", disabled=True
            ),
            "whatsapp_url": st.column_config.LinkColumn(
                "Send WhatsApp",
                width="small",
                disabled=True,
                display_text="Open WhatsApp",
            ),
        },
    )

    save_col, export_col = st.columns([1, 1])

    with save_col:
        if st.button("Save changes", key=f"save_{category}"):
            changes: Dict[str, Dict[str, Optional[str]]] = {}
            for place_id, new_row in edited_df.iterrows():
                orig_row = display_df.loc[place_id]

                new_status = new_row["status"]
                new_notes = _to_text_or_none(new_row["notes"])
                new_follow_up = _to_iso_date_or_none(new_row["follow_up_date"])

                orig_notes = _to_text_or_none(orig_row["notes"])
                orig_follow_up = _to_iso_date_or_none(orig_row["follow_up_date"])

                if (
                    new_status != orig_row["status"]
                    or new_notes != orig_notes
                    or new_follow_up != orig_follow_up
                ):
                    changes[place_id] = {
                        "status": new_status,
                        "notes": new_notes,
                        "follow_up_date": new_follow_up,
                    }

            if changes:
                _save_changes(changes)
                st.success(f"Saved {len(changes)} change(s).")
                st.rerun()
            else:
                st.info("No changes to save.")

    with export_col:
        csv_bytes = category_df[GRID_COLUMNS].to_csv(index=False).encode("utf-8")
        st.download_button(
            "Export this view to CSV",
            data=csv_bytes,
            file_name=f"leads_{category}.csv",
            mime="text/csv",
            key=f"export_{category}",
        )


def _slugify_category(category: str) -> str:
    slug = category.strip().lower()
    slug = re.sub(r"\s+", "_", slug)
    slug = re.sub(r"[^a-z0-9_]", "", slug)
    slug = re.sub(r"_+", "_", slug).strip("_")
    return slug


def _parse_sub_areas(raw: str) -> List[str]:
    parts = re.split(r"[\n,]+", raw)
    return [p.strip() for p in parts if p.strip()]


def _list_config_files() -> List[str]:
    if not CONFIG_DIR.exists():
        return []
    return sorted(p.name for p in CONFIG_DIR.glob("*.yaml"))


def _estimate_subareas_to_run(config: SourceConfig, force_rescrape: bool) -> int:
    """Lower-bound estimate of sub-areas this run will actually hit."""
    if force_rescrape or not DB_PATH.exists():
        return len(config.sub_areas)
    return sum(
        1
        for sub_area in config.sub_areas
        if get_subarea_last_scraped(config.category, sub_area) is None
    )


def _handle_save_config(
    category: str,
    location: str,
    sub_areas_raw: str,
    radius_meters: int,
    require_phone: bool,
    niche_keywords: Dict[str, List[str]],
) -> None:
    errors = []
    category_slug = _slugify_category(category)
    sub_areas = _parse_sub_areas(sub_areas_raw)

    if not category.strip():
        errors.append("Category is required.")
    elif not category_slug:
        errors.append(
            "Category must contain at least one letter or digit to generate a filename."
        )
    if not location.strip():
        errors.append("Location is required.")
    if not sub_areas:
        errors.append("At least one sub-area is required.")

    if errors:
        for error in errors:
            st.error(error)
        return

    filename = f"sources_{category_slug}.yaml"
    config_path = CONFIG_DIR / filename

    if config_path.exists() and not st.session_state.get("new_cfg_overwrite", False):
        st.error(
            f"config/{filename} already exists. Check 'Overwrite existing config' "
            f"below to replace it, then click Save Config again."
        )
        return

    raw_config: Dict[str, object] = {
        "category": category.strip(),
        "location": location.strip(),
        "sub_areas": sub_areas,
        "radius_meters": int(radius_meters),
        "require_phone": bool(require_phone),
    }
    if niche_keywords:
        raw_config["niche_keywords"] = niche_keywords

    try:
        validated = SourceConfig(**raw_config)
    except ValidationError as exc:
        st.error("Config failed validation — nothing was written:")
        st.code(str(exc))
        return

    output: Dict[str, object] = {
        "category": validated.category,
        "location": validated.location,
        "sub_areas": validated.sub_areas,
        "radius_meters": validated.radius_meters,
        "require_phone": validated.require_phone,
    }
    if validated.niche_keywords:
        output["niche_keywords"] = validated.niche_keywords

    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(output, f, sort_keys=False, allow_unicode=True)

    st.success(f"Saved config/{filename}")
    st.session_state["last_saved_config"] = filename


def _execute_run(config_path: str, force_rescrape: bool) -> None:
    st.write("**Run output:**")
    log_lines: List[str] = []
    log_placeholder = st.empty()

    try:
        for line in run_and_publish(config_path, force_rescrape=force_rescrape):
            log_lines.append(line)
            log_placeholder.code("\n".join(log_lines))
    except Exception as exc:  # noqa: BLE001 - surface any failure in the UI, don't crash the app
        st.error(f"Run failed: {exc}")
        return

    st.success(
        "Run finished. Click below to refresh the dashboard tabs above — a new "
        "category tab appears automatically if this was a new vertical."
    )
    if st.button("Refresh dashboard now", key="refresh_after_run"):
        st.rerun()


def _render_run_scraper_section(selected_filename: str) -> None:
    config_path = CONFIG_DIR / selected_filename
    try:
        config = load_config(config_path)
    except SystemExit as exc:
        st.error(f"Could not load config/{selected_filename}: {exc}")
        return

    calls_used = _load_calls_this_month() if DB_PATH.exists() else 0
    force_rescrape = st.checkbox(
        "Force rescrape (ignore previously-scraped sub-areas)",
        key=f"force_rescrape_{selected_filename}",
    )

    near_limit = False
    if config.api_budget:
        max_calls = config.api_budget.max_calls_per_month
        subareas_to_run = _estimate_subareas_to_run(config, force_rescrape)
        projected_min = calls_used + 2 * subareas_to_run  # locate the area, then search it
        st.write(
            f"API budget: **{calls_used:,} / {max_calls:,}** calls used this month. "
            f"This run will hit at least {subareas_to_run} sub-area(s) "
            f"(2+ calls each; each qualifying place adds one more Place Details "
            f"call on top) — projected minimum usage: **{projected_min:,} / {max_calls:,}**."
        )
        warn_threshold = max_calls * config.api_budget.warn_at_percent / 100
        near_limit = projected_min >= warn_threshold
    else:
        st.write(f"API calls this month: {calls_used:,} (no api_budget configured for this config).")

    confirmed = True
    if near_limit:
        st.warning(
            "Projected usage is close to (or over) this config's monthly budget. "
            "Confirm you want to proceed."
        )
        confirmed = st.checkbox("I understand, run anyway", key=f"confirm_run_{selected_filename}")

    if st.button(
        "Run Scraper",
        key=f"run_scraper_{selected_filename}",
        disabled=near_limit and not confirmed,
    ):
        _execute_run(str(config_path), force_rescrape)


def _render_new_config_tab() -> None:
    st.header("Create a new scrape config")

    category = st.text_input(
        "Category", key="new_cfg_category", placeholder='e.g. "dentist", "hardware store"'
    )
    location = st.text_input(
        "Location (city)", key="new_cfg_location", placeholder="e.g. Chhatrapati Sambhaji Nagar"
    )
    sub_areas_raw = st.text_area(
        "Sub-areas (one per line, or comma-separated)", key="new_cfg_subareas"
    )
    radius_meters = st.number_input(
        "Radius (meters)", min_value=100, value=5000, step=500, key="new_cfg_radius"
    )
    require_phone = st.checkbox(
        "Require phone number to qualify", value=True, key="new_cfg_require_phone"
    )

    niche_keywords: Dict[str, List[str]] = {}
    with st.expander("Advanced: niche keywords (optional)"):
        if "niche_row_count" not in st.session_state:
            st.session_state["niche_row_count"] = 1
        for i in range(st.session_state["niche_row_count"]):
            col1, col2 = st.columns([1, 2])
            with col1:
                niche_name = st.text_input(f"Niche name #{i + 1}", key=f"niche_name_{i}")
            with col2:
                niche_kw_raw = st.text_input(
                    f"Keywords #{i + 1} (comma-separated)", key=f"niche_kw_{i}"
                )
            if niche_name.strip() and niche_kw_raw.strip():
                keywords = [k.strip() for k in niche_kw_raw.split(",") if k.strip()]
                if keywords:
                    niche_keywords[niche_name.strip()] = keywords
        if st.button("Add another niche", key="add_niche_row"):
            st.session_state["niche_row_count"] += 1
            st.rerun()

    category_slug = _slugify_category(category)
    filename = f"sources_{category_slug}.yaml" if category_slug else None

    if filename:
        st.caption(f"Will save to: `config/{filename}`")
    else:
        st.caption("Enter a category to see the target filename.")

    if filename and (CONFIG_DIR / filename).exists():
        st.warning(f"config/{filename} already exists.")
        st.checkbox("Overwrite existing config", key="new_cfg_overwrite")

    if st.button("Save Config", key="save_new_config"):
        _handle_save_config(
            category, location, sub_areas_raw, radius_meters, require_phone, niche_keywords
        )

    st.divider()
    st.subheader("Run a saved config")

    all_configs = _list_config_files()
    if not all_configs:
        st.info("No config files found in config/ yet — save one above first.")
        return

    default_index = 0
    last_saved = st.session_state.get("last_saved_config")
    if last_saved and last_saved in all_configs:
        default_index = all_configs.index(last_saved)

    selected_config = st.selectbox(
        "Config to run", all_configs, index=default_index, key="run_config_select"
    )
    if selected_config:
        _render_run_scraper_section(selected_config)


def main() -> None:
    st.set_page_config(page_title="Lead Generation Dashboard", layout="wide")
    st.title("Lead Generation Dashboard")

    db_exists = DB_PATH.exists()
    if db_exists:
        calls_used = _load_calls_this_month()
        budget = _load_monthly_budget()
        st.caption(f"API calls this month: {calls_used:,} / {budget:,}")
    else:
        st.caption("No database yet — create and run a config below to get started.")

    df = _load_leads() if db_exists else pd.DataFrame()

    categories: List[str] = []
    sub_areas: List[str] = []
    segment_tags: List[str] = []
    niche_tags: List[str] = []
    statuses: List[str] = []
    has_website = "All"
    due_for_followup_only = False

    if not df.empty:
        st.sidebar.header("Filters")
        sub_areas = st.sidebar.multiselect(
            "Sub-area", sorted(df["sub_area"].dropna().unique().tolist())
        )
        segment_tags = st.sidebar.multiselect(
            "Segment tag", sorted(df["segment_tag"].dropna().unique().tolist())
        )
        niche_tags = st.sidebar.multiselect(
            "Niche", sorted(df["niche_tag"].dropna().unique().tolist())
        )
        statuses = st.sidebar.multiselect(
            "Status", sorted(df["status"].dropna().unique().tolist())
        )
        has_website = st.sidebar.radio("Has website", ["All", "Yes", "No"], horizontal=True)
        due_for_followup_only = st.sidebar.checkbox(
            "Due for follow-up", key="due_for_followup_filter"
        )
        categories = sorted(df["category"].dropna().unique().tolist())
    else:
        st.info("No leads yet. Use the '+ New Scrape Config' tab below to get started.")

    tabs = st.tabs(categories + ["+ New Scrape Config"])

    for tab, category in zip(tabs[:-1], categories):
        with tab:
            category_df = df[df["category"] == category]
            filtered_df = _apply_filters(
                category_df,
                sub_areas,
                segment_tags,
                niche_tags,
                statuses,
                has_website,
                due_for_followup_only,
            )
            _render_category_tab(category, filtered_df)

    with tabs[-1]:
        _render_new_config_tab()


if __name__ == "__main__":
    main()
