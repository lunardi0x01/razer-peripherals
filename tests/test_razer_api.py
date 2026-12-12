import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import razer_api as ra


class LockingTests(unittest.TestCase):
    def test_acquires_uncontended_lock_immediately(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "node")
            open(path, "w").close()
            fd = os.open(path, os.O_RDWR)
            try:
                start = ra.time.monotonic()
                self.assertTrue(ra._acquire_lock_bounded(fd, timeout=1))
                self.assertLess(ra.time.monotonic() - start, 0.5)
            finally:
                os.close(fd)

    def test_times_out_when_already_locked_by_another_fd(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "node")
            open(path, "w").close()
            holder_fd = os.open(path, os.O_RDWR)
            ra.fcntl.flock(holder_fd, ra.fcntl.LOCK_EX)
            try:
                waiter_fd = os.open(path, os.O_RDWR)
                try:
                    start = ra.time.monotonic()
                    self.assertFalse(ra._acquire_lock_bounded(waiter_fd, timeout=0.2))
                    self.assertGreaterEqual(ra.time.monotonic() - start, 0.2)
                finally:
                    os.close(waiter_fd)
            finally:
                os.close(holder_fd)

    def test_send_serializes_concurrent_transactions_without_corrupting_replies(self):
        # Regression test for a real bug found on live hardware: two
        # unlocked concurrent send() calls to the same node interleaved
        # their SET_FEATURE/GET_FEATURE pairs and one process read back a
        # reply meant for the other's request. Simulates two callers
        # racing on the same fd by holding the lock from a background
        # thread while the real send() is in flight, and asserts send()
        # only proceeds with its ioctl calls after the lock is released --
        # not that it silently reads through the contended window.
        import threading

        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "node")
            open(path, "w").close()
            blocker_fd = os.open(path, os.O_RDWR)
            ra.fcntl.flock(blocker_fd, ra.fcntl.LOCK_EX)

            release_after = 0.05
            timer = threading.Timer(release_after, lambda: (ra.fcntl.flock(blocker_fd, ra.fcntl.LOCK_UN), os.close(blocker_fd)))
            timer.start()

            ioctl_calls = []

            def fake_ioctl(fd, request, buf):
                ioctl_calls.append(ra.time.monotonic())

            waiter_fd = os.open(path, os.O_RDWR)
            try:
                with mock.patch.object(ra.fcntl, "ioctl", side_effect=fake_ioctl), \
                     mock.patch.object(ra.os, "open", return_value=waiter_fd), \
                     mock.patch.object(ra.os, "close"):
                    start = ra.time.monotonic()
                    ra.send(path, bytearray(ra.REPORT_LEN), settle=0)
                timer.join()
            finally:
                os.close(waiter_fd)

            self.assertEqual(len(ioctl_calls), 2)
            self.assertGreaterEqual(ioctl_calls[0] - start, release_after - 0.02)


class MakeReportTests(unittest.TestCase):
    def test_length_and_header_fields(self):
        r = ra.make_report(0x1F, 0x07, 0x80, 0x02, (0x01, 0x02))
        self.assertEqual(len(r), ra.REPORT_LEN)
        self.assertEqual(r[1], 0x1F)
        self.assertEqual(r[5], 0x02)
        self.assertEqual(r[6], 0x07)
        self.assertEqual(r[7], 0x80)
        self.assertEqual(r[8], 0x01)
        self.assertEqual(r[9], 0x02)

    def test_crc_is_xor_of_2_to_88(self):
        r = ra.make_report(0x9F, 0x0F, 0x02, 0x09,
                            (ra.VARSTORE, 0x00, 0x01, 0x00, 0x00, 0x01, 0x11, 0x22, 0x33))
        crc = 0
        for b in r[2:88]:
            crc ^= b
        self.assertEqual(r[88], crc)

    def test_args_beyond_report_len_are_not_written_out_of_bounds(self):
        # args start at offset 8; only REPORT_LEN - 8 bytes of room exist.
        r = ra.make_report(0x00, 0x00, 0x00, 0x02, (1,) * (ra.REPORT_LEN - 8))
        self.assertEqual(len(r), ra.REPORT_LEN)


