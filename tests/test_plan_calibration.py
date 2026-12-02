"""A timetable-only FR24 bank is visible in reports, never evidence for plan calibration."""
import unittest

from tests.test_reconcile import MWF, X, cfg
from vcca import caac
from vcca.evidence import fd5_utc_check
from vcca.models import Bank, Evidence, EvidenceState
from vcca.reconcile import calibrate_slots


class ActualBankTest(unittest.TestCase):
    def setUp(self):
        self.leg = X.leg("CAO1008", "ZBAA", "ZSSS", "08:05", "10:05", MWF)
        self.group, = caac.group_legs([self.leg]).values()

    def test_schedule_does_not_beat_the_flown_bank_or_renumber_it(self):
        ev = Evidence(self.group.key, EvidenceState.ACTIVE, banks=[
            Bank("08:05", "10:05", obs=7), Bank("09:05", "11:05", acts=3, obs=3)])
        slot, = calibrate_slots(cfg(), self.group, ev)
        self.assertEqual((slot.dep, slot.arr, slot.bank_index), ("09:05", "11:05", 1))
        self.assertEqual(len(ev.banks), 2)

    def test_schedule_only_cannot_attach(self):
        ev = Evidence(self.group.key, EvidenceState.SCHED_ONLY, banks=[Bank("08:05", "10:05", obs=5)])
        slot, = calibrate_slots(cfg(), self.group, ev)
        self.assertIsNone(slot.bank_index)

    def test_fd5_requires_a_flown_bank(self):
        leg = X.leg("CAO1008", "ZBAA", "ZSSS", "22:00", "08:00", {0})
        ev = Evidence(self.group.key, EvidenceState.SCHED_ONLY, banks=[Bank("06:00", "08:00", obs=5)])
        self.assertFalse(fd5_utc_check(leg, ev).suspect)
