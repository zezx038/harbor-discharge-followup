"""Deadline engine tests. All dates are synthetic."""

import inspect
import unittest
from dataclasses import FrozenInstanceError, fields
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo

from followup.deadlines import Policy, calculate

UTC = UTC
CHICAGO = ZoneInfo("America/Chicago")
MONDAY = date(2027, 1, 4)
RECEIVED = datetime(2027, 1, 4, 12, 0, tzinfo=CHICAGO)


def run(discharge=MONDAY, received=RECEIVED, today=MONDAY, policy=None):
    return calculate(discharge, received, today, policy or Policy())


class NoOffset(tzinfo):
    """A tzinfo that gives no offset, so its datetimes are still naive."""

    def utcoffset(self, dt):
        return None

    def dst(self, dt):
        return None

    def tzname(self, dt):
        return None


class ContractTest(unittest.TestCase):
    def test_policy_defaults_and_reference(self):
        policy = Policy()
        self.assertEqual(policy.zone, "America/Chicago")
        self.assertEqual(policy.holidays, frozenset())
        self.assertEqual((policy.due_days, policy.target_days), (7, 2))
        self.assertEqual(
            policy.source_url,
            "https://www.cms.gov/medicare/payment/fee-schedules/"
            "physician-fee-schedule/advanced-primary-care-management-services",
        )
        self.assertEqual(policy.source_checked, date(2026, 12, 23))
        self.assertIn("demo assumptions", policy.assumptions)

    def test_signatures(self):
        self.assertEqual(
            list(inspect.signature(Policy).parameters),
            ["zone", "holidays", "due_days", "target_days"],
        )
        self.assertEqual(
            list(inspect.signature(calculate).parameters),
            ["discharge", "received", "today", "policy"],
        )

    def test_result_fields_and_types(self):
        result = run()
        names = [item.name for item in fields(result)]
        self.assertEqual(
            names,
            [
                "discharged",
                "due",
                "target",
                "last_working_day",
                "overdue",
                "notice_late",
                "target_missed",
            ],
        )
        for name in names[:4]:
            self.assertIs(type(getattr(result, name)), date)
        for name in names[4:]:
            self.assertIs(type(getattr(result, name)), bool)

    def test_policy_and_result_are_frozen(self):
        with self.assertRaises(FrozenInstanceError):
            Policy().due_days = 8
        with self.assertRaises(FrozenInstanceError):
            run().due = MONDAY


class DateRulesTest(unittest.TestCase):
    def test_monday_discharge(self):
        result = run()
        self.assertEqual(result.discharged, MONDAY)
        self.assertEqual(result.target, date(2027, 1, 6))
        self.assertEqual(result.due, date(2027, 1, 11))
        self.assertEqual(result.last_working_day, date(2027, 1, 11))
        self.assertFalse(result.overdue)
        self.assertFalse(result.notice_late)
        self.assertFalse(result.target_missed)

    def test_due_stays_on_sunday(self):
        result = run(discharge=date(2027, 1, 3))
        self.assertEqual(result.due, date(2027, 1, 10))
        self.assertEqual(result.last_working_day, date(2027, 1, 8))
        self.assertEqual(result.target, date(2027, 1, 5))

    def test_target_skips_weekend(self):
        self.assertEqual(run(discharge=date(2027, 1, 8)).target, date(2027, 1, 12))

    def test_holiday_moves_target_but_not_due(self):
        policy = Policy(holidays=frozenset({date(2027, 1, 5)}))
        result = run(policy=policy)
        self.assertEqual(result.target, date(2027, 1, 7))
        self.assertEqual(result.due, date(2027, 1, 11))

    def test_holidays_move_last_working_day_but_not_due(self):
        policy = Policy(holidays=frozenset({date(2027, 1, 8), date(2027, 1, 11)}))
        result = run(policy=policy)
        self.assertEqual(result.due, date(2027, 1, 11))
        self.assertEqual(result.last_working_day, date(2027, 1, 7))

    def test_weekend_holiday_is_not_counted_twice(self):
        policy = Policy(holidays=frozenset({date(2027, 1, 9)}))
        result = run(discharge=date(2027, 1, 8), policy=policy)
        self.assertEqual(result.target, date(2027, 1, 12))

    def test_custom_day_counts(self):
        result = run(policy=Policy(due_days=14, target_days=5))
        self.assertEqual(result.due, date(2027, 1, 18))
        self.assertEqual(result.target, date(2027, 1, 11))

    def test_short_period_can_put_last_working_day_before_discharge(self):
        result = run(discharge=date(2027, 1, 9), policy=Policy(due_days=1))
        self.assertEqual(result.due, date(2027, 1, 10))
        self.assertEqual(result.last_working_day, date(2027, 1, 8))

    def test_year_boundary(self):
        policy = Policy(holidays=frozenset({date(2027, 1, 1)}))
        result = run(discharge=date(2026, 12, 30), policy=policy)
        self.assertEqual(result.target, date(2027, 1, 4))
        self.assertEqual(result.due, date(2027, 1, 6))

    def test_leap_year(self):
        result = run(discharge=date(2028, 2, 28))
        self.assertEqual(result.target, date(2028, 3, 1))
        self.assertEqual(result.due, date(2028, 3, 6))
        self.assertEqual(run(discharge=date(2027, 2, 28)).due, date(2027, 3, 7))
        leap_day = run(discharge=date(2028, 2, 29), policy=Policy(due_days=365))
        self.assertEqual(leap_day.due, date(2029, 2, 28))

    def test_corrected_discharge_recalculates(self):
        today = date(2027, 1, 11)
        original = run(discharge=date(2027, 1, 3), today=today)
        corrected = run(discharge=MONDAY, today=today)
        self.assertTrue(original.overdue)
        self.assertFalse(corrected.overdue)
        self.assertEqual(original.due, date(2027, 1, 10))
        self.assertEqual(corrected.due, date(2027, 1, 11))
        self.assertEqual(corrected, run(discharge=MONDAY, today=today))


