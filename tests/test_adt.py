import dataclasses
import unittest
from datetime import date, datetime, timedelta, timezone

from followup.adt import Notice, generate, parse

# Hand-written, independent of generate(). Filler names give field positions.
MSH = "MSH|^~\\&|SIM|DEMO|||20240101000000+0000||ADT^A03|MSG1|T|2.5"
PID = "PID|1||MRN1^^^DEMO^MR||SECRET"
PV1 = (
    "PV1|1|I|f3|f4|f5|f6|f7|f8|f9|f10|f11|f12|f13|f14|f15|f16|f17|f18"
    "|VISIT1^^^DEMO^VN"
    "|f20|f21|f22|f23|f24|f25|f26|f27|f28|f29|f30|f31|f32|f33|f34|f35"
    "|01^Home"
    "|f37|f38|f39|f40|f41|f42|f43|f44"
    "|20240131"
)
BASE = "\r".join([MSH, PID, PV1])
EXPECTED = Notice(
    event="A03",
    message_id="MSG1",
    facility="DEMO",
    mrn="MRN1",
    visit="VISIT1",
    discharged=date(2024, 1, 31),
    disposition="01",
)
LIMIT = 65_536


class AdtTestCase(unittest.TestCase):
    def assert_rejected(self, reason, function, *args, **kwargs):
        with self.assertRaises(ValueError) as caught:
            function(*args, **kwargs)
        error = caught.exception
        self.assertIs(type(error), ValueError)
        self.assertIn(reason, str(error))
        self.assertNotIn("SECRET", repr(error))
        self.assertIsNone(error.__cause__)
        self.assertIsNone(error.__context__)

    def changed(self, old, new):
        self.assertEqual(BASE.count(old), 1, "test edit must hit one place")
        return BASE.replace(old, new)