class RazerNodesTests(unittest.TestCase):
    def test_filters_to_vendor_1532_and_parses_pid(self):
        globbed = ["/sys/class/hidraw/hidraw3", "/sys/class/hidraw/hidraw10"]
        uevents = {
            "/sys/class/hidraw/hidraw3/device/uevent": "HID_ID=0003:00001532:0000E8\n",
            "/sys/class/hidraw/hidraw10/device/uevent": "HID_ID=0003:0000046D:0000C52B\n",
        }

        def fake_open(path, *a, **kw):
            return io.StringIO(uevents[path])

        with mock.patch("glob.glob", return_value=globbed), \
             mock.patch.object(ra, "_is_control_interface", return_value=True), \
             mock.patch("builtins.open", side_effect=lambda p, *a, **kw: fake_open(p)):
            nodes = ra.razer_nodes()

        self.assertEqual(nodes, [("/dev/hidraw3", "E8")])

    def test_missing_uevent_is_skipped_not_raised(self):
        with mock.patch("glob.glob", return_value=["/sys/class/hidraw/hidraw3"]), \
             mock.patch("builtins.open", side_effect=OSError()):
            self.assertEqual(ra.razer_nodes(), [])


class ControlInterfaceTests(unittest.TestCase):
    # Real descriptors from a Basilisk V3. Its mouse interface stalls for 5 s
    # if sent a command, so it must never be listed as a node to try.
    MOUSE = bytes.fromhex(
        "05010902a1010901a100050919012905150025017505950581027501950b8103050c0a3802"
        "1581257f750895018106050109381581257f7508950181060930093116008026ff7f751095028106c0c0")
    CONTROL = bytes.fromhex("050c0901a1010600ff0902150025017508955ab101c0")

    def check(self, descriptor):
        with mock.patch("builtins.open", return_value=io.BytesIO(descriptor)):
            return ra._is_control_interface("/sys/class/hidraw/hidraw14")

    def test_only_the_interface_with_the_control_report_counts(self):
        self.assertTrue(self.check(self.CONTROL))
        self.assertFalse(self.check(self.MOUSE))

    def test_unreadable_descriptor_is_not_tried(self):
        with mock.patch("builtins.open", side_effect=OSError()):
            self.assertFalse(ra._is_control_interface("/sys/class/hidraw/hidraw14"))

    def test_razer_nodes_leaves_out_other_interfaces(self):
        with mock.patch("glob.glob", return_value=["/sys/class/hidraw/hidraw11"]), \
             mock.patch.object(ra, "_is_control_interface", return_value=False), \
             mock.patch("builtins.open", return_value=io.StringIO("HID_ID=0003:00001532:00000099\n")):
            self.assertEqual(ra.razer_nodes(), [])


class DiscoverTests(unittest.TestCase):
    def test_finds_device_that_answers_success(self):
        with mock.patch.object(ra, "razer_nodes", return_value=[("/dev/hidraw3", "E8")]), \
             mock.patch.object(ra, "send", return_value=(ra.STATUS_SUCCESS, bytearray(ra.REPORT_LEN))):
            found = ra.discover()
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0][:2], ("/dev/hidraw3", "E8"))

    def test_gives_up_on_oserror_and_tries_next_device(self):
        with mock.patch.object(ra, "razer_nodes", return_value=[("/dev/hidraw3", "E8")]), \
             mock.patch.object(ra, "send", side_effect=OSError()):
            self.assertEqual(ra.discover(), [])

    def test_non_success_status_tries_next_transaction(self):
        calls = []

        def fake_send(path, report):
            calls.append(report[1])
            if report[1] == ra.TRANSACTIONS[-1]:
                return (ra.STATUS_SUCCESS, bytearray(ra.REPORT_LEN))
            return (0x00, bytearray(ra.REPORT_LEN))

        with mock.patch.object(ra, "razer_nodes", return_value=[("/dev/hidraw3", "E8")]), \
             mock.patch.object(ra, "send", side_effect=fake_send):
            found = ra.discover()
        self.assertEqual(len(found), 1)
        self.assertEqual(calls, list(ra.TRANSACTIONS))


