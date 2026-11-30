"""
SpaceDebris Data Fetcher
========================
CelesTrak에서 GP 궤도 데이터 + SATCAT 메타데이터를 수집합니다.
매주 자동 실행(GitHub Actions) 및 수동 실행을 지원합니다.

사용법:
  python scripts/fetch-data.py

필요 패키지:
  pip install requests
"""

import json
import csv
import io
import os
import time
from datetime import datetime, timezone, timedelta

import requests

# CelesTrak API endpoints
BASE_GP = "https://celestrak.org/NORAD/elements/gp.php"
BASE_SATCAT = "https://celestrak.org/pub/satcat.csv"

# Output directory
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(os.path.dirname(SCRIPT_DIR), "data")

# Primary GP groups
ACTIVE_GROUPS = [
    "active",
    "stations",
]

# Major historical debris clouds & special non-active groups
DEBRIS_GROUPS = [
    "cosmos-2251-debris",
    "fengyun-1c-debris",
    "iridium-33-debris",
    "cosmos-1408-debris",
]

# Iconic high-risk defunct satellites & massive rocket bodies for real-time GP scenario accuracy
SPECIAL_SCENARIO_CATNRS = [
    27386,  # ENVISAT (8.2t ESA mega-debris in 765km SSO)
    22220,  # SL-16 R/B (9t Zenit-2 upper stage in 840km)
    26824,  # INTELSAT 901 (GEO / MEV-1 serviced belt)
    20580,  # HUBBLE SPACE TELESCOPE (11t LEO)
    48274,  # CSS TIANHE (Chinese Space Station)
    23704,  # SL-16 R/B (9t Zenit-2 in 850km SSO hotspot)
    25400,  # SL-16 R/B (9t Zenit-2 in 815km)
    33591,  # NOAA 19 (decommissioned weather sat in 850km SSO)
    28654,  # NOAA 18 (decommissioned weather sat in 850km SSO)
    25338,  # NOAA 15 (1998 weather sat in 810km SSO)
    16613,  # SPOT 1 (defunct 1.8t French EO sat in 820km SSO)
    22829,  # SPOT 3 (defunct 1.9t French EO sat in 820km SSO)
]

DELAY_BETWEEN_REQUESTS = 3  # seconds - respect CelesTrak fair-use policy
HEADERS = {"User-Agent": "SpaceDebris-Simulator/2.0 (Educational Non-Commercial)"}


def ensure_data_dir():
    os.makedirs(DATA_DIR, exist_ok=True)
    print(f"[OK] Data directory: {DATA_DIR}")


def classify_rcs(raw_rcs):
    """Convert CelesTrak numeric RCS (m^2) into NASA/Space-Track tier + float."""
    s = (raw_rcs or "").strip()
    if not s:
        return "", None
    upper = s.upper()
    if upper in ("LARGE", "MEDIUM", "SMALL"):
        return upper, None
    try:
        val = float(s)
        if val <= 0:
            return "", None
        tier = "LARGE" if val >= 1.0 else ("MEDIUM" if val >= 0.1 else "SMALL")
        return tier, round(val, 4)
    except ValueError:
        return "", None


def fetch_gp_group(group_name):
    url = f"{BASE_GP}?GROUP={group_name}&FORMAT=json"
    print(f"[FETCH] GP group '{group_name}'")
    try:
        resp = requests.get(url, headers=HEADERS, timeout=120)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list):
            print(f"  -> {len(data)} GP records")
            return data
        print(f"  [WARN] Unexpected payload for {group_name}")
        return []
    except Exception as e:
        print(f"  [ERROR] Failed to fetch {group_name}: {e}")
        return []


def fetch_gp_catnr(catnr):
    url = f"{BASE_GP}?CATNR={catnr}&FORMAT=json"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=45)
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, list) and len(data) > 0:
            return data[0]
        return None
    except Exception as e:
        print(f"  [WARN] CATNR {catnr} fetch skipped: {e}")
        return None


def dedupe_gp(records):
    by_id = {}
    for obj in records:
        nid = obj.get("NORAD_CAT_ID")
        if nid is not None:
            by_id[int(nid)] = obj
    return list(by_id.values())


