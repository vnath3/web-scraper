"""CLI entrypoint for the lead-generation scraper."""

from __future__ import annotations

import argparse
import calendar
from collections import Counter
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterator, List, Optional, Tuple

from dotenv import load_dotenv

from leadgen.config_loader import ApiBudgetConfig, SourceConfig, load_config
from leadgen.enrichment import ENRICHMENT_SOURCES
from leadgen.exporter import export_to_csv
from leadgen.filters import apply_filter
from leadgen.niche import assign_niche_tag
from leadgen.places_client import (
    ApiCallCounter,
    bounding_box,
    get_place_details,
    locate_area,
    text_search,
    within_radius,
)
from leadgen.storage import (
    count_leads_needing_enrichment,
    get_calls_this_month,
    get_leads_needing_enrichment,
    get_subarea_last_scraped,
    insert_lead,
    mark_subarea_scraped,
    update_enrichment,
)


def _days_until_month_reset(today: date) -> int:
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    return days_in_month - today.day + 1


def _check_budget(
    budget: ApiBudgetConfig, warned: List[bool]
) -> Tuple[bool, Optional[str]]:
    """Returns (ok, message). ok=False means the run must stop; message is
    non-None whenever there's something worth surfacing to the caller
    (a stop notice or a one-time warning-threshold notice)."""
    calls_so_far = get_calls_this_month()

    if calls_so_far >= budget.max_calls_per_month:
        days_left = _days_until_month_reset(date.today())
        message = (
            f"API budget exceeded: {calls_so_far}/{budget.max_calls_per_month} "
            f"calls used this month. Budget resets in {days_left} day(s). "
            f"Stopping run — no more API calls will be made."
        )
        return False, message

    warn_threshold = budget.max_calls_per_month * budget.warn_at_percent / 100
    if calls_so_far >= warn_threshold and not warned[0]:
        message = (
            f"WARNING: {calls_so_far}/{budget.max_calls_per_month} calls used "
            f"this month ({budget.warn_at_percent}%+ threshold). Continuing."
        )
        warned[0] = True
        return True, message

    return True, None


