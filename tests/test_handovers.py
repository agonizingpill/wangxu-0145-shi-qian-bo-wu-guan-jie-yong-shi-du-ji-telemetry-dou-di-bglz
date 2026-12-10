"""两柜合订交接车：排程确定性、交柜边界认领、查询性能与并发幂等."""
import threading
import time
from datetime import datetime, timedelta, timezone

from domain import cabinets, handovers, humidity_features, loans
from runtime.errors import BusinessError
from runtime.storage import transaction
from tests.support import BusinessCase

CST = timezone(timedelta(hours=8))


def iso(moment):
    return datetime.fromtimestamp(moment / 1000, tz=CST).isoformat()


class HandoverTests(BusinessCase):
    kind = "loans"

    def setUp(self):
        super().setUp()
        source = self.payload
        cabinets.apply(self.conn, {
            "ref": "cabinet-silk", "room": "临江二厅", "material": "纺织",
            "floor_rh": 42, "ceil_rh": 60, "isolated": False,
        }, "operator")
        # loan-jade: 09:00 次日09:00；loan-silk: 10:00–12:00，重叠窗 10:00–12:00。
        self.second = {
            **source, "ref": "loan-silk", "cabinets": "cabinet-silk",
            "start": "2026-12-10T10:00:00+08:00", "stop": "2026-12-10T12:00:00+08:00",
        }
        loans.apply(self.conn, self.second, "operator")
        self.window_start = humidity_features.epoch("2026-12-10T10:00:00+08:00")
        self.window_end = humidity_features.epoch("2026-12-10T12:00:00+08:00")

    def _book(self, ref="trip-1", trip="early", first="loan-jade", second="loan-silk"):
        return handovers.book(self.conn, {
            "ref": ref, "first_loan": first, "second_loan": second, "trip": trip,
        }, "operator")

    def test_early_and_late_trips_land_on_whole_second_800ms_slots(self):
        early = self._book("trip-early", "early")
        self.assertEqual(early["handover_at"], self.window_start + 800)
        self.assertEqual(early["handover_at"] % 1000, 800)
        self.assertEqual((early["giver_loan"], early["receiver_loan"]), ("loan-jade", "loan-silk"))
        # 晚车：重叠窗内最后一个整秒后 800 毫秒（11:59:59.800）。
        late = handovers.book(
            self.conn,
            {"ref": "trip-late", "first_loan": "loan-silk", "second_loan": "loan-jade", "trip": "late"},
            "operator",
        )
        # 同一对借单只能有一趟车，第二次返回同一行而不是另派车次。
        self.assertEqual(late["ref"], "trip-early")
        self.assertEqual(late["handover_at"], early["handover_at"])

    def test_late_slot_picked_when_booked_first(self):
        late = self._book("trip-late", "late")
        self.assertEqual(late["handover_at"], self.window_end - 200)
        self.assertEqual(late["handover_at"] % 1000, 800)
        self.assertTrue(self.window_start < late["handover_at"] < self.window_end)

    def test_either_loan_slip_claims_the_same_trip(self):
        booked = self._book()
        via_giver = handovers.inspect(self.conn, {"loan": "loan-jade"}, "viewer")
        via_receiver = handovers.inspect(self.conn, {"loan": "loan-silk"}, "viewer")
        self.assertEqual(via_giver["ref"], booked["ref"])
        self.assertEqual(via_receiver["ref"], booked["ref"])
        self.assertEqual(via_giver["handover_at"], via_receiver["handover_at"])
        self.assertEqual(via_giver["claimed_role"], "giver")
        self.assertEqual(via_receiver["claimed_role"], "receiver")

    def test_repeated_booking_is_idempotent_and_keeps_the_trip(self):
        first = self._book("trip-1", "early")
        again = handovers.book(self.conn, {
            "ref": "trip-1", "first_loan": "loan-silk", "second_loan": "loan-jade", "trip": "late",
        }, "operator")
        self.assertEqual(again["handover_at"], first["handover_at"])
        self.assertEqual(again["trip"], "early")
        rows = self.conn.execute("SELECT count(*) AS n FROM handover_trips").fetchone()
        self.assertEqual(rows["n"], 1)

    def test_reject_overlapping_loans_without_handover_and_accept_after_booking(self):
        self._silk_roster()
        # 11:00 落在两张借单的重叠窗（10:00–12:00）内，且晚于早车交柜时刻 10:00:00.800，
        # 因此对甲柜而言属于乙柜时段；先用晚车把交柜时刻推到 11:59:59.800 再登记。
        request = {
            "sample": "shared-moment", "roster": "preservation-jade",
            "cabinet": "cabinet-jade", "logger": "logger-09", "unit": "bp",
            "value": 5100, "observed_at": "2026-12-10T11:00:00+08:00",
        }
        with self.assertRaises(BusinessError) as failure:
            humidity_features.ingest(self.conn, request, "operator")
        self.assertEqual(failure.exception.code, "loan_mismatch")
        handovers.book(self.conn, {
            "ref": "trip-late", "first_loan": "loan-jade", "second_loan": "loan-silk", "trip": "late",
        }, "operator")
        recorded = humidity_features.ingest(self.conn, request, "operator")
        self.assertEqual(recorded["status"], "recorded")

    def test_reading_200ms_before_handover_stays_with_giver(self):
        handover_at = self._book()["handover_at"]
        before = handover_at - 200
        at = handover_at
        # 交柜前 200 毫秒：归甲柜（giver），乙柜在该时刻拒收。
        giver_reading = {
            "sample": "before-handover", "roster": "preservation-jade",
            "cabinet": "cabinet-jade", "logger": "logger-09", "unit": "bp",
            "value": 5000, "observed_at": iso(before),
        }
        self.assertEqual(humidity_features.ingest(self.conn, giver_reading, "operator")["status"], "recorded")
        receiver_schedule = self._silk_roster()
        receiver_reading = {
            "sample": "before-handover-rejected", "roster": receiver_schedule,
            "cabinet": "cabinet-silk", "logger": "logger-09", "unit": "bp",
            "value": 5000, "observed_at": iso(before),
        }
        with self.assertRaises(BusinessError) as failure:
            humidity_features.ingest(self.conn, receiver_reading, "operator")
        self.assertEqual(failure.exception.code, "loan_mismatch")
        # 交柜当刻起归乙柜，甲柜在边界当刻拒收。
        receiver_on_boundary = {**receiver_reading, "sample": "at-handover", "observed_at": iso(at)}
        self.assertEqual(
            humidity_features.ingest(self.conn, receiver_on_boundary, "operator")["status"], "recorded",
        )
        giver_on_boundary = {**giver_reading, "sample": "giver-at-handover", "observed_at": iso(at)}
        with self.assertRaises(BusinessError) as failure:
            humidity_features.ingest(self.conn, giver_on_boundary, "operator")
        self.assertEqual(failure.exception.code, "loan_mismatch")

    def _silk_roster(self):
        from domain import schemas
        schemas.apply(self.conn, {
            "ref": "contract-silk", "request_version": 2, "expiry_minutes": 30,
            "quorum": 1, "loans": "loan-silk",
        }, "operator")
        from domain import rosters
        rosters.apply(self.conn, {
            "ref": "preservation-silk", "reviewer": "丝织组", "alternate_rh": 50,
            "max_disagreement_bp": 450, "schemas": "contract-silk", "cabinets": "cabinet-silk",
        }, "operator")
        return "preservation-silk"

    def test_domain_guards(self):
        cases = [
            ({"ref": "t", "first_loan": "loan-jade", "second_loan": "loan-jade", "trip": "early"},
             "invalid_handover_pair"),
            ({"ref": "t", "first_loan": "loan-jade", "second_loan": "missing", "trip": "early"},
             "stale_reference"),
        ]
        for body, code in cases:
            with self.assertRaises(BusinessError) as failure:
                handovers.book(self.conn, body, "operator")
            self.assertEqual(failure.exception.code, code)
        # 不同湿度计的两张借单不能合订。
        from domain import loggers
        from domain.seed import samples
        loggers.apply(self.conn, {**samples()["loggers"], "ref": "logger-10", "serial": "RH-M-10"}, "operator")
        loans.apply(self.conn, {
            **self.second, "ref": "loan-other-logger", "loggers": "logger-10",
            "start": "2026-12-10T10:30:00+08:00", "stop": "2026-12-10T11:30:00+08:00",
        }, "operator")
        with self.assertRaises(BusinessError) as failure:
            handovers.book(self.conn, {
                "ref": "t", "first_loan": "loan-jade", "second_loan": "loan-other-logger", "trip": "early",
            }, "operator")
        self.assertEqual(failure.exception.code, "logger_mismatch")

    def test_no_slot_when_window_has_no_800ms_point(self):
        # 借用单边界按整秒存储：两张仅在单个整秒边界相接的借单，半开区间下重叠窗为空。
        cabinets.apply(self.conn, {
            "ref": "cabinet-touch", "room": "临江三厅", "material": "陶瓷",
            "floor_rh": 40, "ceil_rh": 60, "isolated": False,
        }, "operator")
        loans.apply(self.conn, {
            **self.second, "ref": "loan-tight", "cabinets": "cabinet-silk",
            "start": "2026-12-10T11:00:00+08:00", "stop": "2026-12-10T11:00:01+08:00",
        }, "operator")
        loans.apply(self.conn, {
            **self.second, "ref": "loan-touch", "cabinets": "cabinet-touch",
            "start": "2026-12-10T11:00:01+08:00", "stop": "2026-12-10T11:00:02+08:00",
        }, "operator")
        with self.assertRaises(BusinessError) as failure:
            handovers.book(self.conn, {
                "ref": "tight", "first_loan": "loan-tight", "second_loan": "loan-touch", "trip": "early",
            }, "operator")
        self.assertEqual(failure.exception.code, "non_overlapping_loans")

    def test_slot_guard_rejects_window_without_800ms_point(self):
        # 防御分支：亚秒级窗口内不存在任何整秒后 800 毫秒槽位。
        with self.assertRaises(BusinessError) as failure:
            handovers._slot_for("early", 1_000, 1_500)
        self.assertEqual(failure.exception.code, "no_handover_slot")
        with self.assertRaises(BusinessError) as failure:
            handovers._slot_for("late", 1_000, 1_500)
        self.assertEqual(failure.exception.code, "no_handover_slot")
        self.assertEqual(handovers._slot_for("early", 1_000, 2_000), 1_800)
        self.assertEqual(handovers._slot_for("late", 1_000, 2_000), 1_800)
        # 窗 1200–3000：最早槽位为 1800，最晚槽位为 2800。
        self.assertEqual(handovers._slot_for("early", 1_200, 3_000), 1_800)
        self.assertEqual(handovers._slot_for("late", 1_200, 3_000), 2_800)

    def test_thirty_two_trips_query_within_five_milliseconds(self):
        from domain import loggers
        from domain.seed import samples
        logger_payload = samples()["loggers"]
        base = humidity_features.epoch("2026-12-11T09:00:00+08:00")
        loan_refs = []
        # 32 台湿度计 × 每台两张借单 = 64 张借单、32 趟交接。
        for index in range(32):
            logger_ref = f"logger-{20 + index}"
            loggers.apply(self.conn, {**logger_payload, "ref": logger_ref, "serial": f"RH-M-{20 + index}"}, "operator")
            cabinet_a = f"cabinet-a-{index}"
            cabinet_b = f"cabinet-b-{index}"
            cabinets.apply(self.conn, {
                "ref": cabinet_a, "room": f"厅{index}甲", "material": "陶瓷",
                "floor_rh": 40, "ceil_rh": 60, "isolated": False,
            }, "operator")
            cabinets.apply(self.conn, {
                "ref": cabinet_b, "room": f"厅{index}乙", "material": "纸本",
                "floor_rh": 40, "ceil_rh": 60, "isolated": True,
            }, "operator")
            start_a = base + index * 7200_000
            loan_a = f"loan-a-{index}"
            loan_b = f"loan-b-{index}"
            loans.apply(self.conn, {
                "ref": loan_a, "caretaker": f"班组{index}甲", "cabinets": cabinet_a, "loggers": logger_ref,
                "start": iso(start_a), "stop": iso(start_a + 7200_000), "active": True,
            }, "operator")
            loans.apply(self.conn, {
                "ref": loan_b, "caretaker": f"班组{index}乙", "cabinets": cabinet_b, "loggers": logger_ref,
                "start": iso(start_a + 1800_000), "stop": iso(start_a + 5400_000), "active": True,
            }, "operator")
            handovers.book(self.conn, {
                "ref": f"trip-{index}", "first_loan": loan_a, "second_loan": loan_b, "trip": "early",
            }, "operator")
            loan_refs.extend((loan_a, loan_b))
        self.assertEqual(self.conn.execute("SELECT count(*) AS n FROM handover_trips").fetchone()["n"], 32)
        slow = []
        for loan_ref in loan_refs:
            began = time.perf_counter_ns()
            row = handovers.inspect(self.conn, {"loan": loan_ref}, "viewer")
            elapsed_ms = (time.perf_counter_ns() - began) / 1_000_000
            self.assertIn("handover_at", row)
            if elapsed_ms > 5:
                slow.append((loan_ref, elapsed_ms))
        # 至少 61/64 张借单在 5 毫秒内返回交柜时刻。
        self.assertGreaterEqual(64 - len(slow), 61, slow)