class ParseTest(AdtTestCase):
    def test_hand_built_field_positions(self):
        self.assertEqual(parse(BASE), EXPECTED)

    def test_notice_is_frozen(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            parse(BASE).mrn = "OTHER"

    def test_line_endings_and_final_delimiter(self):
        for ending in ("\r", "\r\n", "\n"):
            for final in ("", ending):
                with self.subTest(ending=ending, final=final):
                    raw = BASE.replace("\r", ending) + final
                    self.assertEqual(parse(raw), EXPECTED)

    def test_all_events(self):
        for event in ("A01", "A03", "A08", "A13"):
            with self.subTest(event=event):
                raw = self.changed("ADT^A03", "ADT^" + event)
                self.assertEqual(parse(raw).event, event)

    def test_timestamp_with_offset(self):
        cases = {
            "20240131101500-0530": -timedelta(hours=5, minutes=30),
            "20240131101500+0000": timedelta(0),
            "20240131101500+1400": timedelta(hours=14),
        }
        for value, offset in cases.items():
            with self.subTest(value=value):
                result = parse(self.changed("20240131", value)).discharged
                expected = datetime(2024, 1, 31, 10, 15, tzinfo=timezone(offset))
                self.assertEqual(result, expected)
                self.assertEqual(result.utcoffset(), offset)

    def test_date_only_is_not_a_datetime(self):
        self.assertIs(type(parse(BASE).discharged), date)

    def test_missing_or_unusable_discharge_is_none(self):
        values = (
            "",
            '""',
            "SECRET",
            "2024",
            "202401",
            "20240230",
            "00000101",
            "20240131101500",
            "202401311015+0000",
            "20240131246000+0000",
            "20240131101500+0060",
            "20240131101500+1401",
            "20240131101500+9900",
            "20240131~20240201",
            " 20240131",
            "2024013\u0661",
        )
        for value in values:
            with self.subTest(value=value):
                raw = self.changed("20240131", value)
                self.assertIsNone(parse(raw).discharged)

    def test_short_pv1_has_no_discharge_or_disposition(self):
        short = PV1[: PV1.index("|f20")]
        notice = parse("\r".join([MSH, PID, short]))
        self.assertEqual(notice.visit, "VISIT1")
        self.assertIsNone(notice.discharged)
        self.assertEqual(notice.disposition, "")

    def test_death_is_never_inferred(self):
        pid = PID + "|" * 25 + "Y"  # PID-30, patient death indicator
        self.assertEqual(pid.split("|")[30], "Y")
        raw = "\r".join([MSH, pid, PV1.replace("|01^Home|", "|20^Expired|")])
        self.assertEqual(parse(raw), dataclasses.replace(EXPECTED, disposition="20"))
        self.assertEqual(
            " ".join(field.name for field in dataclasses.fields(Notice)),
            "event message_id facility mrn visit discharged disposition admitted",
        )

    def test_optional_parts(self):
        cases = {
            "event segment": "\r".join([MSH, "EVN|A03", PID, PV1]),
            "message structure": self.changed("ADT^A03", "ADT^A03^ADT_A03"),
            "blank authority": self.changed("MRN1^^^DEMO^MR", "MRN1"),
            "other segments": BASE + "\rNTE|1||a\rNTE|2||b",
        }
        for name, raw in cases.items():
            with self.subTest(name):
                self.assertEqual(parse(raw), EXPECTED)

    def test_present_evn_must_name_the_event(self):
        for evn in ("EVN", "EVN|", "EVN||20240101", "EVN|A01", "EVN|SECRET"):
            with self.subTest(evn=evn):
                raw = "\r".join([MSH, evn, PID, PV1])
                self.assert_rejected("inconsistent HL7 event", parse, raw)

    def test_identifier_length_limit(self):
        self.assertEqual(parse(self.changed("MRN1", "A" * 64)).mrn, "A" * 64)
        self.assert_rejected("invalid MRN", parse, self.changed("MRN1", "A" * 65))

    def test_size_limit(self):
        raw = BASE + "\rNTE|1||SECRET"
        raw += "x" * (LIMIT - len(raw))
        self.assertEqual(parse(raw), EXPECTED)
        self.assert_rejected("too large", parse, raw + "x")

    def test_rejects_bad_identifiers(self):
        targets = {
            "MSG1": "invalid message ID",
            "|DEMO|": "invalid facility",
            "MRN1": "invalid MRN",
            "VISIT1": "invalid visit",
        }
        values = (
            "",
            "SECRET ID",
            "SECRET&X",
            "SECRET\\F\\",
            "<SECRET>",
            "../SECRET",
            "SECRET\u0661",
        )
        for old, reason in targets.items():
            for value in values:
                with self.subTest(target=old, value=value):
                    new = f"|{value}|" if old.startswith("|") else value
                    self.assert_rejected(reason, parse, self.changed(old, new))

    def test_rejects_malformed_messages(self):
        join = "\r".join
        core = "core HL7 segment"
        header = "header or delimiters"
        event = "unsupported HL7 event"
        cases = {
            "not text": (b"SECRET", "must be text"),
            "none": (None, "must be text"),
            "empty": ("", header),
            "junk": ("SECRET", header),
            "leading space": (" " + BASE, header),
            "custom field delimiter": (BASE.replace("|", "#"), header),
            "custom encoding": (self.changed("^~\\&", "^~\\@"), header),
            "extra encoding": (self.changed("^~\\&", "^~\\&#"), header),
            "control": (self.changed("SECRET", "SECRET\x00"), "control"),
            "framed": ("\x0b" + BASE + "\x1c\r", "control"),
            "file batch": ("FHS|^~\\&|SECRET\r" + BASE, "batches"),
            "batch": ("BHS|^~\\&|SECRET\r" + BASE + "\rBTS|1", "batches"),
            "two messages": (BASE + "\r" + BASE, core),
            "no PID": (join([MSH, PV1]), core),
            "no PV1": (join([MSH, PID]), core),
            "two PID": (join([MSH, PID, PID, PV1]), core),
            "two PV1": (join([MSH, PID, PV1, PV1]), core),
            "two EVN": (join([MSH, "EVN|A03", "EVN|A03", PID, PV1]), core),
            "order": (join([MSH, PV1, PID]), "segment order"),
            "late EVN": (join([MSH, PID, "EVN|A03", PV1]), "segment order"),
            "blank line": (BASE + "\r\r", "malformed"),
            "bad name": (BASE + "\rSECRET|1", "malformed"),
            "lowercase name": (self.changed("PID|", "pid|"), "malformed"),
            "split header": (self.changed("MSG1", "MSG1\n"), "malformed"),
            "version": (self.changed("|2.5", "|2.3"), "version"),
            "short MSH": (self.changed("|MSG1|T|2.5", ""), "version"),
            "processing": (self.changed("|T|", "|SECRET|"), "processing ID"),
            "event": (self.changed("ADT^A03", "ADT^A04"), event),
            "type": (self.changed("ADT^A03", "ORU^A03"), event),
            "no event": (self.changed("ADT^A03", "ADT"), event),
            "structure": (
                self.changed("ADT^A03", "ADT^A03^SECRET"),
                "inconsistent HL7 event",
            ),
            "repeated MRN": (
                self.changed("DEMO^MR", "DEMO^MR~SECRET^^^DEMO^MR"),
                "repeated MRN",
            ),
            "repeated visit": (
                self.changed("DEMO^VN", "DEMO^VN~SECRET^^^DEMO^VN"),
                "repeated visit",
            ),
            "MRN authority": (
                self.changed("DEMO^MR", "SECRET^MR"),
                "MRN assigning authority",
            ),
            "visit authority": (
                self.changed("DEMO^VN", "SECRET^VN"),
                "visit assigning authority",
            ),
        }
        for name, (raw, reason) in cases.items():
            with self.subTest(name):
                self.assert_rejected(reason, parse, raw)


class GenerateTest(AdtTestCase):
    ARGS = {
        "event": "A03",
        "message_id": "MSG1",
        "facility": "DEMO",
        "mrn": "MRN1",
        "visit": "VISIT1",
    }

    def test_invalid_admitted_input(self):
        for value in (None, True, 23, "20270132"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                generate(**self.ARGS, admitted=value)

    def test_exact_canonical_message(self):
        gap = "|" * 17
        expected = [
            "MSH|^~\\&|FOLLOWUP_DEMO|DEMO|||20000101000000+0000||"
            "ADT^A03^ADT_A03|MSG1|T|2.5",
            "EVN|A03|20000101000000+0000",
            "PID|1||MRN1^^^DEMO^MR",
            f"PV1|1|I{gap}VISIT1^^^DEMO^VN{gap}01|||||||||20240131",
            "",
        ]
        raw = generate(**self.ARGS, discharged="20240131")
        self.assertEqual(raw.split("\r"), expected)

    def test_round_trips(self):
        zone = timezone(timedelta(hours=-6))
        dates = {
            "": None,
            "20240229": date(2024, 2, 29),
            "20240131235959-0600": datetime(2024, 1, 31, 23, 59, 59, tzinfo=zone),
        }
        for event in ("A01", "A03", "A08", "A13"):
            ids = (event, "M-1", "F.1", "R_1", "V1")
            for value, discharged in dates.items():
                for code in ("01", "20", ""):
                    with self.subTest(event, value=value, code=code):
                        self.assertEqual(
                            parse(generate(*ids, value, code)),
                            Notice(*ids, discharged, code),
                        )

    def test_defaults(self):
        notice = parse(generate(**self.ARGS))
        self.assertIsNone(notice.discharged)
        self.assertEqual(notice.disposition, "01")

    def test_rejects_unsafe_input(self):
        unsafe = (
            None,
            "SECRET|X",
            "SECRET^X",
            "SECRET~X",
            "SECRET\rPID|1",
            "SECRET\n",
            "A" * 65,
        )
        cases = {
            "event": (
                "unsupported HL7 event",
                ("", "A04", "a03", "SECRET", None, ["A03"]),
            ),
            "message_id": ("invalid message ID", unsafe + ("",)),
            "facility": ("invalid facility", unsafe + ("",)),
            "mrn": ("invalid MRN", unsafe + ("",)),
            "visit": ("invalid visit", unsafe + ("",)),
            "disposition": ("invalid disposition", unsafe),
            "discharged": (
                "invalid discharge timestamp",
                unsafe + ("20240230", "20240131101500", "20240131\r"),
            ),
        }
        for name, (reason, values) in cases.items():
            for value in values:
                with self.subTest(argument=name, value=value):
                    self.assert_rejected(reason, generate, **{**self.ARGS, name: value})


if __name__ == "__main__":
    unittest.main()
