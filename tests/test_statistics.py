"""Unit tests for the billing-month Recorder statistics."""

import sys
import types
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# Windows installations without tzdata have no IANA database; HA always runs
# with Asia/Shanghai = UTC+8 for this integration.
BILLING_ZONE = timezone(timedelta(hours=8))
_zoneinfo = types.ModuleType("zoneinfo")
_zoneinfo.ZoneInfo = lambda key: BILLING_ZONE
sys.modules["zoneinfo"] = _zoneinfo


class StatisticData:
    def __init__(self, start, state, sum):
        self.start = start
        self.state = state
        self.sum = sum

    def __repr__(self):
        return f"StatisticData({self.start.isoformat()}, {self.state}, {self.sum})"


def _fake_module(name, **attrs):
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module
    return module


def _load_modules():
    for name in (
        "homeassistant",
        "homeassistant.components",
        "homeassistant.components.recorder",
        "homeassistant.helpers",
    ):
        _fake_module(name)
    _fake_module(
        "homeassistant.components.recorder.models",
        StatisticData=StatisticData,
        StatisticMeanType=types.SimpleNamespace(NONE="none"),
        StatisticMetaData=object,
    )
    _fake_module(
        "homeassistant.components.recorder.statistics",
        async_add_external_statistics=lambda *args, **kwargs: None,
    )
    _fake_module(
        "homeassistant.const",
        UnitOfVolume=types.SimpleNamespace(CUBIC_METERS="m³"),
    )
    _fake_module("homeassistant.core", HomeAssistant=object)
    _fake_module("homeassistant.helpers.storage", Store=object)
    _fake_module(
        "aiohttp",
        ClientError=type("ClientError", (Exception,), {}),
        ClientSession=object,
        ClientTimeout=lambda **kwargs: None,
    )
    for name in (
        "cryptography",
        "cryptography.hazmat",
        "cryptography.hazmat.primitives",
    ):
        _fake_module(name)
    padding = _fake_module("cryptography.hazmat.primitives.padding", PKCS7=object)
    serialization = _fake_module(
        "cryptography.hazmat.primitives.serialization",
        Encoding=object,
        PublicFormat=object,
    )
    rsa_padding = _fake_module(
        "cryptography.hazmat.primitives.asymmetric.padding", PKCS1v15=object
    )
    rsa = _fake_module(
        "cryptography.hazmat.primitives.asymmetric.rsa",
        RSAPrivateKey=object,
        RSAPublicKey=object,
    )
    asymmetric = _fake_module(
        "cryptography.hazmat.primitives.asymmetric",
        padding=rsa_padding,
        rsa=rsa,
    )
    algorithms = _fake_module(
        "cryptography.hazmat.primitives.ciphers.algorithms", AES=object
    )
    modes = _fake_module("cryptography.hazmat.primitives.ciphers.modes", ECB=object)
    _fake_module(
        "cryptography.hazmat.primitives.ciphers",
        Cipher=object,
        algorithms=algorithms,
        modes=modes,
    )
    sys.modules["cryptography.hazmat.primitives"].padding = padding
    sys.modules["cryptography.hazmat.primitives"].serialization = serialization
    sys.modules["cryptography.hazmat.primitives"].asymmetric = asymmetric
    package_dir = Path(__file__).resolve().parents[1] / "custom_components" / "cdgas"
    package = _fake_module("cdgas")
    package.__path__ = [str(package_dir)]
    from cdgas import api, statistics

    return api, statistics


API, STATISTICS = _load_modules()


class BillingStatisticsTest(unittest.TestCase):
    def test_bill_parses_charge_date(self):
        row = {
            "id": "1000003642984715",
            "ym": "202612",
            "gasAmount": "65",
            "payableGasFee": 141.7,
            "arreasAll": 0.0,
            "settleFlag": "1",
            "chargeDate": "20261220",
        }
        bill = API._bill(row)
        self.assertEqual(bill.month, "2026-12")
        self.assertEqual(bill.charge_date, "2026-12-20")
        self.assertEqual(bill.usage_m3, 65.0)
        self.assertEqual(bill.charge_cny, 141.7)

    def test_current_month_settled_bill_is_included(self):
        now = datetime(2026, 12, 28, 21, 0, tzinfo=BILLING_ZONE)
        months = {"2026-10": 13.0, "2026-12": 65.0}
        charges = {"2026-10": date(2026, 10, 20), "2026-12": date(2026, 12, 20)}
        rows = STATISTICS._monthly_statistics(months, charges, now)
        actual = [(row.start, row.state, row.sum) for row in rows]
        self.assertIn(
            (datetime(2026, 12, 20, tzinfo=BILLING_ZONE), 65.0, 78.0), actual
        )
        self.assertEqual(rows[-1].sum, 78.0)
        starts = [row.start for row in rows]
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(set(starts)), len(starts))

    def test_missing_charge_date_falls_back_to_month_end(self):
        now = datetime(2026, 12, 28, 21, 0, tzinfo=BILLING_ZONE)
        rows = STATISTICS._monthly_statistics({"2026-10": 13.0}, {}, now)
        self.assertIn(
            datetime(2026, 10, 31, tzinfo=BILLING_ZONE), [row.start for row in rows]
        )
        self.assertEqual(rows[-1].sum, 13.0)

    def test_future_charge_date_is_clamped_and_inserts_stay_sorted(self):
        now = datetime(2026, 12, 28, 21, 0, tzinfo=BILLING_ZONE)
        months = {"2026-10": 13.0, "2026-12": 65.0}
        charges = {"2026-10": date(2026, 10, 20), "2026-12": date(2026, 12, 31)}
        rows = STATISTICS._monthly_statistics(months, charges, now)
        starts = [row.start for row in rows]
        self.assertLessEqual(starts[-1], now)
        self.assertEqual(starts, sorted(starts))
        self.assertEqual(len(set(starts)), len(starts))
        self.assertEqual(rows[-1].sum, 78.0)

    def test_charge_date_resolution_uses_latest_reading(self):
        bills = [
            API.Bill("2026-12", 30.0, 65.4, 0.0, "settled", "2026-12-10"),
            API.Bill("2026-12", 35.0, 76.3, 0.0, "settled", "2026-12-20"),
        ]
        self.assertEqual(STATISTICS._charge_date("2026-12", bills), date(2026, 12, 20))
        self.assertEqual(
            STATISTICS._charge_date("2026-10", [API.Bill("2026-10", 1, 2, 0, "settled")]),
            date(2026, 10, 31),
        )


if __name__ == "__main__":
    unittest.main()