def run_stream(config_path: str, force_rescrape: bool = False) -> Iterator[str]:
    """Core scrape run, yielding human-readable progress lines as it goes.

    This is the single source of truth for what `run` does — both the CLI
    (`run`, below) and the dashboard's "Run Scraper" button consume this
    same generator, so progress reporting and budget/skip logic never
    drift between the two entry points.
    """
    load_dotenv()
    config: SourceConfig = load_config(config_path)
    counter = ApiCallCounter()
    warned = [False]
    budget_exceeded = False
    subareas_skipped = 0
    subareas_scraped = 0
    subareas_not_located: List[str] = []

    # place_id -> (basic search result, sub_area it was found in)
    found: Dict[str, Dict[str, Any]] = {}

    if config.zone:
        yield f"Zone: {config.zone}"

    for sub_area in config.sub_areas:
        last_scraped_at = get_subarea_last_scraped(config.category, sub_area)
        if last_scraped_at and not force_rescrape:
            yield f"Skipping {sub_area} — already scraped on {last_scraped_at}"
            subareas_skipped += 1
            continue

        if config.api_budget is not None:
            ok, message = _check_budget(config.api_budget, warned)
            if message:
                yield message
            if not ok:
                budget_exceeded = True
                break

        yield f"Searching {sub_area}..."
        query = f"{config.category} in {sub_area}, {config.location}"
        area = locate_area(f"{sub_area}, {config.location}", counter=counter)
        if area is None:
            # Not marked as scraped, so a corrected config can retry it.
            yield f"  could not find {sub_area} on Google — skipped, check its spelling"
            subareas_not_located.append(sub_area)
            continue

        if config.api_budget is not None:
            ok, message = _check_budget(config.api_budget, warned)
            if message:
                yield message
            if not ok:
                budget_exceeded = True
                break

        results = text_search(
            query,
            location_restriction=bounding_box(area, config.radius_meters),
            counter=counter,
        )
        in_range = [
            p for p in results if within_radius(p.get("location"), area, config.radius_meters)
        ]
        for place in in_range:
            place_id = place.get("place_id")
            if not place_id:
                continue
            if place_id not in found:
                found[place_id] = {**place, "sub_area": sub_area}

        mark_subarea_scraped(
            config.category, sub_area, datetime.now(timezone.utc).isoformat()
        )
        subareas_scraped += 1
        yield (
            f"  found {len(in_range)} place(s) within {config.radius_meters} m of "
            f"{area.name} ({area.latitude:.4f}, {area.longitude:.4f})"
        )

    total_found = len(found)
    qualified_count = 0
    drop_reasons: Counter = Counter()
    processed = 0

    if not budget_exceeded and found:
        yield f"Fetching details for {total_found} place(s)..."

        for place_id, place in found.items():
            if config.api_budget is not None:
                ok, message = _check_budget(config.api_budget, warned)
                if message:
                    yield message
                if not ok:
                    budget_exceeded = True
                    break

            details = get_place_details(place_id, counter=counter)
            filtered = apply_filter(details, config)
            processed += 1

            if filtered["qualified"]:
                qualified_count += 1

                niche_tag = "unspecified"
                if config.niche_keywords:
                    niche_tag, _matched_via = assign_niche_tag(
                        google_types=filtered.get("types"),
                        primary_type=filtered.get("primary_type"),
                        name=filtered.get("name") or "",
                        niche_keywords=config.niche_keywords,
                    )

                lead = {
                    "place_id": filtered.get("place_id"),
                    "name": filtered.get("name"),
                    "phone": filtered.get("phone"),
                    "address": filtered.get("address"),
                    "category": config.category,
                    "website": filtered.get("website"),
                    "rating": filtered.get("rating"),
                    "rating_count": filtered.get("rating_count"),
                    "business_status": filtered.get("business_status"),
                    "segment_tag": filtered.get("segment_tag"),
                    "sub_area": place.get("sub_area"),
                    "date_found": date.today().isoformat(),
                    "google_types": filtered.get("types"),
                    "niche_tag": niche_tag,
                }
                insert_lead(lead)
            else:
                drop_reasons[filtered["drop_reason"]] += 1

            yield (
                f"  [{processed}/{total_found}] qualified={qualified_count} "
                f"dropped={processed - qualified_count}"
            )

    dropped_count = total_found - qualified_count

    yield "=== Run Summary ==="
    if budget_exceeded:
        yield "(run stopped early — monthly API budget exceeded)"
    yield (
        f"{subareas_skipped} sub-areas skipped (already scraped), "
        f"{subareas_scraped} sub-areas scraped this run"
    )
    if subareas_not_located:
        yield f"Sub-areas not found on Google: {', '.join(subareas_not_located)}"
    yield f"Total places found:     {total_found}"
    yield f"Total qualified leads:  {qualified_count}"
    yield f"Total dropped:          {dropped_count}"
    if drop_reasons:
        for reason, count in drop_reasons.items():
            yield f"  - {reason}: {count}"
    yield f"Total API calls made:   {counter.count}"
    yield f"Total API calls this month: {get_calls_this_month()}"


def run_and_publish(config_path: str, force_rescrape: bool = False) -> Iterator[str]:
    """run_stream, then refresh the online leads page. Used by the CLI and dashboard."""
    from leadgen.leads_page import publish_after_run

    yield from run_stream(config_path, force_rescrape=force_rescrape)
    yield from publish_after_run()


def run(config_path: str, force_rescrape: bool = False) -> None:
    for line in run_and_publish(config_path, force_rescrape=force_rescrape):
        print(line)


def publish(force: bool) -> None:
    from leadgen.leads_page import LeadsPageError, publish as publish_page

    try:
        print(publish_page(force=force))
    except LeadsPageError as exc:
        raise SystemExit(f"Leads page not updated: {exc}") from exc


def enrich(config_path: str) -> None:
    load_dotenv()
    config: SourceConfig = load_config(config_path)

    if config.enrichment is None or not config.enrichment.enabled:
        print("Enrichment is not enabled in this config. Nothing to do.")
        return

    search_fn = ENRICHMENT_SOURCES[config.enrichment.source]
    max_leads = config.enrichment.max_leads_per_run

    total_backlog = count_leads_needing_enrichment()
    leads = get_leads_needing_enrichment(max_leads)
    attempted = 0
    succeeded = 0
    failed = 0

    for lead in leads:
        attempted += 1
        result = search_fn(lead["name"], lead.get("address") or config.location)
        checked_at = datetime.now(timezone.utc).isoformat()

        if result.get("error"):
            failed += 1
        else:
            succeeded += 1

        update_enrichment(
            place_id=lead["place_id"],
            source=config.enrichment.source,
            phone=result.get("phone"),
            website_found=result.get("website"),
            checked_at=checked_at,
        )

    skipped = max(total_backlog - attempted, 0)

    print("=== Enrichment Summary ===")
    print(f"Attempted:               {attempted}")
    print(f"Succeeded:               {succeeded}")
    print(f"Failed:                  {failed}")
    print(f"Skipped (over run cap):  {skipped}")