class DeviceNameTests(unittest.TestCase):
    def test_known_pid_uses_friendly_model_name_without_connection_suffix(self):
        # Both of a model's PIDs share one name -- how it's attached is
        # reported separately (device_connection), not baked into the name.
        self.assertEqual(ra.device_name("E8"), "Naga V3 Pro")
        self.assertEqual(ra.device_name("E7"), "Naga V3 Pro")

    def test_unknown_pid_falls_back_to_raw_id(self):
        self.assertEqual(ra.device_name("1234"), "1532:1234")


class DeviceConnectionTests(unittest.TestCase):
    def test_known_pids_report_how_they_are_attached(self):
        self.assertEqual(ra.device_connection("E7"), "wired")
        self.assertEqual(ra.device_connection("E8"), "wireless")
        self.assertEqual(ra.device_connection("258"), "wired")
        self.assertEqual(ra.device_connection("B4"), "wireless")

    def test_unknown_pid_claims_nothing(self):
        self.assertEqual(ra.device_connection("1234"), "")


class DeviceGroupTests(unittest.TestCase):
    def test_both_pids_of_a_model_share_a_group(self):
        self.assertEqual(ra.device_group("E7"), ra.device_group("E8"))
        self.assertEqual(ra.device_group("258"), ra.device_group("B4"))

    def test_different_models_do_not_share_a_group(self):
        self.assertNotEqual(ra.device_group("E7"), ra.device_group("B4"))

    def test_unknown_pids_are_each_their_own_group(self):
        self.assertNotEqual(ra.device_group("1234"), ra.device_group("5678"))

    def test_group_pids_lists_both_interfaces_of_a_known_model(self):
        self.assertEqual(ra.group_pids("E8"), ["E7", "E8"])
        self.assertEqual(ra.group_pids("B4"), ["258", "B4"])

    def test_group_pids_of_unknown_pid_is_just_itself(self):
        self.assertEqual(ra.group_pids("1234"), ["1234"])


class DeviceKindTests(unittest.TestCase):
    def test_mouse_pids(self):
        self.assertEqual(ra.device_kind("E7"), "mouse")
        self.assertEqual(ra.device_kind("E8"), "mouse")

    def test_keyboard_pids(self):
        self.assertEqual(ra.device_kind("B4"), "keyboard")
        self.assertEqual(ra.device_kind("258"), "keyboard")

    def test_unknown_pid(self):
        self.assertEqual(ra.device_kind("1234"), "unknown")


