"""Shared synthetic store/menu test fixtures for active FRT test suites."""
from decimal import Decimal
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from serving_state import apply_snapshot as apply_real_snapshot
from verified_prices import quote_from_native_item
from verified_weekly import update_verified_weekly

SIDS = [
    "ffffffff-ffff-4fff-8fff-ffffffffffff",
    "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb",
    "cccccccc-cccc-4ccc-8ccc-cccccccccccc",
]
PID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def document(sid, pids):
    return {
        "@type": "Restaurant",
        "@id": f"https://www.ubereats.com/tw/store/test/{sid}",
        "store_uuid": sid,
        "name": "測試餐廳",
        "isOpen": True,
        "openingHoursSpecification": [
            {
                "dayOfWeek": [
                    "Monday", "Tuesday", "Wednesday", "Thursday",
                    "Friday", "Saturday", "Sunday",
                ],
                "opens": "00:00",
                "closes": "00:00",
            }
        ],
        "address": {"streetAddress": "台北市測試路1號"},
        "hasMenu": {
            "hasMenuSection": [
                {
                    "name": "飯",
                    "hasMenuItem": [
                        {"identifier": pid, "name": "雞肉飯", "offers": {"price": 100}}
                        for pid in pids
                    ],
                }
            ]
        },
    }


def doc(sid, price, *, bogo=False):
    value = document(sid, [PID])
    item = value["hasMenu"]["hasMenuSection"][0]["hasMenuItem"][0]
    item["offers"]["price"] = price
    raw = {
        "uuid": PID,
        "title": item["name"],
        "price": price * 100,
        "catalogItemAnalyticsData": {"promoType": None},
    }
    if bogo:
        raw["catalogItemAnalyticsData"]["promoType"] = "BOGO"
        raw["itemPromotion"] = {
            "type": "buyXGetYItemPromotion",
            "buyXGetYItemPromotion": {"buyQuantity": 1, "getQuantity": 1},
        }
    item["verified_price"] = quote_from_native_item(raw)
    return value


def apply_snapshot(conn, docs, batch, *args, **kwargs):
    """Turn explicit synthetic inputs into actual native V2 fields."""
    for d in docs:
        for section in (d.get("hasMenu") or {}).get("hasMenuSection") or []:
            for item in section.get("hasMenuItem") or []:
                raw_price = (item.get("offers") or {}).get("price")
                try:
                    cents = int(Decimal(str(raw_price)) * 100)
                except (ValueError, TypeError, ArithmeticError):
                    cents = 0
                raw = {
                    "uuid": item.get("identifier"),
                    "title": item.get("name"),
                    "price": cents,
                    "catalogItemAnalyticsData": {"promoType": None},
                }
                if item.get("test_native_bogo"):
                    raw["catalogItemAnalyticsData"]["promoType"] = "BOGO"
                    raw["itemPromotion"] = {
                        "type": "buyXGetYItemPromotion",
                        "buyXGetYItemPromotion": {
                            "buyQuantity": item.get("test_buy_quantity", 1),
                            "getQuantity": item.get("test_free_quantity", 1),
                        },
                    }
                if item.get("test_native_direct_old_price") is not None:
                    old = item["test_native_direct_old_price"]
                    raw["catalogItemAnalyticsData"]["promoType"] = "DISCOUNTED_ITEM"

                    def price_label(value, struck=False):
                        return {
                            "type": "text",
                            "text": {
                                "text": {"text": f"NT${value}"},
                                "predefinedDecorations": ["STRIKE_THROUGH"] if struck else None,
                            },
                        }

                    raw["itemThumbnailElements"] = [
                        {
                            "payload": {
                                "labelPayload": {
                                    "label": {
                                        "richTextElements": [
                                            price_label(raw_price),
                                            price_label(old, True),
                                        ]
                                    }
                                }
                            }
                        }
                    ]
                if item.get("test_native_boga"):
                    raw["catalogItemAnalyticsData"]["promoType"] = "BOGA"
                    raw["itemPromotion"] = {
                        "type": "buyXGetYItemPromotion",
                        "buyXGetYItemPromotion": {"buyQuantity": 1, "getQuantity": 0},
                    }
                item["verified_price"] = quote_from_native_item(raw)
    result = apply_real_snapshot(conn, docs, batch, *args, **kwargs)
    update_verified_weekly(conn, batch)
    return result
