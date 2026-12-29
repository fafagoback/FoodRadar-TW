"""Idempotent GA4 Admin API provisioner. Dry run by default. No stored credentials."""
import argparse
import json
import os
import re
from urllib.request import Request, urlopen
from urllib.parse import urlencode

BASE = "https://analyticsadmin.googleapis.com/v1beta/"
DIMENSIONS = {
    "product": "MONSTERPORT 產品",
    "panel": "功能分頁",
    "method": "定位方式",
    "status": "結果狀態",
    "error_reason": "安全錯誤代碼",
    "destination_type": "導流類型",
    "action_name": "行為分類",
    "source_category": "來源分類",
}
KEY_EVENTS = ("value_reached", "outbound_clicked")

def api(token, path, payload=None):
    req = Request(BASE + path, data=None if payload is None else json.dumps(payload).encode(),
                  headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"})
    with urlopen(req, timeout=30) as response:
        return json.load(response)

def all_rows(token, path, key):
    items, page = [], None
    while True:
        suffix = "?" + urlencode({"pageToken": page}) if page else ""
        result = api(token, path + suffix)
        items.extend(result.get(key, []))
        page = result.get("nextPageToken")
        if not page:
            return items

def plan(token, prop, measurement_id):
    root = f"properties/{prop}"
    streams = all_rows(token, root + "/dataStreams", "dataStreams")
    target = [s for s in streams if s.get("webStreamData", {}).get("measurementId") == measurement_id
              and s.get("webStreamData", {}).get("defaultUri", "").rstrip("/") == "https://discount.monsterport.com"]
    if len(target) != 1:
        raise ValueError("The selected GA4 property does not contain the verified FRT stream.")
    details = api(token, root)
    current_dims = {d.get("parameterName"): d for d in all_rows(token, root + "/customDimensions", "customDimensions")}
    current_keys = {e.get("eventName"): e for e in all_rows(token, root + "/keyEvents", "keyEvents")}
    actions = []
    for name, label in DIMENSIONS.items():
        if name in current_dims:
            if current_dims[name].get("scope") != "EVENT":
                raise ValueError("Existing custom dimension has different scope: " + name)
        else:
            actions.append((root + "/customDimensions", {"parameterName":name,"displayName":label,"scope":"EVENT","description":"MONSTERPORT low-cardinality analytics"}))
    for name in KEY_EVENTS:
        if name not in current_keys:
            actions.append((root + "/keyEvents", {"eventName":name,"countingMethod":"ONCE_PER_SESSION"}))
    return details.get("timeZone"), actions

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--property", default=os.getenv("GA4_PROPERTY_ID", ""))
    parser.add_argument("--measurement-id", default=os.getenv("GA4_MEASUREMENT_ID", ""))
    parser.add_argument("--apply",action="store_true",help="Apply only missing property-wide definitions and key events.")
    args=parser.parse_args()
    if not re.fullmatch(r"[0-9]+",args.property) or not re.fullmatch(r"G-[A-Z0-9]+",args.measurement_id):
        parser.error("Provide the exact property ID and verified FRT measurement ID.")
    token=os.getenv("GA4_ACCESS_TOKEN")
    if not token:
        parser.error("Provide GA4_ACCESS_TOKEN securely (OAuth analytics.edit); never commit it.")
    timezone, actions = plan(token,args.property,args.measurement_id)
    print(json.dumps({"timezone":timezone,"expected_timezone":"Asia/Taipei","mode":"apply" if args.apply else "plan","actions":actions},ensure_ascii=False,indent=2))
    if args.apply:
        if timezone != "Asia/Taipei":
            raise ValueError("Shared property timezone differs; review before changing property settings.")
        for path, body in actions:
            api(token,path,body)
        print("Verified definitions created; rerun dry run to confirm no pending actions.")
if __name__ == "__main__":
    main()