class MergeDevicesTests(unittest.TestCase):
    def record(self, pid, percent=None, responsive=False, charging=False,
               last_color="", updated=0):
        return ra._device_record(
            pid,
            {"percent": percent, "charging": charging, "lastColor": last_color,
             "updatedAt": updated},
            responsive,
        )

    def test_live_wired_interface_wins_over_a_remembered_wireless_one(self):
        # The reported bug: plugging the keyboard in listed it twice, the
        # receiver still showing the 5% it last reported while the cable
        # showed 100%.
        merged = ra._merge_devices([
            self.record("B4", percent=5.0, responsive=False, updated=100),
            self.record("258", percent=100.0, responsive=True, charging=True, updated=200),
        ])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["pid"], "258")
        self.assertEqual(merged[0]["percent"], 100.0)
        self.assertEqual(merged[0]["connection"], "wired")
        self.assertEqual(merged[0]["name"], "BlackWidow V3 Mini")
        self.assertTrue(merged[0]["responsive"])

    def test_wireless_represents_the_device_when_the_cable_is_out(self):
        merged = ra._merge_devices([
            self.record("258", percent=100.0, responsive=False, updated=100),
            self.record("E8", percent=62.0, responsive=True, updated=200),
            self.record("B4", percent=48.0, responsive=True, updated=200),
        ])
        by_kind = {d["kind"]: d for d in merged}
        self.assertEqual(by_kind["keyboard"]["connection"], "wireless")
        self.assertEqual(by_kind["keyboard"]["percent"], 48.0)
        self.assertEqual(by_kind["mouse"]["connection"], "wireless")

    def test_responsive_interface_without_a_reading_loses_to_one_with_a_reading(self):
        merged = ra._merge_devices([
            self.record("258", percent=None, responsive=True, updated=200),
            self.record("B4", percent=48.0, responsive=True, updated=100),
        ])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["percent"], 48.0)

    def test_freshest_reading_wins_when_neither_interface_is_responsive(self):
        merged = ra._merge_devices([
            self.record("B4", percent=48.0, updated=100),
            self.record("258", percent=90.0, updated=300),
        ])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["percent"], 90.0)
        self.assertFalse(merged[0]["responsive"])

    def test_colour_remembered_on_one_interface_shows_on_the_other(self):
        # VARSTORE colour lives in the device's own flash, so it is the
        # same colour whichever interface is currently live.
        merged = ra._merge_devices([
            self.record("258", percent=100.0, responsive=True, last_color=""),
            self.record("B4", percent=5.0, last_color="0022AA"),
        ])
        self.assertEqual(merged[0]["lastColor"], "0022AA")

    def test_unrecognized_pids_are_never_merged_together(self):
        merged = ra._merge_devices([
            self.record("1234", percent=10.0, responsive=True),
            self.record("5678", percent=20.0, responsive=True),
        ])
        self.assertEqual(len(merged), 2)

    def test_merged_entry_carries_no_internal_timestamp(self):
        merged = ra._merge_devices([self.record("E8", percent=50.0, responsive=True)])
        self.assertNotIn("updatedAt", merged[0])
        self.assertEqual(merged[0]["id"], ra.device_group("E8"))


class ReadBatteryTests(unittest.TestCase):
    def test_parses_percent_and_charging(self):
        def fake_send(path, report):
            if report[7] == 0x80:
                level = bytearray(ra.REPORT_LEN)
                level[9] = 191  # ~74.9%
                return (ra.STATUS_SUCCESS, level)
            charging = bytearray(ra.REPORT_LEN)
            charging[9] = 1
            return (ra.STATUS_SUCCESS, charging)

        with mock.patch.object(ra, "send", side_effect=fake_send):
            result = ra.read_battery("/dev/hidraw3", 0x1F)
        self.assertIsNotNone(result)
        percent, charging = result
        self.assertAlmostEqual(percent, 191 / 255 * 100, places=3)
        self.assertTrue(charging)

    def test_non_success_status_returns_none(self):
        with mock.patch.object(ra, "send", return_value=(0x00, bytearray(ra.REPORT_LEN))):
            self.assertIsNone(ra.read_battery("/dev/hidraw3", 0x1F))

    def test_oserror_returns_none(self):
        with mock.patch.object(ra, "send", side_effect=OSError()):
            self.assertIsNone(ra.read_battery("/dev/hidraw3", 0x1F))


def _profile_reply(profile):
    reply = bytearray(ra.REPORT_LEN)
    reply[8] = profile
    return reply