class FlagBoundaryTest(unittest.TestCase):
    def test_target_missed_only_after_target(self):
        self.assertFalse(run(today=date(2027, 1, 6)).target_missed)
        self.assertTrue(run(today=date(2027, 1, 7)).target_missed)

    def test_overdue_only_after_due(self):
        self.assertFalse(run(today=date(2027, 1, 11)).overdue)
        self.assertTrue(run(today=date(2027, 1, 12)).overdue)

    def test_weekend_due_is_not_overdue_until_after_due(self):
        sunday = date(2027, 1, 3)
        self.assertFalse(run(discharge=sunday, today=date(2027, 1, 10)).overdue)
        self.assertTrue(run(discharge=sunday, today=date(2027, 1, 11)).overdue)

    def test_notice_received_january_14_is_late(self):
        received = datetime(2027, 1, 14, 9, 0, tzinfo=CHICAGO)
        result = run(received=received)
        self.assertTrue(result.notice_late)
        self.assertFalse(result.overdue)

    def test_notice_late_boundary_uses_practice_date(self):
        last_second = datetime(2027, 1, 12, 5, 59, 59, tzinfo=UTC)
        self.assertFalse(run(received=last_second).notice_late)
        midnight = last_second + timedelta(seconds=1)
        self.assertTrue(run(received=midnight).notice_late)