def fetch_satcat():
    """Fetch SATCAT catalog from CelesTrak and export both full and Earth-in-orbit JSON."""
    print(f"[FETCH] SATCAT from {BASE_SATCAT}")

    try:
        resp = requests.get(BASE_SATCAT, headers=HEADERS, timeout=180)
        resp.raise_for_status()

        reader = csv.DictReader(io.StringIO(resp.text))
        satcat = {}
        satcat_orbit = {}
        rcs_populated = 0
        non_earth_skipped = 0

        for row in reader:
            norad_id = row.get("NORAD_CAT_ID", "").strip()
            if not norad_id:
                continue

            # CelesTrak CSV uses numeric "RCS" column (m^2), fallback to RCS_SIZE if ever present
            raw_rcs = row.get("RCS") or row.get("RCS_SIZE") or ""
            rcs_tier, rcs_m2 = classify_rcs(raw_rcs)
            if rcs_tier:
                rcs_populated += 1

            decay_date = row.get("DECAY_DATE", "").strip()
            orbit_center = row.get("ORBIT_CENTER", "").strip() or "EA"
            orbit_type = row.get("ORBIT_TYPE", "").strip() or "ORB"
            period = row.get("PERIOD", "").strip()

            entry = {
                "name": row.get("OBJECT_NAME", "").strip(),
                "id": row.get("OBJECT_ID", "").strip(),
                "type": row.get("OBJECT_TYPE", "").strip(),
                "ops": row.get("OPS_STATUS_CODE", "").strip(),
                "owner": row.get("OWNER", "").strip(),
                "launchDate": row.get("LAUNCH_DATE", "").strip(),
                "launchSite": row.get("LAUNCH_SITE", "").strip(),
                "decayDate": decay_date,
                "period": period,
                "incl": row.get("INCLINATION", "").strip(),
                "apo": row.get("APOGEE", "").strip(),
                "peri": row.get("PERIGEE", "").strip(),
                "rcs": rcs_tier,
                "orbitCenter": orbit_center,
                "orbitType": orbit_type,
            }
            if rcs_m2 is not None:
                entry["rcsM2"] = rcs_m2

            satcat[norad_id] = entry

            # Only genuine Earth-orbiting objects belong in satcat-orbit.json
            if not decay_date:
                if orbit_center == "EA" and orbit_type == "ORB":
                    satcat_orbit[norad_id] = entry
                else:
                    non_earth_skipped += 1

        output_path = os.path.join(DATA_DIR, "satcat.json")
        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(satcat, f, separators=(",", ":"))

        orbit_path = os.path.join(DATA_DIR, "satcat-orbit.json")
        with open(orbit_path, "w", encoding="utf-8") as f:
            json.dump(satcat_orbit, f, separators=(",", ":"))

        print(f"  -> {len(satcat)} total SATCAT -> satcat.json ({os.path.getsize(output_path) / 1024:.1f} KB)")
        print(f"  -> {len(satcat_orbit)} Earth-orbit objects -> satcat-orbit.json ({os.path.getsize(orbit_path) / 1024:.1f} KB)")
        print(f"  -> RCS classified: {rcs_populated:,} objects | Non-Earth/non-orbit excluded: {non_earth_skipped:,}")
        return satcat, satcat_orbit

    except Exception as e:
        print(f"  [ERROR] Failed to fetch SATCAT: {e}")
        return {}, {}


def generate_metadata(active_count, debris_count, special_count, satcat, satcat_orbit):
    type_counts = {"PAY": 0, "R/B": 0, "DEB": 0, "UNK": 0}
    for obj in satcat.values():
        t = obj.get("type", "UNK")
        if t in type_counts:
            type_counts[t] += 1

    now_dt = datetime.now(timezone.utc)
    next_dt = now_dt + timedelta(days=7)

    metadata = {
        "lastUpdated": now_dt.isoformat(),
        "nextScheduledUpdate": next_dt.strftime("%Y-%m-%d"),
        "updateFrequency": "weekly",
        "sources": {
            "celestrak_gp": BASE_GP,
            "celestrak_satcat": BASE_SATCAT,
        },
        "objectCounts": {
            "activeSatellites": active_count,
            "debris": debris_count,
            "specialTargets": special_count,
            "inOrbitEarth": len(satcat_orbit),
            "satcatTotal": len(satcat),
            "satcatPayloads": type_counts["PAY"],
            "satcatRocketBodies": type_counts["R/B"],
            "satcatDebris": type_counts["DEB"],
        },
    }

    output_path = os.path.join(DATA_DIR, "metadata.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2)

    print("[META] metadata.json written")
    print(f"  Last updated: {metadata['lastUpdated']} (next: {metadata['nextScheduledUpdate']})")
    print(f"  Active GP: {active_count:,} | Debris/Special GP: {debris_count:,} | Earth in-orbit SATCAT: {len(satcat_orbit):,}")


def main():
    print("=" * 60)
    print("SpaceDebris Data Fetcher v2 (Weekly + RCS + Earth-Orbit Filter)")
    print("=" * 60)

    ensure_data_dir()

    # 1. Fetch active GP groups
    active_records = []
    for grp in ACTIVE_GROUPS:
        active_records.extend(fetch_gp_group(grp))
        time.sleep(DELAY_BETWEEN_REQUESTS)
    active_records = dedupe_gp(active_records)

    active_path = os.path.join(DATA_DIR, "gp-active.json")
    with open(active_path, "w", encoding="utf-8") as f:
        json.dump(active_records, f, separators=(",", ":"))
    print(f"[SAVE] {len(active_records):,} active GP -> gp-active.json ({os.path.getsize(active_path) / 1024:.1f} KB)")

    # 2. Fetch debris clouds + iconic defunct mega-debris / rocket bodies
    debris_records = []
    for grp in DEBRIS_GROUPS:
        debris_records.extend(fetch_gp_group(grp))
        time.sleep(DELAY_BETWEEN_REQUESTS)

    special_found = 0
    print(f"[FETCH] {len(SPECIAL_SCENARIO_CATNRS)} iconic high-risk targets (CATNR)...")
    for catnr in SPECIAL_SCENARIO_CATNRS:
        rec = fetch_gp_catnr(catnr)
        if rec:
            debris_records.append(rec)
            special_found += 1
        time.sleep(1.2)
    print(f"  -> {special_found}/{len(SPECIAL_SCENARIO_CATNRS)} special targets fetched with real GP")

    debris_records = dedupe_gp(debris_records)
    debris_path = os.path.join(DATA_DIR, "gp-debris.json")
    with open(debris_path, "w", encoding="utf-8") as f:
        json.dump(debris_records, f, separators=(",", ":"))
    print(f"[SAVE] {len(debris_records):,} debris/special GP -> gp-debris.json ({os.path.getsize(debris_path) / 1024:.1f} KB)")

    # 3. Fetch SATCAT (with real numeric RCS & Earth-orbit filter)
    time.sleep(DELAY_BETWEEN_REQUESTS)
    satcat, satcat_orbit = fetch_satcat()

    # 4. Write metadata
    generate_metadata(len(active_records), len(debris_records), special_found, satcat, satcat_orbit)

    print("=" * 60)
    print("Data fetch complete!")
    print("=" * 60)


if __name__ == "__main__":
    main()