class ActiveProfileTests(unittest.TestCase):
    def test_reports_the_profile_the_device_is_running(self):
        with mock.patch.object(ra, "send", return_value=(ra.STATUS_SUCCESS, _profile_reply(2))):
            self.assertEqual(ra.active_profile("/dev/hidraw13", 0x1F), 2)

    def test_device_without_profiles_falls_back_to_varstore(self):
        with mock.patch.object(ra, "send", return_value=(0x05, _profile_reply(0))):
            self.assertEqual(ra.active_profile("/dev/hidraw3", 0x1F), ra.VARSTORE)

    def test_out_of_range_profile_falls_back_to_varstore(self):
        # 0 would be NOSTORE -- a volatile write reported as a saved one.
        for bogus in (0, ra.MAX_PROFILES + 1, 0xFF):
            with mock.patch.object(ra, "send", return_value=(ra.STATUS_SUCCESS, _profile_reply(bogus))):
                self.assertEqual(ra.active_profile("/dev/hidraw3", 0x1F), ra.VARSTORE)

    def test_oserror_falls_back_to_varstore(self):
        with mock.patch.object(ra, "send", side_effect=OSError()):
            self.assertEqual(ra.active_profile("/dev/hidraw3", 0x1F), ra.VARSTORE)


class ShownProfileTests(unittest.TestCase):
    def _shown(self, count, active):
        def fake_send(path, report):
            value = count if report[7] == 0x80 else active
            if value is None:
                return (0x05, _profile_reply(0))
            return (ra.STATUS_SUCCESS, _profile_reply(value))

        with mock.patch.object(ra, "send", side_effect=fake_send):
            return ra.shown_profile("/dev/hidraw13", 0x1F)

    def test_multi_profile_device_reports_its_active_profile(self):
        self.assertEqual(self._shown(count=5, active=3), 3)

    def test_single_profile_device_is_not_labelled(self):
        self.assertIsNone(self._shown(count=1, active=1))

    def test_device_without_profiles_is_not_labelled(self):
        self.assertIsNone(self._shown(count=None, active=None))


class ApplyColorTests(unittest.TestCase):
    def _record_writes(self, profile):
        seen = []

        def fake_send(path, report):
            if report[6] == 0x05:  # the active-profile query
                return (ra.STATUS_SUCCESS, _profile_reply(profile))
            seen.append((report[8], report[9]))  # storage byte, led id
            return (ra.STATUS_SUCCESS, bytearray(ra.REPORT_LEN))

        with mock.patch.object(ra, "send", side_effect=fake_send):
            ok = ra.apply_color("/dev/hidraw3", 0x1F, (0x00, 0x22, 0xAA))
        return ok, seen

    def test_sends_varstore_to_every_led_id(self):
        ok, seen = self._record_writes(profile=1)
        self.assertTrue(ok)
        self.assertEqual(len(seen), len(ra.LED_IDS))
        for storage, led_id in seen:
            self.assertEqual(storage, ra.VARSTORE)
        self.assertEqual([led for _s, led in seen], list(ra.LED_IDS))

    def test_stores_to_the_active_profile_not_always_profile_1(self):
        # A colour stored to profile 1 while the mouse runs profile 2 is
        # accepted and then never shown -- it comes back on wake as profile
        # 2's own effect.
        ok, seen = self._record_writes(profile=2)
        self.assertTrue(ok)
        self.assertEqual({storage for storage, _led in seen}, {2})

    def test_not_supported_led_does_not_fail_whole_call(self):
        with mock.patch.object(ra, "send", return_value=(0x05, bytearray(ra.REPORT_LEN))):
            ok = ra.apply_color("/dev/hidraw3", 0x1F, (0, 0, 0))
        self.assertTrue(ok)  # 0x05 counts as an acceptable per-LED reply

    def test_every_led_failing_is_reported_as_failure(self):
        with mock.patch.object(ra, "send", side_effect=OSError()):
            ok = ra.apply_color("/dev/hidraw3", 0x1F, (0, 0, 0))
        self.assertFalse(ok)


class StatePersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = os.path.join(self.tmpdir.name, "razer-peripherals.json")
        self._patch = mock.patch.object(ra, "STATE_PATH", self.state_path)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_save_then_load_round_trips(self):
        ra._save_state({"devices": {"E8": {"lastColor": "0022AA"}}})
        loaded = ra._load_state()
        self.assertEqual(loaded["devices"]["E8"]["lastColor"], "0022AA")

    def test_load_missing_file_returns_empty_dict(self):
        self.assertEqual(ra._load_state(), {})

    def test_load_rejects_oversized_file(self):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        with open(self.state_path, "w") as f:
            f.write(json.dumps({"pad": "x" * (ra.MAX_STATE_BYTES + 100)}))
        self.assertEqual(ra._load_state(), {})

    def test_load_rejects_non_dict_json(self):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        with open(self.state_path, "w") as f:
            f.write(json.dumps([1, 2, 3]))
        self.assertEqual(ra._load_state(), {})

    def test_save_write_survives_pre_planted_symlink_at_destination(self):
        os.makedirs(os.path.dirname(self.state_path), exist_ok=True)
        target = os.path.join(self.tmpdir.name, "attacker-owned")
        with open(target, "w") as f:
            f.write("do not touch")
        os.symlink(target, self.state_path)

        ra._save_state({"devices": {}})

        # os.replace() must not follow the destination symlink -- the real
        # settings file should now be a regular file, and the symlink's
        # original target must be untouched.
        self.assertFalse(os.path.islink(self.state_path))
        with open(target) as f:
            self.assertEqual(f.read(), "do not touch")


class DispatchTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.state_path = os.path.join(self.tmpdir.name, "razer-peripherals.json")
        self._patch = mock.patch.object(ra, "STATE_PATH", self.state_path)
        self._patch.start()
        self.addCleanup(self._patch.stop)
        # The fake paths below are real hidraw node names; unpatched, the
        # profile query would talk to whatever is plugged in there.
        self._profile_patch = mock.patch.object(ra, "shown_profile", return_value=None)
        self.shown_profile = self._profile_patch.start()
        self.addCleanup(self._profile_patch.stop)

    def test_get_status_reports_the_active_profile_of_a_responsive_device(self):
        self.shown_profile.return_value = 2
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw13", "E8", 0x1F)]), \
             mock.patch.object(ra, "read_battery", return_value=(50.0, False)), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        self.assertEqual(json.loads(out.getvalue())["devices"][0]["profile"], 2)

    def test_get_status_claims_no_profile_for_a_sleeping_device(self):
        ra._save_state({"devices": {"E8": {"percent": 40.0, "lastColor": "0022AA"}}})
        with mock.patch.object(ra, "discover", return_value=[]), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        self.assertIsNone(json.loads(out.getvalue())["devices"][0]["profile"])
        self.shown_profile.assert_not_called()

    def test_get_status_reports_responsive_device(self):
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "E8", 0x1F)]), \
             mock.patch.object(ra, "read_battery", return_value=(50.0, False)), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        payload = json.loads(out.getvalue())
        self.assertEqual(len(payload["devices"]), 1)
        self.assertEqual(payload["devices"][0]["pid"], "E8")
        self.assertEqual(payload["devices"][0]["percent"], 50.0)
        self.assertTrue(payload["devices"][0]["responsive"])
        self.assertEqual(payload["devices"][0]["kind"], "mouse")
        self.assertEqual(payload["devices"][0]["connection"], "wireless")
        self.assertEqual(payload["devices"][0]["id"], ra.device_group("E8"))

    def test_get_status_lists_a_corded_mouse_as_live_without_asking_for_a_battery(self):
        ra._save_state({"devices": {"99": {"lastColor": "0022AA"}}})
        self.shown_profile.return_value = 2
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "99", 0x1F)]), \
             mock.patch.object(ra, "read_battery") as battery, \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        battery.assert_not_called()
        device = json.loads(out.getvalue())["devices"][0]
        self.assertEqual(device["name"], "Basilisk V3")
        self.assertEqual(device["kind"], "mouse")
        self.assertFalse(device["hasBattery"])
        self.assertTrue(device["responsive"])
        self.assertIsNone(device["percent"])
        self.assertEqual(device["profile"], 2)
        self.assertEqual(device["lastColor"], "0022AA")

    def test_get_status_drops_an_unplugged_corded_mouse_but_keeps_its_colour(self):
        ra._save_state({"devices": {"99": {"lastColor": "0022AA"}}})
        with mock.patch.object(ra, "discover", return_value=[]), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        self.assertEqual(json.loads(out.getvalue())["devices"], [])
        self.assertEqual(ra._load_state()["devices"]["99"]["lastColor"], "0022AA")

    def test_get_status_relabels_a_device_named_by_an_older_version(self):
        # State files written before wired/wireless merging stored names
        # like "Naga V3 Pro (dongle)"; the name now always comes from the
        # local table so those re-label themselves on the next read.
        ra._save_state({"devices": {"E8": {"name": "Naga V3 Pro (dongle)",
                                             "percent": 61.2}}})
        with mock.patch.object(ra, "discover", return_value=[]), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        devices = json.loads(out.getvalue())["devices"]
        self.assertEqual(devices[0]["name"], "Naga V3 Pro")

    def test_get_status_falls_back_to_last_known_for_sleeping_device(self):
        ra._save_state({"devices": {"E8": {"name": "Naga V3 Pro (dongle)",
                                             "percent": 61.2, "charging": False,
                                             "lastColor": "0022AA"}}})
        with mock.patch.object(ra, "discover", return_value=[]), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        payload = json.loads(out.getvalue())
        self.assertEqual(len(payload["devices"]), 1)
        self.assertFalse(payload["devices"][0]["responsive"])
        self.assertEqual(payload["devices"][0]["percent"], 61.2)
        self.assertEqual(payload["devices"][0]["kind"], "mouse")

    def test_set_color_rejects_malformed_pid_or_color(self):
        with self.assertRaises(SystemExit):
            ra._set_color("zz", "0022AA")
        with self.assertRaises(SystemExit):
            ra._set_color("E8", "not-a-color")

    def test_set_color_rejects_unresponsive_device(self):
        with mock.patch.object(ra, "discover", return_value=[]):
            with self.assertRaises(SystemExit):
                ra._set_color("E8", "0022AA")

    def test_set_color_persists_last_color_on_success(self):
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "E8", 0x1F)]), \
             mock.patch.object(ra, "apply_color", return_value=True):
            ra._set_color("E8", "0022aa")
        state = ra._load_state()
        self.assertEqual(state["devices"]["E8"]["lastColor"], "0022AA")

    def test_set_color_remembers_the_colour_for_the_devices_other_interface(self):
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "E8", 0x1F)]), \
             mock.patch.object(ra, "apply_color", return_value=True):
            ra._set_color("E8", "0022AA")
        state = ra._load_state()
        self.assertEqual(state["devices"]["E7"]["lastColor"], "0022AA")

    def test_get_status_merges_a_devices_wired_and_wireless_interfaces(self):
        ra._save_state({"devices": {"B4": {"name": "BlackWidow V3 Mini (receiver)",
                                             "percent": 5.0, "charging": False,
                                             "lastColor": "0022AA",
                                             "updatedAt": 1}}})
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "258", 0x1F)]), \
             mock.patch.object(ra, "read_battery", return_value=(100.0, True)), \
             mock.patch("sys.stdout", new_callable=io.StringIO) as out:
            ra._get_status()
        devices = json.loads(out.getvalue())["devices"]
        self.assertEqual(len(devices), 1)
        self.assertEqual(devices[0]["name"], "BlackWidow V3 Mini")
        self.assertEqual(devices[0]["connection"], "wired")
        self.assertEqual(devices[0]["percent"], 100.0)
        self.assertTrue(devices[0]["charging"])
        self.assertEqual(devices[0]["lastColor"], "0022AA")

    def test_set_color_exits_nonzero_when_apply_fails(self):
        with mock.patch.object(ra, "discover", return_value=[("/dev/hidraw3", "E8", 0x1F)]), \
             mock.patch.object(ra, "apply_color", return_value=False):
            with self.assertRaises(SystemExit) as ctx:
                ra._set_color("E8", "0022AA")
        self.assertNotEqual(ctx.exception.code, 0)


if __name__ == "__main__":
    unittest.main()
