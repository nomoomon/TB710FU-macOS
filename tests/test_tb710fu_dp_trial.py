"""Exercise the DP trial client without a network connection or credentials."""
import itertools
import json
from pathlib import Path
import shlex
import tempfile
import unittest
from unittest.mock import patch

from scripts import tb710fu_dp_trial as dp


UID = str(dp.UUID(int=1))


def args(cmd):
    return dp.parser().parse_args(cmd.split())


def sample(seq=4, plan=0, *, active=0, frames=0, held=0, stopped=1, stage=-3,
           err=-60, bus="restore_pending", hpd=1, api=2, done=1, extra=""):
    rows = dict.fromkeys(dp.FIELDS, f"seq={seq}")
    rows["trial"] = str(plan)
    rows["evidence"] = (
        f"seq={seq} cnt=4 orient=0 plan={plan} done={done} stopped={stopped} stage={stage} "
        f"err={err} bus={bus} held={held} scanout={active} trial_api={api} {extra}"
        " rate=2x5400,cr=5,eq=0,err=-105")
    rows["status"] = (f"stage={stage} err={err} alt=(cnt=4 hpd={hpd} irq=0) gate=(sleep=0 pending=0 lanes=2) "
                      f"bist=0 scanout=(en=1 active={active} frames={frames} fb=1280x720)")
    return "\n".join([UID, *(rows[k] for k in dp.FIELDS), '{"appkit":1,"online":1,"active":1}'])