class TimeZoneTest(unittest.TestCase):
    def test_late_evening_discharge_keeps_local_date(self):
        discharge = datetime(2027, 1, 4, 23, 50, tzinfo=CHICAGO)
        self.assertEqual(run(discharge=discharge), run())
        self.assertEqual(run(discharge=discharge.astimezone(UTC)), run())

    def test_utc_next_day_is_previous_practice_day(self):
        discharge = datetime(2027, 1, 5, 3, 0, tzinfo=UTC)
        self.assertEqual(run(discharge=discharge).discharged, MONDAY)

    def test_practice_midnight_starts_next_day(self):
        discharge = datetime(2027, 1, 5, 6, 0, tzinfo=UTC)
        self.assertEqual(run(discharge=discharge).discharged, date(2027, 1, 5))

    def test_utc_new_year_is_previous_practice_year(self):
        discharge = datetime(2027, 1, 1, 5, 30, tzinfo=UTC)
        self.assertEqual(run(discharge=discharge).discharged, date(2026, 12, 31))

    def test_configured_zone_applies_to_instants_only(self):
        policy = Policy(zone="Asia/Tokyo")
        discharge = datetime(2027, 1, 4, 16, 0, tzinfo=UTC)
        self.assertEqual(
            run(discharge=discharge, policy=policy).discharged, date(2027, 1, 5)
        )
        self.assertEqual(run(discharge=MONDAY, policy=policy).discharged, MONDAY)

    def test_spring_dst_change(self):
        discharge = datetime(2027, 3, 13, 5, 30, tzinfo=UTC)
        before = datetime(2027, 3, 20, 4, 59, tzinfo=UTC)
        after = datetime(2027, 3, 20, 5, 0, tzinfo=UTC)
        result = run(discharge=discharge, received=before)
        self.assertEqual(result.discharged, date(2027, 3, 12))
        self.assertEqual(result.target, date(2027, 3, 16))
        self.assertEqual(result.due, date(2027, 3, 19))
        self.assertFalse(result.notice_late)
        self.assertTrue(run(discharge=discharge, received=after).notice_late)

    def test_autumn_dst_change(self):
        discharge = date(2027, 11, 5)
        before = datetime(2027, 11, 13, 5, 59, tzinfo=UTC)
        after = datetime(2027, 11, 13, 6, 0, tzinfo=UTC)
        self.assertEqual(run(discharge=discharge).due, date(2027, 11, 12))
        self.assertFalse(run(discharge=discharge, received=before).notice_late)
        self.assertTrue(run(discharge=discharge, received=after).notice_late)

    def test_repeated_hour_has_one_date(self):
        for fold in (0, 1):
            with self.subTest(fold=fold):
                discharge = datetime(2027, 11, 7, 1, 30, tzinfo=CHICAGO, fold=fold)
                self.assertEqual(run(discharge=discharge).discharged, date(2027, 11, 7))


class InvalidInputTest(unittest.TestCase):
    def assert_rejected(self, name, values):
        for value in values:
            with self.subTest(name=name, value=value):
                with self.assertRaises(ValueError):
                    run(**{name: value})

    def test_invalid_discharge(self):
        self.assert_rejected(
            "discharge",
            [
                None,
                "",
                "2027-01-04",
                20270104,
                datetime(2027, 1, 4, 9, 0),
                datetime(2027, 1, 4, 9, 0, tzinfo=NoOffset()),
            ],
        )

    def test_invalid_received(self):
        self.assert_rejected(
            "received",
            [
                None,
                "",
                "2027-01-04T09:00:00Z",
                MONDAY,
                datetime(2027, 1, 4, 9, 0),
                datetime(2027, 1, 4, 9, 0, tzinfo=NoOffset()),
            ],
        )

    def test_invalid_today(self):
        self.assert_rejected(
            "today", [None, "2027-01-04", datetime(2027, 1, 4, 9, 0), RECEIVED]
        )

    def test_out_of_range_dates(self):
        self.assert_rejected("discharge", [date.max, datetime.min.replace(tzinfo=UTC)])
        self.assert_rejected("received", [datetime.min.replace(tzinfo=UTC)])

    def test_policy_is_required(self):
        for value in (None, {}, "America/Chicago"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    calculate(MONDAY, RECEIVED, MONDAY, value)


class InvalidPolicyTest(unittest.TestCase):
    def assert_rejected(self, name, values):
        for value in values:
            with self.subTest(name=name, value=value):
                with self.assertRaises(ValueError):
                    Policy(**{name: value})

    def test_zone(self):
        self.assert_rejected(
            "zone", [None, "", 5, "Not/AZone", "America", "../etc/passwd"]
        )

    def test_holidays(self):
        self.assert_rejected(
            "holidays",
            [
                None,
                [date(2027, 1, 1)],
                {date(2027, 1, 1)},
                frozenset({"2027-01-01"}),
                frozenset({datetime(2027, 1, 1)}),
            ],
        )

    def test_day_counts(self):
        invalid = [None, True, False, 0, -1, 366, 1.5, "7"]
        self.assert_rejected("due_days", invalid)
        self.assert_rejected("target_days", invalid)

    def test_day_count_limits_are_accepted(self):
        for value in (1, 365):
            with self.subTest(value=value):
                policy = Policy(due_days=value, target_days=value)
                self.assertEqual(policy.due_days, value)
                self.assertEqual(policy.target_days, value)


if __name__ == "__main__":
    unittest.main()
