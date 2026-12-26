"""Federal Grants and RFP Feed.

Pulls live US federal grant opportunities from the free, public Grants.gov
search API (no API key required), enriches each hit with the public
opportunity detail endpoint, and writes normalized records to the dataset.

Runs on the Apify platform (pay-per-event charging) and locally without an
Apify token. When the Apify SDK is unavailable, a plain local fallback writes
the same output files under ./storage and ./sample_output.json.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import requests

SEARCH_URL = "https://api.grants.gov/v1/api/search2"
DETAIL_URL = "https://api.grants.gov/v1/api/fetchOpportunity"
DETAIL_PAGE = "https://www.grants.gov/search-results-detail/{id}"
USER_AGENT = "MawliiDigital-FederalGrantsFeed/1.0 (+https://mawlii.com; contact: contact@mawlii.com)"

EVENT_RESULT = "grant-result"
EVENT_START = "apify-actor-start"

VALID_STATUSES = ("posted", "forecasted", "closed", "archived")
PAGE_SIZE = 100
MAX_ITEMS_CAP = 5000
DETAIL_WORKERS = 6

MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


# ---------------------------------------------------------------------------
# HTTP helpers
# ---------------------------------------------------------------------------

def make_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({
        "User-Agent": USER_AGENT,
        "Accept": "application/json",
        "Content-Type": "application/json",
    })
    return s


def post_json(session: requests.Session, url: str, payload: dict, retries: int = 4, timeout: int = 40) -> dict:
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            resp = session.post(url, json=payload, timeout=timeout)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict) and data.get("errorcode", 0) not in (0, None):
                    raise RuntimeError(f"Grants.gov error {data.get('errorcode')}: {data.get('msg')}")
                return data
            if resp.status_code in (429, 500, 502, 503, 504):
                last_err = RuntimeError(f"HTTP {resp.status_code} from {url}")
            else:
                resp.raise_for_status()
        except (requests.RequestException, ValueError) as exc:
            last_err = exc
        time.sleep(min(2 ** attempt, 8))
    raise RuntimeError(f"Request failed after {retries} attempts: {last_err}")


# ---------------------------------------------------------------------------
# Normalization helpers
# ---------------------------------------------------------------------------

def parse_date(value: Any) -> str | None:
    """Return YYYY-MM-DD or None. Handles MM/DD/YYYY and 'Apr 03, 2026 12:00:00 AM EDT'."""
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    m = re.match(r"^(\d{1,2})/(\d{1,2})/(\d{4})", text)
    if m:
        try:
            return date(int(m.group(3)), int(m.group(1)), int(m.group(2))).isoformat()
        except ValueError:
            return None
    m = re.match(r"^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),\s*(\d{4})", text)
    if m and m.group(1).lower() in MONTHS:
        try:
            return date(int(m.group(3)), MONTHS[m.group(1).lower()], int(m.group(2))).isoformat()
        except ValueError:
            return None
    m = re.match(r"^(\d{4})-(\d{2})-(\d{2})", text)
    if m:
        return m.group(0)
    return None


def parse_money(value: Any) -> int | float | None:
    """Grants.gov uses '0', 'none', '' or missing for unspecified amounts."""
    if value is None:
        return None
    text = str(value).strip().replace(",", "").replace("$", "")
    if not text or text.lower() in ("none", "null", "n/a"):
        return None
    try:
        num = float(text)
    except ValueError:
        return None
    if num == 0:
        return None
    return int(num) if num.is_integer() else num


def clean_text(value: Any, limit: int | None = None) -> str | None:
    if value is None:
        return None
    text = re.sub(r"<[^>]+>", " ", str(value))
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&").replace("&quot;", '"')
            .replace("&#39;", "'").replace("&lt;", "<").replace("&gt;", ">"))
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return None
    if limit and len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def names(items: Any) -> list[str]:
    out: list[str] = []
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                label = clean_text(it.get("description") or it.get("programTitle"))
                if label and label not in out:
                    out.append(label)
            elif isinstance(it, str) and it.strip():
                out.append(it.strip())
    return out


def normalize_statuses(raw: Any) -> list[str]:
    if raw is None or raw == "":
        return ["posted", "forecasted"]
    if isinstance(raw, str):
        parts = re.split(r"[|,\s]+", raw)
    elif isinstance(raw, list):
        parts = [str(p) for p in raw]
    else:
        parts = [str(raw)]
    out: list[str] = []
    for p in parts:
        p = p.strip().lower()
        if not p:
            continue
        if p in ("all", "both", "posted+forecasted"):
            for s in ("posted", "forecasted"):
                if s not in out:
                    out.append(s)
            continue
        if p not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{p}'. Use one of: {', '.join(VALID_STATUSES)}.")
        if p not in out:
            out.append(p)
    return out or ["posted", "forecasted"]


def agency_param(agency: str) -> tuple[str, str | None]:
    """Return (server_side_agencies_param, client_side_name_filter).

    Grants.gov matches exact agency codes; a trailing * matches a department
    and its sub-agencies (for example HHS*). Plain names are filtered locally.
    """
    a = agency.strip()
    if not a:
        return "", None
    if " " not in a and re.fullmatch(r"[A-Za-z0-9\-\*\|\.]+", a) and re.search(r"[A-Z]", a):
        codes = []
        for code in a.upper().split("|"):
            code = code.strip()
            if not code:
                continue
            if "*" not in code:
                # Grants.gov matches exact codes only; a trailing * matches the
                # agency and all of its sub-agencies (HHS-CDC* includes HHS-CDC-OPHPR).
                code += "*"
            codes.append(code)
        return "|".join(codes), None
    return "", a.lower()


# ---------------------------------------------------------------------------
# Fetch and normalize
# ---------------------------------------------------------------------------

def search_hits(session: requests.Session, keyword: str, statuses: list[str], agencies: str,
                cutoff: date | None, max_items: int, log) -> list[dict]:
    hits: list[dict] = []
    seen: set[str] = set()
    start = 0
    while len(hits) < max_items:
        payload = {
            "rows": PAGE_SIZE,
            "startRecordNum": start,
            "keyword": keyword or "",
            "oppStatuses": "|".join(statuses),
            "agencies": agencies,
            "sortBy": "openDate|desc",
        }
        data = post_json(session, SEARCH_URL, payload).get("data") or {}
        page = data.get("oppHits") or []
        total = int(data.get("hitCount") or 0)
        if start == 0:
            log(f"Grants.gov reports {total} matching opportunities before local filters.")
        if not page:
            break
        stop = False
        for hit in page:
            hid = str(hit.get("id") or "")
            if not hid or hid in seen:
                continue
            if cutoff is not None:
                opened = parse_date(hit.get("openDate"))
                if opened and date.fromisoformat(opened) < cutoff:
                    # Results are sorted newest first, so everything after is older.
                    stop = True
                    break
            seen.add(hid)
            hits.append(hit)
            if len(hits) >= max_items:
                break
        if stop:
            break
        start += len(page)
        if start >= total:
            break
    return hits


def fetch_detail(session: requests.Session, opp_id: str) -> dict | None:
    try:
        data = post_json(session, DETAIL_URL, {"opportunityId": int(opp_id)}, retries=3)
        return data.get("data") or None
    except Exception:
        return None


def build_record(hit: dict, detail: dict | None, include_description: bool) -> dict:
    opp_id = str(hit.get("id") or "")
    status = (hit.get("oppStatus") or "").lower() or None
    detail = detail or {}
    body = detail.get("synopsis") or detail.get("forecast") or {}
    is_forecast = bool(detail.get("forecast")) and not detail.get("synopsis")

    posted = parse_date(body.get("postingDate")) or parse_date(hit.get("openDate"))
    if is_forecast or status == "forecasted":
        close = parse_date(body.get("estApplicationResponseDate")) or parse_date(hit.get("closeDate"))
    else:
        close = parse_date(body.get("responseDate")) or parse_date(hit.get("closeDate"))

    categories = names(body.get("fundingActivityCategories"))
    if not categories and detail.get("opportunityCategory"):
        cat = detail["opportunityCategory"]
        label = clean_text(cat.get("description")) if isinstance(cat, dict) else clean_text(cat)
        categories = [label] if label else []

    instruments = names(body.get("fundingInstruments"))
    top_agency = detail.get("topAgencyDetails") or {}
    cfdas = detail.get("cfdas") or []
    aln = [str(c.get("cfdaNumber")) for c in cfdas if isinstance(c, dict) and c.get("cfdaNumber")] \
        or [str(x) for x in (hit.get("cfdaList") or [])]

    record = {
        "opportunity_id": opp_id,
        "opportunity_number": clean_text(hit.get("number") or detail.get("opportunityNumber")),
        "title": clean_text(hit.get("title") or detail.get("opportunityTitle")),
        "agency": clean_text(hit.get("agency") or (body.get("agencyDetails") or {}).get("agencyName") if isinstance(body.get("agencyDetails") or {}, dict) else hit.get("agency")),
        "agency_code": clean_text(body.get("agencyCode") or hit.get("agencyCode")),
        "top_agency": clean_text(top_agency.get("agencyName")) if isinstance(top_agency, dict) else None,
        "category": ", ".join(categories) if categories else None,
        "categories": categories,
        "status": status,
        "document_type": clean_text(hit.get("docType") or detail.get("docType")),
        "posted_date": posted,
        "close_date": close,
        "estimated_synopsis_post_date": parse_date(body.get("estSynopsisPostingDate")) if (is_forecast or status == "forecasted") else None,
        "archive_date": parse_date(body.get("archiveDate")),
        "award_ceiling": parse_money(body.get("awardCeiling")),
        "award_floor": parse_money(body.get("awardFloor")),
        "estimated_total_funding": parse_money(body.get("estimatedFunding")),
        "expected_awards": int(body["numberOfAwards"]) if str(body.get("numberOfAwards") or "").isdigit() else None,
        "funding_instrument": ", ".join(instruments) if instruments else None,
        "assistance_listing_numbers": aln,
        "cost_sharing_required": body.get("costSharing") if isinstance(body.get("costSharing"), bool) else None,
        "eligible_applicants": names(body.get("applicantTypes")),
        "url": DETAIL_PAGE.format(id=opp_id),
        "source": "Grants.gov",
        "detail_enriched": bool(detail),
        "scraped_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    if include_description:
        record["description"] = clean_text(body.get("synopsisDesc") or body.get("forecastDesc"), limit=4000)
    return record


def run_feed(inp: dict, log) -> tuple[list[dict], dict]:
    keyword = str(inp.get("keyword") or "").strip()
    agency = str(inp.get("agency") or "").strip()
    statuses = normalize_statuses(inp.get("status"))
    try:
        max_items = int(inp.get("maxItems") or 25)
    except (TypeError, ValueError):
        raise ValueError("maxItems must be an integer.")
    max_items = max(1, min(max_items, MAX_ITEMS_CAP))
    within = inp.get("postedWithinDays")
    cutoff = None
    if within not in (None, "", 0, "0"):
        try:
            days = int(within)
        except (TypeError, ValueError):
            raise ValueError("postedWithinDays must be an integer.")
        if days < 1:
            raise ValueError("postedWithinDays must be at least 1.")
        cutoff = datetime.now(timezone.utc).date() - timedelta(days=days)
    include_description = bool(inp.get("includeDescription", True))
    enrich = bool(inp.get("enrichDetails", True))

    server_agencies, name_filter = agency_param(agency)
    session = make_session()

    # When filtering locally by agency name, over-fetch candidates.
    candidate_cap = max_items if not name_filter else min(MAX_ITEMS_CAP, max(max_items * 10, 200))
    hits = search_hits(session, keyword, statuses, server_agencies, cutoff, candidate_cap, log)

    details: dict[str, dict | None] = {}
    if enrich and hits:
        with ThreadPoolExecutor(max_workers=DETAIL_WORKERS) as pool:
            ids = [str(h.get("id")) for h in hits]
            for hid, det in zip(ids, pool.map(lambda i: fetch_detail(session, i), ids)):
                details[hid] = det

    records: list[dict] = []
    for h in hits:
        rec = build_record(h, details.get(str(h.get("id"))), include_description)
        if name_filter:
            hay = " ".join(str(rec.get(k) or "") for k in ("agency", "agency_code", "top_agency")).lower()
            if name_filter not in hay:
                continue
        if cutoff is not None and rec["posted_date"] and date.fromisoformat(rec["posted_date"]) < cutoff:
            continue
        if rec["status"] and rec["status"] not in statuses:
            continue
        records.append(rec)
        if len(records) >= max_items:
            break

    summary = {
        "keyword": keyword or None,
        "agency": agency or None,
        "status": statuses,
        "maxItems": max_items,
        "postedWithinDays": int(within) if cutoff else None,
        "postedOnOrAfter": cutoff.isoformat() if cutoff else None,
        "records": len(records),
        "source_endpoint": SEARCH_URL,
        "finished_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
    }
    return records, summary


# ---------------------------------------------------------------------------
# Runtime: Apify SDK with plain local fallback
# ---------------------------------------------------------------------------

def _read_local_input() -> dict:
    candidates = []
    if os.environ.get("ACTOR_INPUT_FILE"):
        candidates.append(Path(os.environ["ACTOR_INPUT_FILE"]))
    candidates.append(Path.cwd() / "storage" / "key_value_stores" / "default" / "INPUT.json")
    candidates.append(Path.cwd() / "INPUT.json")
    for p in candidates:
        if p.is_file():
            return json.loads(p.read_text(encoding="utf-8") or "{}")
    return {}


def _write_local_output(records: list[dict], summary: dict) -> None:
    ds = Path.cwd() / "storage" / "datasets" / "default"
    ds.mkdir(parents=True, exist_ok=True)
    for old in ds.glob("*.json"):
        if old.name != "__metadata__.json":
            old.unlink()
    for i, rec in enumerate(records, start=1):
        (ds / f"{i:09d}.json").write_text(json.dumps(rec, ensure_ascii=False, indent=2), encoding="utf-8")
    kv = Path.cwd() / "storage" / "key_value_stores" / "default"
    kv.mkdir(parents=True, exist_ok=True)
    (kv / "SUMMARY.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    (Path.cwd() / "sample_output.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


async def main() -> None:
    try:
        from apify import Actor
    except ImportError:
        Actor = None  # type: ignore

    if Actor is None:
        def log(msg: str) -> None:
            print(f"[local] {msg}", file=sys.stderr)
        inp = _read_local_input()
        records, summary = run_feed(inp, log)
        summary["charged_events"] = {EVENT_RESULT: 0, "note": "Local fallback mode: no charges."}
        _write_local_output(records, summary)
        log(f"Saved {len(records)} records.")
        return

    async with Actor:
        log = Actor.log.info
        inp = await Actor.get_input() or {}
        on_platform = bool(os.environ.get("APIFY_IS_AT_HOME"))
        pricing = Actor.get_charging_manager().get_pricing_info()
        ppe = bool(getattr(pricing, "is_pay_per_event", False))

        if ppe:
            start = await Actor.charge(EVENT_START)
            if start.event_charge_limit_reached:
                Actor.log.warning("Charge limit reached at start. Exiting.")
                return

        try:
            records, summary = run_feed(inp, log)
        except ValueError as exc:
            await Actor.fail(status_message=str(exc))
            return

        charged = 0
        limit_reached = False
        saved = 0
        for rec in records:
            if ppe:
                res = await Actor.charge(EVENT_RESULT, count=1)
                if res.charged_count < 1:
                    limit_reached = True
                    Actor.log.info("User charge limit reached. Stopping before exceeding the budget.")
                    break
                charged += res.charged_count
            await Actor.push_data(rec)
            saved += 1

        summary["records"] = saved
        summary["pay_per_event_active"] = ppe
        summary["charged_events"] = {EVENT_RESULT: charged if ppe else 0}
        summary["charge_limit_reached"] = limit_reached
        summary["run_mode"] = "apify-platform" if on_platform else "local"
        if not ppe:
            summary["charging_note"] = "Pay-per-event pricing is not active for this run (normal for local runs). Records were saved without charges."
        await Actor.set_value("SUMMARY", summary)
        await Actor.set_value("OUTPUT", records)
        Path.cwd().joinpath("sample_output.json").write_text(
            json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
        log(f"Saved {saved} grant records. PPE active: {ppe}. Charged: {charged}.")