class TrialTest(unittest.TestCase):
    def test_plan_encoding(self):
        examples = {
            "status": None, "auto": 0, "survey": 10, "release": 90, "identify --policy spaced": 321,
            "route --path gpio": 32, "dpcd --path inherited --phy-first": 45,
            "dpcd --chunk 8 --phy-first --policy spaced": 1000343, "edid --chunk 4 --policy wait": 2000151,
            "train --path gpio --phy-first": 64, "pattern --timing 480p --policy wait --rate 2700": 12171,
            "mirror --phy-first --timing 720p --rate 2700 --lanes 1 --policy spaced": 122383,
        }
        for cmd, plan in examples.items():
            self.assertEqual(dp.encode(args(cmd)), plan, cmd)
        for cmd in ("status --path gpio", "release --chunk 4", "auto --policy wait",
                    "route --phy-first", "identify --path inherited", "survey --lanes 1",
                    "dpcd --timing 480p", "train --path gpio --policy early", "edid --rate 5400"):
            with self.assertRaises(dp.TrialError, msg=cmd):
                dp.encode(args(cmd))

    def test_no_collisions(self):
        a = args("mirror")
        codes = set()
        for a.path, a.phy_first, a.policy, a.rate, a.lanes, a.timing, a.chunk in itertools.product(
                dp.PATHS, (False, True), dp.POLICIES, dp.RATES, (0, 1, 2, 4), dp.TIMINGS, dp.CHUNKS):
            if a.path != "geni" and a.policy != "normal":
                continue
            code = dp.encode(a)
            self.assertNotIn(code, codes)
            codes.add(code)
        self.assertEqual(len(codes), 2304)

    def test_snapshot_integrity(self):
        raw = sample()
        self.assertIsNone(dp.decode(raw.replace("seq=4", "seq=5", 1)))
        self.assertIsNone(dp.decode(raw.replace("seq=4\nseq=4", "seq=4\nseq=9", 1)))
        self.assertIsNone(dp.decode(raw.replace("\n0\n", "\n81\n", 1)))
        with self.assertRaises(dp.TrialError):
            dp.decode(raw.replace("fb=", "name="))
        self.assertEqual(dp.fields(dp.decode(raw)["evidence"])["err"], "-60")

    def test_read_only_and_old_kernel(self):
        old = sample(api=1, held=1)
        with patch.object(dp, "ssh", return_value=old) as ssh:
            report = {}
            dp.run(args("status"), None, report)
            self.assertEqual(report["result"], "status")
            with self.assertRaisesRegex(dp.TrialError, "trial_api"):
                dp.run(args("mirror"), 81, {})
            self.assertEqual(ssh.call_count, 2)
            self.assertTrue(all(c.args[1] == dp.READ for c in ssh.call_args_list))
            self.assertNotIn(" -w ", dp.READ)

    def test_receipt_and_write_guard(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(dp, "ssh", return_value=sample()) as ssh:
            a = args("mirror")
            a.receipt = Path(tmp) / "built.json"
            a.receipt.write_text(json.dumps({"kernel_uuid": UID.replace("1", "2")}), encoding="utf-8")
            with self.assertRaisesRegex(dp.TrialError, "UUID"):
                dp.run(a, 81, {})
            self.assertEqual(ssh.call_count, 1)
        for prompt in (True, False):
            cmd = dp.write_command(dp.decode(sample()), 122383, prompt)
            self.assertEqual(cmd.count(" -w kern.tb710fu_dp_trial=122383"), 1)
            self.assertIn("seq=4 ", cmd)
            self.assertLess(cmd.index(UID), cmd.index(" -w "))
            if prompt:
                self.assertEqual(len(shlex.split(cmd)), 3)
                self.assertIn("with administrator privileges", cmd)
            else:
                self.assertIn("sudo -n", cmd)

    def test_single_write_then_fresh_receipt_and_live_frames(self):
        for delta in (0, 46):
            def stream(frames):
                return sample(5, 122383, active=1, frames=frames, held=1,
                              stopped=0, stage=5, err=0, bus="routed")
            stale = sample().replace("\n0\n", "\n122383\n")
            replies = [sample(), "", stale, sample(5, 122383, done=0), stream(50), stream(50 + delta)]
            with patch.object(dp, "ssh", side_effect=replies) as ssh, patch.object(dp.time, "sleep"):
                result = {}
                dp.run(args("mirror"), 122383, result)
                writes = [c for c in ssh.call_args_list if c.kwargs.get("write")]
                self.assertEqual(len(writes), 1)
                self.assertEqual(result["frame_delta"], delta)
                self.assertEqual(result["result"], "stage-reached" if delta else "frames-stalled")

    def test_release_and_detach(self):
        for held in (0, 1):
            result = sample(5, 90, err=-16 if held else 0, bus="restore_pending" if held else "released",
                            held=held, hpd=0, stage=0)
            with patch.object(dp, "ssh", side_effect=[sample(held=1, hpd=0), "", result]) as ssh:
                report = {}
                dp.run(args("release"), 90, report)
                self.assertEqual(ssh.call_count, 3)
                self.assertEqual(report["result"], "restore-pending" if held else "stage-reached")
        self.assertTrue(dp.completed(dp.decode(sample(hpd=0)), 0, "4"))
        with self.assertRaises(dp.TrialError):
            dp.completed(dp.decode(sample(hpd=0)), 81, "4")
        with self.assertRaises(dp.TrialError):
            dp.completed(dp.decode(sample(5, 71)), 81, "4")

    def test_preselection_and_immediate_attach(self):
        a = args("dpcd --phy-first --policy spaced --chunk 8 --on-connect")
        self.assertEqual(dp.encode(a), 11000343)
        self.assertEqual(dp.encode(args("survey --on-connect")), 10000010)
        for cmd in ("status", "auto", "release"):
            with self.assertRaises(dp.TrialError):
                dp.encode(args(cmd + " --on-connect"))
        for held in (0, 1):
            armed = sample(4, 11000343, hpd=0, held=held)
            with patch.object(dp, "ssh", side_effect=[sample(hpd=0, held=held), "", armed]) as ssh:
                report = {}
                dp.run(a, dp.encode(a), report)
                self.assertEqual(report["result"], "armed-restore-pending" if held else "armed")
                self.assertEqual(ssh.call_count, 3)
        with patch.object(dp, "ssh", return_value=sample()) as ssh:
            with self.assertRaisesRegex(dp.TrialError, "Disconnect"):
                dp.run(a, dp.encode(a), {})
            self.assertEqual(ssh.call_count, 1)
        attached = sample(5, 1000343, bus="routed", stage=2, err=0, extra="caps=140a02")
        with patch.object(dp, "ssh", side_effect=[sample(hpd=0), "", attached]):
            report = {}
            dp.run(a, dp.encode(a), report)
            self.assertEqual(report["result"], "stage-reached")

    def test_timeout_and_replacement_never_rewrite(self):
        for raw in (sample(4, 81), sample(5, 81).replace(UID, UID.replace("1", "2"))):
            with patch.object(dp, "ssh", side_effect=[sample(), "", raw]) as ssh, \
                    patch.object(dp.time, "monotonic", side_effect=[0, 30]):
                with self.assertRaises(dp.TrialError):
                    dp.run(args("mirror"), 81, {})
                self.assertEqual(ssh.call_count, 3)
                self.assertEqual(sum(bool(c.kwargs.get("write")) for c in ssh.call_args_list), 1)

    def test_stage_requirements(self):
        for level, bus in ((1, "survey"), (2, "identified"), (3, "routed")):
            plan = 10 if level == 1 else level * 10 + 1
            self.assertEqual(dp.outcome(dp.decode(sample(5, plan, stage=0, err=0, bus=bus)), plan),
                             "stage-reached")
        for plan, stage, extra in ((41, 2, "caps=140a02"), (51, 3, "edid=1"), (61, 4, "link=2x2700")):
            r = dp.decode(sample(5, plan, stage=stage, err=0, bus="routed", extra=extra))
            self.assertEqual(dp.outcome(r, plan), "stage-reached")
            self.assertEqual(dp.outcome(r, 81), "incomplete")
        self.assertEqual(dp.outcome(dp.decode(sample(5, 51, stage=3, err=0, extra="edid=0")), 51),
                         "incomplete")
        self.assertEqual(dp.outcome(dp.decode(sample(5, 41, stage=2, err=0, extra="caps=ff0000")), 41),
                         "incomplete")


if __name__ == "__main__":
    unittest.main()