class ConcurrencyTests(BusinessCase):
    kind = "loans"

    def test_two_librarians_concurrent_booking_keeps_one_trip(self):
        cabinets.apply(self.conn, {
            "ref": "cabinet-silk", "room": "临江二厅", "material": "纺织",
            "floor_rh": 42, "ceil_rh": 60, "isolated": False,
        }, "operator")
        loans.apply(self.conn, {
            **self.payload, "ref": "loan-silk", "cabinets": "cabinet-silk",
            "start": "2026-12-10T10:00:00+08:00", "stop": "2026-12-10T12:00:00+08:00",
        }, "operator")
        self.conn.commit()
        outcomes = []
        errors = []

        def submit(swap):
            body = {
                "ref": "trip-concurrent", "trip": "early",
                "first_loan": "loan-silk" if swap else "loan-jade",
                "second_loan": "loan-jade" if swap else "loan-silk",
            }
            try:
                with transaction(self.path) as conn:
                    outcomes.append(dict(handovers.book(conn, body, "operator")))
            except BusinessError as error:
                errors.append(error.code)

        threads = [threading.Thread(target=submit, args=(swap,)) for swap in (False, True)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertFalse(errors)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual({row["ref"] for row in outcomes}, {"trip-concurrent"})
        self.assertEqual({row["handover_at"] for row in outcomes}, {outcomes[0]["handover_at"]})
        with transaction(self.path, write=False) as conn:
            self.assertEqual(conn.execute("SELECT count(*) AS n FROM handover_trips").fetchone()["n"], 1)
            giver = handovers.inspect(conn, {"loan": "loan-jade"}, "viewer")
            receiver = handovers.inspect(conn, {"loan": "loan-silk"}, "viewer")
            self.assertEqual(giver["ref"], receiver["ref"])
            self.assertEqual(giver["handover_at"], receiver["handover_at"])