def export(output_path: str) -> None:
    rows_written = export_to_csv(output_path)
    print(f"Exported {rows_written} leads to {output_path}")


def outreach(
    config_path: str,
    lang: str,
    limit: Optional[int],
    segment: Optional[str],
    output: Optional[str],
    mark: bool,
) -> None:
    from leadgen.outreach import (
        build_outreach,
        load_leads,
        load_outreach_settings,
        mark_contacted,
        write_csv,
        write_html,
    )

    config = load_config(config_path)
    if not config.outreach:
        raise SystemExit(
            f"{config_path} has no `outreach.demo` set — add which flowgridlabs.com demo to show, e.g.\n"
            "outreach:\n  demo: \"<demo-folder>\""
        )
    settings = load_outreach_settings()
    selection = build_outreach(
        load_leads(config.category),
        settings=settings,
        demo=config.outreach.demo,
        lang=lang,
        limit=limit or settings.default_limit,
        segment=segment,
    )
    stem = output or f"outreach/{config.outreach.demo}-{date.today().isoformat()}-{lang}"
    stem = stem[:-5] if stem.endswith(".html") else stem
    write_html(selection.items, f"{stem}.html", f"{config.category} · {config.location} · {date.today().isoformat()}")
    write_csv(selection.items, f"{stem}.csv")
    print(f"{len(selection.items)} leads ready -> {stem}.html (open on your phone) and {stem}.csv")
    if selection.skipped_no_mobile:
        print(f"Skipped {len(selection.skipped_no_mobile)} with no WhatsApp-able mobile number (landline or missing).")
    if mark:
        n = mark_contacted([i.place_id for i in selection.items], settings.follow_up_days)
        print(f"Marked {n} leads as 'contacted' with a follow-up in {settings.follow_up_days} days.")
    else:
        print("Tip: add --mark-contacted once you've sent them, so they aren't picked again.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Local-business lead-generation scraper")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="Scrape leads per sources.yaml")
    run_parser.add_argument(
        "--config", default="config/sources.yaml", help="Path to sources.yaml"
    )
    run_parser.add_argument(
        "--force-rescrape",
        action="store_true",
        help="Re-scrape all sub-areas even if already scraped before",
    )

    enrich_parser = subparsers.add_parser(
        "enrich", help="Enrich no_digital_presence leads via directory scrape"
    )
    enrich_parser.add_argument(
        "--config", default="config/sources.yaml", help="Path to sources.yaml"
    )

    export_parser = subparsers.add_parser("export", help="Export leads table to CSV")
    export_parser.add_argument(
        "--output", default="leads.csv", help="Path to output CSV file"
    )

    outreach_parser = subparsers.add_parser(
        "outreach",
        help="Build personalised demo links + one-tap WhatsApp messages (you send them)",
    )
    outreach_parser.add_argument("--config", required=True, help="Vertical config with outreach.demo set")
    outreach_parser.add_argument("--lang", default="en", help="Message language key from config/outreach.yaml (en, mr)")
    outreach_parser.add_argument("--limit", type=int, default=None, help="How many leads (default from outreach.yaml)")
    outreach_parser.add_argument("--segment", default=None, help="Only this segment_tag, e.g. no_digital_presence")
    outreach_parser.add_argument("--output", default=None, help="Output path without extension")
    outreach_parser.add_argument(
        "--mark-contacted",
        action="store_true",
        help="Set these leads to status=contacted with a follow-up date",
    )

    publish_parser = subparsers.add_parser("publish", help="Update the online leads page now")
    publish_parser.add_argument(
        "--force", action="store_true", help="Upload even if nothing changed since the last time"
    )

    args = parser.parse_args()

    if args.command == "run":
        run(args.config, force_rescrape=args.force_rescrape)
    elif args.command == "enrich":
        enrich(args.config)
    elif args.command == "export":
        export(args.output)
    elif args.command == "publish":
        publish(args.force)
    elif args.command == "outreach":
        outreach(args.config, args.lang, args.limit, args.segment, args.output, args.mark_contacted)


if __name__ == "__main__":
    main()
